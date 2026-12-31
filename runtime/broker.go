package main

import (
	"context"
	"errors"
	"log"
	"net"
	"os"
	"sync/atomic"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
)

// A publisher and a consumer never share a connection. The queue carries only
// a wake-up key. PostgreSQL decides who owns the task and what remains to do.
var pubReady, subReady atomic.Bool

func brokerQueue() string {
	if name := os.Getenv("FT_QUEUE"); name != "" {
		return name
	}
	return "fieldtrace.cloud35.tasks"
}

type brokerLink struct {
	channel   *amqp.Channel
	socket    net.Conn
	queue     string
	ready     *atomic.Bool
	stopSetup func() bool
}

// Include AMQP negotiation, topology and QoS in the initial time limit. The
// Go client clears its socket deadline when AMQP negotiation has completed.
func brokerSession(ctx context.Context, url, role string, ready *atomic.Bool, serve func(*brokerLink) error) error {
	setup, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	link := brokerLink{queue: brokerQueue(), ready: ready}
	conn, err := amqp.DialConfig(url, amqp.Config{
		Heartbeat:  5 * time.Second,
		Properties: amqp.Table{"connection_name": "fieldtrace-" + role},
		Dial: func(network, address string) (net.Conn, error) {
			socket, e := (&net.Dialer{}).DialContext(setup, network, address)
			if e != nil {
				return nil, e
			}
			link.socket = socket
			link.stopSetup = context.AfterFunc(setup, func() { _ = socket.Close() })
			return socket, nil
		},
	})
	if link.socket != nil {
		defer link.socket.Close()
		defer link.stopSetup()
	}
	if err != nil {
		return err
	}
	// Interrupt blocked writes as well as idle receives on process shutdown.
	stop := context.AfterFunc(ctx, func() { _ = link.socket.Close() })
	defer stop()
	defer func() { _ = conn.CloseDeadline(time.Now().Add(time.Second)) }()
	link.channel, err = conn.Channel()
	if err != nil {
		return err
	}
	if _, err = link.channel.QueueDeclare(link.queue, true, false, false, false, nil); err != nil {
		return err
	}
	return serve(&link)
}

func (b *brokerLink) online() error {
	if !b.stopSetup() {
		return context.DeadlineExceeded
	}
	b.ready.Store(true)
	return nil
}

// A long model call may outlive its AMQP connection. Fail readiness promptly
// but let the task finish under its PostgreSQL lease. Join this watcher before
// a replacement connection is allowed to set the process-wide flag.
func watchBroker(ready *atomic.Bool, closed <-chan *amqp.Error) func() {
	stop, done := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(done)
		select {
		case <-closed:
		case <-stop:
		}
		ready.Store(false)
	}()
	return func() {
		close(stop)
		<-done
	}
}

func brokerLoop(ctx context.Context, url, role string, ready *atomic.Bool, serve func(*brokerLink) error) {
	delay := 200 * time.Millisecond
	for ctx.Err() == nil {
		start := time.Now()
		err := brokerSession(ctx, url, role, ready, serve)
		if ctx.Err() != nil {
			return
		}
		if time.Since(start) > 5*time.Second {
			delay = 200 * time.Millisecond
		}
		// Dial errors may contain a URI. Never log a broker URL or task body.
		log.Printf("broker role=%s disconnected reason=%T retry=%s", role, err, delay)
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
		delay = min(3*time.Second, delay*2)
	}
}

var errNoConfirm = errors.New("missing or negative broker confirmation")
var errReturned = errors.New("unroutable task or closed return stream")

// At most one publication is outstanding. RabbitMQ sends mandatory returns
// before confirms. The pinned amqp091-go channel dispatches returns into the
// buffered notification channel inline, so check it even when both are ready.
// On any uncertainty discard this channel. Never reuse a late confirmation.
func brokerConfirm(ctx context.Context, seq uint64, confirms <-chan amqp.Confirmation, returns <-chan amqp.Return) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-returns:
		return errReturned
	case confirmation, open := <-confirms:
		if !open || !confirmation.Ack || confirmation.DeliveryTag != seq {
			return errNoConfirm
		}
		select {
		case <-returns:
			return errReturned
		default:
			return ctx.Err()
		}
	}
}

func pump(ctx context.Context, url string, next func(context.Context, func(context.Context, string) error) (bool, error)) {
	brokerLoop(ctx, url, "publisher", &pubReady, func(b *brokerLink) error {
		ch := b.channel
		if err := ch.Confirm(false); err != nil {
			return err
		}
		confirms := ch.NotifyPublish(make(chan amqp.Confirmation, 1))
		returns := ch.NotifyReturn(make(chan amqp.Return, 1))
		closed := ch.NotifyClose(make(chan *amqp.Error, 1))
		if err := b.online(); err != nil {
			return err
		}
		stopHealth := watchBroker(b.ready, ch.NotifyClose(make(chan *amqp.Error, 1)))
		defer stopHealth()
		log.Printf("broker role=publisher connected")
		publish := func(call context.Context, id string) error {
			op, cancel := context.WithTimeout(call, 4*time.Second)
			defer cancel()
			if err := op.Err(); err != nil {
				return err
			}
			// PublishWithContext in amqp091-go v1.10.0 ignores cancellation.
			// Close the whole session if the synchronous publish blocks.
			stop := context.AfterFunc(op, func() { _ = b.socket.Close() })
			defer stop()
			seq := ch.GetNextPublishSeqNo()
			err := ch.Publish("", b.queue, true, false, amqp.Publishing{
				ContentType: "text/plain", MessageId: id, DeliveryMode: amqp.Persistent,
				Timestamp: time.Now().UTC(), Body: []byte(id),
			})
			if err != nil {
				return err
			}
			return brokerConfirm(op, seq, confirms, returns)
		}
		for ctx.Err() == nil {
			sent, err := next(ctx, publish)
			if err != nil {
				return err
			}
			if sent {
				continue
			}
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-closed:
				return amqp.ErrClosed
			case <-time.After(80 * time.Millisecond):
			}
		}
		return ctx.Err()
	})
}

// handle returns nil only after committing the outcome, retry schedule or a
// durable no-op. Losing an ack after commit causes a safe database re-check.
func brokerDispatch(ctx context.Context, d amqp.Delivery, handle func(context.Context, string) error) error {
	if err := ctx.Err(); err != nil {
		return err // Channel close requeues the delivery.
	}
	if err := handle(ctx, string(d.Body)); err != nil {
		_ = d.Nack(false, true)
		return err
	}
	return d.Ack(false)
}

func consume(ctx context.Context, url string, gate *drainGate, handle func(context.Context, string) error) {
	brokerLoop(ctx, url, "consumer", &subReady, func(b *brokerLink) error {
		ch := b.channel
		if err := ch.Qos(1, 0, false); err != nil {
			return err
		}
		messages, err := ch.Consume(b.queue, "", false, false, false, false, nil)
		if err != nil {
			return err
		}
		if err = b.online(); err != nil {
			return err
		}
		stopHealth := watchBroker(b.ready, ch.NotifyClose(make(chan *amqp.Error, 1)))
		defer stopHealth()
		log.Printf("broker role=consumer connected prefetch=1")
		for {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case d, ok := <-messages:
				if !ok {
					return amqp.ErrClosed
				}
				if err = gate.dispatch(ctx, d, handle); err != nil {
					return err
				}
			}
		}
	})
}
