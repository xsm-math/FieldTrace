package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"
)

// One connection only: the publish callback cannot read the database unless the
// reservation has committed and released it. A second publisher can progress,
// but cannot publish the first message while its lease is live.
func TestPublishDoesNotPinPool(t *testing.T) {
	s := isolated(t)
	s.capacity = 2
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	for _, id := range []string{"a", "b"} {
		if ok, err := s.submit(ctx, input{ID: id, Repo: "night", Timeout: 120000}); !ok || err != nil {
			t.Fatal("submit", err)
		}
	}
	first, second := "", ""
	sent, err := s.next(ctx, func(call context.Context, id string) error {
		first = id
		if s.Stat().AcquiredConns() != 0 {
			return errors.New("database connection held across broker call")
		}
		other, e := s.next(call, func(_ context.Context, id string) error {
			second = id
			return nil
		})
		if e != nil || !other || second == first {
			return errors.New("second publisher made no independent progress")
		}
		empty, e := s.reservePublication(call)
		if e != nil || empty != nil {
			return errors.New("live publication lease ignored")
		}
		return nil
	})
	if err != nil || !sent || first == "" || second == "" {
		t.Fatal("publish isolation", err)
	}
}

// Simulate crash after broker acceptance and before the DB marks it published.
// Advance only the publication lease, then try both a delayed success and a
// delayed failure from A. Neither may change B's current lease or its result.
func TestOutboxGenerationFencesLateConfirms(t *testing.T) {
	s := isolated(t)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if ok, err := s.submit(ctx, input{ID: "replay", Repo: "night", Timeout: 120000}); err != nil || !ok {
		t.Fatal("submit", err)
	}
	a, err := s.reservePublication(ctx)
	if err != nil || a == nil {
		t.Fatal("first reservation", err)
	}
	j, err := s.claim(ctx, a.id, "worker1")
	if err != nil || j == nil {
		t.Fatal("first delivery", err)
	}
	if err = s.settle(ctx, j, json.RawMessage(`{"status":"answer"}`), ""); err != nil {
		t.Fatal("effect", err)
	}
	if _, err = s.Exec(ctx, `UPDATE ft_outbox SET claim_until=clock_timestamp()-interval '1 second'`); err != nil {
		t.Fatal(err)
	}
	if err = s.completePublication(ctx, a, false); !errors.Is(err, errStale) {
		t.Fatal("expired success accepted", err)
	}
	b, err := s.reservePublication(ctx)
	if err != nil || b == nil || a.row != b.row || a.generation+1 != b.generation {
		t.Fatal("reclaim", err)
	}
	if err = s.completePublication(ctx, a, false); !errors.Is(err, errStale) {
		t.Fatal("old success accepted", err)
	}
	if err = s.releasePublication(ctx, a); err != nil {
		t.Fatal(err)
	}
	if other, err := s.reservePublication(ctx); err != nil || other != nil {
		t.Fatal("late failure revoked lease", err)
	}
	if j, err = s.claim(ctx, b.id, "worker2"); err != nil || j != nil {
		t.Fatal("duplicate executed", err)
	}
	if err = s.completePublication(ctx, b, false); err != nil {
		t.Fatal("winner", err)
	}
	if err = s.completePublication(ctx, a, false); !errors.Is(err, errStale) {
		t.Fatal("late success overwrote winner", err)
	}
	var valid bool
	err = s.QueryRow(ctx, `SELECT published_at IS NOT NULL AND claim_generation=2 AND claim_until IS NULL
        AND (SELECT count(*) FROM ft_effects)=1
        AND (SELECT count(*) FROM ft_events WHERE kind='published')=1
        AND (SELECT count(*) FROM ft_events WHERE kind='duplicate')=1
        FROM ft_outbox`).Scan(&valid)
	if err != nil || !valid {
		t.Fatal("receipt or effect duplicated", err)
	}
}

// Competing SQL sessions, same production schema. Every ID is submitted twice.
// Exactly capacity new tasks must win; duplicate identities always bypass 429.
func TestConcurrentAdmissionSlots(t *testing.T) {
	s := lockTestStore(t)
	s.capacity = 5
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	type outcome struct {
		id      string
		created bool
		err     error
	}
	const n = 30
	start := make(chan struct{})
	done := make(chan outcome, 2*n)
	for i := 0; i < 2*n; i++ {
		in := input{ID: fmt.Sprintf("admit-%02d", i%n), Repo: "night", Timeout: 120000}
		go func() {
			<-start
			created, err := s.submit(ctx, in)
			done <- outcome{in.ID, created, err}
		}()
	}
	close(start)
	type counts struct{ created, repeat, full int }
	byID := map[string]counts{}
	for range 2 * n {
		r := <-done
		totals := byID[r.id]
		switch {
		case errors.Is(r.err, errFull):
			totals.full++
		case r.err != nil:
			t.Error(safeError(r.err))
		case r.created:
			totals.created++
		default:
			totals.repeat++
		}
		byID[r.id] = totals
	}
	winning := ""
	won := 0
	for id, c := range byID {
		switch c {
		case counts{created: 1, repeat: 1}:
			winning = id
			won++
		case counts{full: 2}:
		default:
			t.Fatalf("inconsistent duplicate result for %s: %+v", id, c)
		}
	}
	var valid bool
	err := s.QueryRow(ctx, `SELECT count(*)=$1 AND count(DISTINCT admission_slot)=$1
        AND (SELECT count(*) FROM ft_events WHERE kind='queued')=$1
        AND (SELECT count(*) FROM ft_outbox)=$1 FROM ft_tasks`, s.capacity).Scan(&valid)
	if err != nil || !valid || won != s.capacity {
		t.Fatal("capacity or atomicity", won, err)
	}
	if _, err = s.submit(ctx, input{ID: winning, Repo: "night", Timeout: 90000}); !errors.Is(err, errConflict) {
		t.Fatal("full masked conflict", err)
	}
	if err = s.cancel(ctx, winning); err != nil {
		t.Fatal("cancel", err)
	}
	if ok, err := s.submit(ctx, input{ID: "replacement", Repo: "night", Timeout: 120000}); !ok || err != nil {
		t.Fatal("freed slot unavailable", err)
	}
	if ok, err := s.submit(ctx, input{ID: winning, Repo: "night", Timeout: 120000}); ok || err != nil {
		t.Fatal("terminal id reused", err)
	}
}

// Simulate an upgraded volume with active legacy tasks that predate slot
// allocation. Migration is additive, repeatable and must not reopen capacity.
func TestAdmissionMigration(t *testing.T) {
	s := isolated(t)
	s.capacity = 2
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	if _, err := s.Exec(ctx, `INSERT INTO ft_tasks(task_id,thread_id,input,status,deadline)
        VALUES ('old1','old1','{}','queued',clock_timestamp()+interval '1 minute'),
               ('old2','old2','{}','queued',clock_timestamp()+interval '1 minute')`); err != nil {
		t.Fatal(err)
	}
	for range 2 {
		if _, err := s.Exec(ctx, strings.ReplaceAll(schema, "CREATE TABLE", "CREATE TEMP TABLE")); err != nil {
			t.Fatal("migration", err)
		}
	}
	if _, err := s.submit(ctx, input{ID: "new", Repo: "night", Timeout: 120000}); !errors.Is(err, errFull) {
		t.Fatal("legacy rows ignored", err)
	}
	if err := s.cancel(ctx, "old1"); err != nil {
		t.Fatal(err)
	}
	if ok, err := s.submit(ctx, input{ID: "new", Repo: "night", Timeout: 120000}); !ok || err != nil {
		t.Fatal("freed capacity not usable", err)
	}
}
