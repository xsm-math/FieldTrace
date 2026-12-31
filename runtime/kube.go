package main

import (
	"context"
	"errors"
	"log"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
)

// brokerSession closes its socket on context cancellation, so worker and
// consumer share a drain lifetime distinct from the signal notification.
// Reserve delivery until Ack or Nack, not merely until the DB commit.
type drainGate struct {
	ctx    context.Context
	stop   context.CancelFunc
	signal context.Context
	mu     sync.Mutex
	active bool
}

func newDrainGate(signal context.Context, grace time.Duration) *drainGate {
	ctx, stop := context.WithCancel(context.WithoutCancel(signal))
	g := &drainGate{ctx: ctx, stop: stop, signal: signal}
	go func() {
		select {
		case <-ctx.Done():
			return
		case <-signal.Done():
		}
		g.mu.Lock()
		active := g.active
		g.mu.Unlock()
		log.Printf("worker drain requested active=%t", active)
		if active {
			timer := time.NewTimer(grace)
			defer timer.Stop()
			select {
			case <-ctx.Done():
				return
			case <-timer.C:
				log.Print("worker drain deadline exceeded; releasing delivery")
			}
		}
		stop()
	}()
	return g
}

func (g *drainGate) dispatch(ctx context.Context, d amqp.Delivery, handle func(context.Context, string) error) error {
	g.mu.Lock()
	if g.signal.Err() != nil {
		g.mu.Unlock()
		g.stop()
		return context.Canceled
	}
	g.active = true
	g.mu.Unlock()
	defer func() {
		g.mu.Lock()
		g.active = false
		g.mu.Unlock()
		if g.signal.Err() != nil {
			log.Print("worker drain complete")
			g.stop()
		}
	}()
	return brokerDispatch(ctx, d, handle)
}

var graphUp, graphStarted atomic.Bool

func permittedHost(raw string) bool {
	host := raw
	if strings.Contains(raw, ":") {
		h, p, err := net.SplitHostPort(raw)
		n, parse := strconv.Atoi(p)
		if err != nil || parse != nil || n <= 0 || n > 65535 {
			return false
		}
		host = h
	}
	switch host {
	case "127.0.0.1", "localhost", "::1", "ft38-api":
		return true
	}
	return false
}

func (s *store) probes(signal context.Context, worker bool, app http.Handler) http.Handler {
	mux := http.NewServeMux()
	check := func(w http.ResponseWriter, ok bool) {
		w.Header().Set("Cache-Control", "no-store")
		if !ok {
			http.Error(w, "not ready", http.StatusServiceUnavailable)
			return
		}
		w.WriteHeader(http.StatusOK)
	}
	mux.HandleFunc("GET /live", func(w http.ResponseWriter, _ *http.Request) {
		check(w, true)
	})
	mux.HandleFunc("GET /startup", func(w http.ResponseWriter, _ *http.Request) {
		check(w, !worker || graphStarted.Load())
	})
	mux.HandleFunc("GET /ready", func(w http.ResponseWriter, r *http.Request) {
		// The API remains writable through a RabbitMQ outage via the Outbox.
		ok := signal.Err() == nil && (!worker || graphUp.Load() && subReady.Load())
		if ok {
			c, done := context.WithTimeout(r.Context(), 900*time.Millisecond)
			defer done()
			ok = s.Ping(c) == nil
		}
		check(w, ok)
	})
	if app != nil {
		mux.Handle("/", app)
	}
	return mux
}

func (s *store) workerProbes(signal context.Context) (*http.Server, error) {
	socket, err := net.Listen("tcp", ":18536")
	if err != nil {
		return nil, err
	}
	srv := &http.Server{Handler: s.probes(signal, true, nil), ReadHeaderTimeout: 2 * time.Second,
		WriteTimeout: 3 * time.Second, IdleTimeout: 5 * time.Second}
	go func() {
		if err := srv.Serve(socket); err != nil && !errors.Is(err, http.ErrServerClosed) {
			log.Printf("worker probe error: %T", err)
		}
	}()
	return srv, nil
}
