package main

import (
	"context"
	"errors"
	"sync/atomic"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
)

func TestBrokerConfirm(t *testing.T) {
	positive := amqp.Confirmation{DeliveryTag: 27, Ack: true}
	for _, tc := range []struct {
		name                        string
		signal                      amqp.Confirmation
		returned, closed, cancelled bool
		want                        error
	}{
		{"ok", positive, false, false, false, nil},
		{"stale", amqp.Confirmation{DeliveryTag: 26, Ack: true}, false, false, false, errNoConfirm},
		{"negative", amqp.Confirmation{DeliveryTag: 27}, false, false, false, errNoConfirm},
		{"returned-before-positive", positive, true, false, false, errReturned},
		{"session-closed", amqp.Confirmation{}, false, true, false, errNoConfirm},
		{"timeout-or-cancel", amqp.Confirmation{}, false, false, true, context.Canceled},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			acks := make(chan amqp.Confirmation, 1)
			returns := make(chan amqp.Return, 1)
			if tc.returned {
				returns <- amqp.Return{ReplyCode: 312}
			}
			switch {
			case tc.cancelled:
				cancel()
			case tc.closed:
				close(acks)
			default:
				acks <- tc.signal
			}
			if err := brokerConfirm(ctx, 27, acks, returns); !errors.Is(err, tc.want) {
				t.Fatalf("got %v want %v", err, tc.want)
			}
		})
	}
}

type brokerAcks struct {
	calls             []string
	tag               uint64
	multiple, requeue bool
	ackErr            error
}

func (a *brokerAcks) Ack(tag uint64, multiple bool) error {
	a.calls = append(a.calls, "ack")
	a.tag, a.multiple = tag, multiple
	return a.ackErr
}
func (a *brokerAcks) Nack(tag uint64, multiple, requeue bool) error {
	a.calls = append(a.calls, "nack")
	a.tag, a.multiple, a.requeue = tag, multiple, requeue
	return nil
}
func (a *brokerAcks) Reject(uint64, bool) error { panic("unexpected discard") }

func TestBrokerDispatch(t *testing.T) {
	storeErr := errors.New("no durable disposition")
	for _, tc := range []struct {
		name                     string
		handlerErr, ackErr, want error
		action                   string
	}{
		{"durable", nil, nil, nil, "ack"},
		{"storage-failure", storeErr, nil, storeErr, "nack"},
		{"lost-ack", nil, amqp.ErrClosed, amqp.ErrClosed, "ack"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a := &brokerAcks{ackErr: tc.ackErr}
			d := amqp.Delivery{Acknowledger: a, DeliveryTag: 34, Body: []byte("task-A")}
			err := brokerDispatch(context.Background(), d, func(_ context.Context, id string) error {
				if id != "task-A" || len(a.calls) != 0 {
					t.Fatal("premature ack or incorrect key")
				}
				a.calls = append(a.calls, "handle")
				return tc.handlerErr
			})
			if !errors.Is(err, tc.want) || len(a.calls) != 2 || a.calls[1] != tc.action || a.tag != 34 || a.multiple || a.requeue != (tc.action == "nack") {
				t.Fatalf("err %v receipt %+v", err, a)
			}
		})
	}
}

func TestBrokerStopDoesNotConsume(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	a := new(brokerAcks)
	err := brokerDispatch(ctx, amqp.Delivery{Acknowledger: a}, func(context.Context, string) error {
		t.Fatal("called handler during shutdown")
		return nil
	})
	if !errors.Is(err, context.Canceled) || len(a.calls) != 0 {
		t.Fatal("must leave unacked")
	}
	brokerLoop(ctx, "", "unit", new(atomic.Bool), func(*brokerLink) error {
		t.Fatal("connected after shutdown")
		return nil
	})
}

func TestBrokerSetupTimeout(t *testing.T) {
	b := brokerLink{ready: new(atomic.Bool), stopSetup: func() bool { return false }}
	if err := b.online(); !errors.Is(err, context.DeadlineExceeded) || b.ready.Load() {
		t.Fatal("timed out session must not become ready")
	}
}

func TestBrokerReadinessDuringHandler(t *testing.T) {
	var ready atomic.Bool
	ready.Store(true)
	closed := make(chan *amqp.Error, 1)
	stop := watchBroker(&ready, closed)
	close(closed)
	limit := time.Now().Add(time.Second)
	for ready.Load() && time.Now().Before(limit) {
		time.Sleep(time.Millisecond)
	}
	if ready.Load() {
		t.Error("disconnected worker still ready")
	}
	stop()

	ready.Store(true)
	stop = watchBroker(&ready, make(chan *amqp.Error))
	stop()
	if ready.Load() {
		t.Fatal("shutdown left a stale readiness flag")
	}
}
