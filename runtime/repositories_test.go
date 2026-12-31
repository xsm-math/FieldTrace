package main

import (
	"context"
	"errors"
	"testing"
)

func TestPinSurvivesPublication(t *testing.T) {
	s := isolated(t)
	s.capacity = 4
	ctx := context.Background()
	in := input{ID: "old", Repo: "sample", Mode: "mock", Timeout: 45000}
	if _, err := s.submit(ctx, in); !errors.Is(err, errRepository) {
		t.Fatal("unknown repo admitted", err)
	}
	publish := func(payload string) string {
		data := []byte(payload)
		v := snapshotID(data)
		if err := s.activate(ctx, "sample", v, data); err != nil {
			t.Fatal(err)
		}
		return v
	}
	a := publish("first")
	if ok, e := s.submit(ctx, in); e != nil || !ok {
		t.Fatal(e)
	}
	b := publish("second")
	if ok, e := s.submit(ctx, in); e != nil || ok {
		t.Fatal("republish broke idempotency", e)
	}
	in.ID = "new"
	if ok, e := s.submit(ctx, in); e != nil || !ok {
		t.Fatal(e)
	}
	publish("first")
	for id, want := range map[string]string{"old": a, "new": b} {
		j, err := s.claim(ctx, id, "worker")
		if err != nil || j == nil || j.IndexVersion != want {
			t.Fatal("unpinned task", id, err)
		}
	}
	if err := s.activate(ctx, "sample", a, []byte("bad")); err == nil {
		t.Fatal("digest mismatch accepted")
	}
}
