package main

import (
	"context"
	"errors"
	"net/http/httptest"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
)

type testAck struct {
	amqp.Acknowledger
	ctx   context.Context
	acked int
}

func (a *testAck) Ack(tag uint64, multiple bool) error {
	if a.ctx.Err() != nil {
		return a.ctx.Err()
	}
	a.acked++
	return nil
}

func TestKubeDrain(t *testing.T) {
	parent, signal := context.WithCancel(context.Background())
	defer signal()
	g := newDrainGate(parent, time.Second)
	defer g.stop()
	ack := &testAck{ctx: g.ctx}
	d := amqp.Delivery{Acknowledger: ack, Body: []byte("id")}
	err := g.dispatch(g.ctx, d, func(c context.Context, id string) error {
		signal()
		select {
		case <-c.Done():
			t.Fatal("interrupted before ack")
		case <-time.After(time.Millisecond * 10):
		}
		return nil
	})
	if err != nil || ack.acked != 1 || g.ctx.Err() == nil {
		t.Fatalf("ack, then stop: %v %d", err, ack.acked)
	}
	if g.dispatch(g.ctx, d, func(context.Context, string) error { t.Fatal("accepted after termination"); return nil }) == nil {
		t.Fatal("post-drain delivery must be requeued")
	}
}

func TestKubeDrainLimit(t *testing.T) {
	parent, signal := context.WithCancel(context.Background())
	defer signal()
	g := newDrainGate(parent, 5*time.Millisecond)
	defer g.stop()
	err := g.dispatch(g.ctx, amqp.Delivery{Acknowledger: noAck{}}, func(c context.Context, id string) error {
		signal()
		select {
		case <-c.Done():
			return c.Err()
		case <-time.After(time.Second):
			t.Fatal("unbounded drain")
		}
		return nil
	})
	if !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
}

type noAck struct{ amqp.Acknowledger }

func (noAck) Nack(uint64, bool, bool) error { return nil }

func TestKubeProbes(t *testing.T) {
	s := &store{}
	parent, stop := context.WithCancel(context.Background())
	defer stop()
	mux := s.probes(parent, true, nil)
	check := func(path string, want int) {
		w := httptest.NewRecorder()
		mux.ServeHTTP(w, httptest.NewRequest("GET", path, nil))
		if w.Code != want {
			t.Fatalf("%s: %d != %d", path, w.Code, want)
		}
	}
	graphStarted.Store(false)
	defer graphStarted.Store(false)
	check("/live", 200)
	check("/startup", 503)
	check("/ready", 503)
	graphStarted.Store(true)
	check("/startup", 200)
	stop()
	check("/ready", 503)
	check("/live", 200)
}
func TestKubeHostAndFault(t *testing.T) {
	for _, host := range []string{"ft38-api:18535", "localhost:18538", "127.0.0.1:18538", "[::1]:18535"} {
		if !permittedHost(host) {
			t.Fatal(host)
		}
	}
	for _, host := range []string{"evil", "localhost.evil:18535", "ft38-api.external", "ft38-api.cloud38", "ft38-api.cloud38.svc.cluster.local", "127.0.0.1:70000"} {
		if permittedHost(host) {
			t.Fatal(host)
		}
	}
	x := input{ID: "late-1", Repo: "night", Question: "x", Timeout: 10000, Mode: "mock", Fault: "late"}
	if valid(x) != labEnabled() {
		t.Fatal("lab only")
	}
}
