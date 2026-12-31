package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestAdmissionSchema(t *testing.T) {
	a := input{ID: "unit_1", Repo: "night", Question: "字段", Timeout: 250, Mode: "mock"}
	if !valid(a) {
		t.Fatal("unexpected rejection")
	}
	a.Fault = "before"
	if valid(a) != labEnabled() {
		t.Fatal("fault mode")
	}
	a.Fault = ""
	a.ID = "../../id"
	if valid(a) {
		t.Fatal("invalid id")
	}
}

func testPoolConfig(t *testing.T) *pgxpool.Config {
	t.Helper()
	if os.Getenv("FT_TEST_POSTGRES") != "1" {
		t.Skip("requires opt-in test database")
	}
	cfg, e := pgxpool.ParseConfig(os.Getenv("FT_DATABASE_URL"))
	if e != nil {
		t.Fatal("dsn")
	}
	return cfg
}

// One isolated temporary schema per connection. Nothing in public is changed.
func isolated(t *testing.T) *store {
	t.Helper()
	cfg := testPoolConfig(t)
	cfg.MaxConns = 1
	cfg.ConnConfig.RuntimeParams["search_path"] = "pg_temp"
	db, e := pgxpool.NewWithConfig(context.Background(), cfg)
	if e != nil {
		t.Fatal("start db")
	}
	t.Cleanup(db.Close)
	if _, e = db.Exec(context.Background(), strings.ReplaceAll(schema, "CREATE TABLE", "CREATE TEMP TABLE")); e != nil {
		t.Fatal(safeError(e))
	}
	return &store{db, 1}
}

func TestFenceAndAdmission(t *testing.T) {
	s := isolated(t)
	c := context.Background()
	a := input{ID: "test", Timeout: 120000}
	if ok, e := s.submit(c, a); !ok || e != nil {
		t.Fatal(e)
	}
	if ok, e := s.submit(c, a); ok || e != nil {
		t.Fatal(e)
	}
	if _, e := s.submit(c, input{ID: a.ID}); !errors.Is(e, errConflict) {
		t.Fatal(e)
	}
	if _, e := s.submit(c, input{ID: "other"}); !errors.Is(e, errFull) {
		t.Fatal(e)
	}
	old, e := s.claim(c, a.ID, "w1")
	if e != nil || old == nil {
		t.Fatal(e)
	}
	if _, e = s.Exec(c, "UPDATE ft_tasks SET lease_until=clock_timestamp()-interval '1 minute'"); e != nil {
		t.Fatal(e)
	}
	if e = s.renew(c, old); e != errStale {
		t.Fatal("resurrected expired owner")
	}
	if e = s.expire(c); e != nil {
		t.Fatal(e)
	}
	current, e := s.claim(c, a.ID, "w2")
	if e != nil || current == nil || current.Fence != 2 {
		t.Fatal(e)
	}
	result := json.RawMessage(`{"status":"answer"}`)
	if e = s.settle(c, old, result, ""); e != errStale {
		t.Fatal("stale commit", e)
	}
	if e = s.settle(c, current, result, ""); e != nil {
		t.Fatal(e)
	}
	if e = s.settle(c, current, result, ""); e != errStale {
		t.Fatal("duplicate commit", e)
	}
	if e = s.cancel(c, a.ID); e != nil {
		t.Fatal(e)
	}
	var n int
	if e = s.QueryRow(c, "SELECT count(*) FROM ft_effects JOIN ft_tasks USING(task_id) WHERE ft_tasks.status='succeeded' AND ft_effects.fence=2").Scan(&n); e != nil || n != 1 {
		t.Fatal(n, e)
	}
}

func TestTransactionalRollbackAndRetryLimit(t *testing.T) {
	s := isolated(t)
	c := context.Background()
	if _, e := s.submit(c, input{ID: "x", Timeout: 120000}); e != nil {
		t.Fatal(e)
	}
	if _, e := s.next(c, func(context.Context, string) error { return errors.New("simulated confirmation loss") }); e == nil {
		t.Fatal("expected error")
	}
	n := 0
	if _, e := s.next(c, func(context.Context, string) error { n++; return nil }); e != nil || n != 1 {
		t.Fatal("outbox missing", e)
	}
	for i := 1; i <= attempts; i++ {
		j, e := s.claim(c, "x", "w1")
		if e != nil || j == nil || j.Fence != int64(i) {
			t.Fatal(e)
		}
		if i == 1 {
			if e = s.settle(c, j, json.RawMessage("bad json"), ""); e == nil {
				t.Fatal("malformed result committed")
			}
			if e = s.renew(c, j); e != nil {
				t.Fatal("transaction leaked", e)
			}
		}
		if e = s.settle(c, j, nil, "injected_error"); e != nil {
			t.Fatal(e)
		}
		if i < attempts {
			var scheduled bool
			e := s.QueryRow(c, `SELECT t.status='queued' AND t.retry_at=o.ready_at AND o.published_at IS NULL
    FROM ft_tasks t JOIN ft_outbox o USING(task_id) WHERE t.task_id='x' ORDER BY o.id DESC LIMIT 1`).Scan(&scheduled)
			if e != nil || !scheduled {
				t.Fatal("retry and outbox must share an eligibility time", e)
			}
			// Pin the test clock by moving the gate, not by assuming a client
			// round trip always completes in under 250 ms.
			if _, e = s.Exec(c, `UPDATE ft_tasks SET retry_at=clock_timestamp()+interval '1 minute'`); e != nil {
				t.Fatal(e)
			}
			if early, e := s.claim(c, "x", "w2"); e != nil || early != nil {
				t.Fatal("early redelivery bypassed retry delay", e)
			}
			if _, e = s.Exec(c, `UPDATE ft_tasks SET retry_at=clock_timestamp()-interval '1 millisecond'`); e != nil {
				t.Fatal(e)
			}
		}
	}
	var failed bool
	if e := s.QueryRow(c, "SELECT status='failed' AND (SELECT count(*) FROM ft_effects)=0 AND (SELECT count(*) FROM ft_outbox)=3 FROM ft_tasks").Scan(&failed); e != nil || !failed {
		t.Fatal("bad retry terminal", e)
	}
}

// A temporary table cannot be locked by a second connection. Use a private,
// randomly named schema with no fallback to public on either connection.
func lockTestStore(t *testing.T) *store {
	t.Helper()
	cfg := testPoolConfig(t)
	var suffix [12]byte
	if _, err := rand.Read(suffix[:]); err != nil {
		t.Fatal(err)
	}
	name := "ft35_lock_" + hex.EncodeToString(suffix[:])
	cfg.ConnConfig.RuntimeParams["search_path"] = name
	cfg.MaxConns = 2
	ctx := context.Background()
	db, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	if _, err = db.Exec(ctx, "CREATE SCHEMA "+name); err != nil {
		t.Fatal(safeError(err))
	}
	t.Cleanup(func() {
		// Restrict removal to the schema this test successfully created.
		if _, e := db.Exec(ctx, "DROP SCHEMA "+name+" CASCADE"); e != nil {
			t.Error(safeError(e))
		}
	})
	if _, err = db.Exec(ctx, schema); err != nil {
		t.Fatal(safeError(err))
	}
	return &store{db, 1}
}

func TestLockWaitCannotExtendLease(t *testing.T) {
	for _, op := range []string{"renew", "settle"} {
		t.Run(op, func(t *testing.T) {
			s := lockTestStore(t)
			ctx, stop := context.WithTimeout(context.Background(), 12*time.Second)
			defer stop()
			if _, err := s.submit(ctx, input{ID: "wait", Timeout: 120000}); err != nil {
				t.Fatal(err)
			}
			j, err := s.claim(ctx, "wait", "w1")
			if err != nil || j == nil {
				t.Fatal("claim missing", err)
			}
			// Warm both connections before setting a short lease.
			tx, err := s.Begin(ctx)
			if err != nil {
				t.Fatal(err)
			}
			defer tx.Rollback(context.Background())
			if _, err = s.Exec(ctx, `UPDATE ft_tasks SET lease_until=clock_timestamp()+interval '1 second'`); err != nil {
				t.Fatal(err)
			}
			if err = lockTask(ctx, tx, j.ID); err != nil {
				t.Fatal(err)
			}
			done := make(chan error, 1)
			go func() {
				if op == "renew" {
					done <- s.renew(ctx, j)
				} else {
					done <- s.settle(ctx, j, json.RawMessage(`{"status":"answer"}`), "")
				}
			}()
			// Establish that the writer is actually queued on our lock before
			// expiration. A sleep alone cannot prove this on a loaded machine.
			for {
				var live, waiting bool
				err = tx.QueryRow(ctx, `SELECT lease_until>clock_timestamp(),
    EXISTS(SELECT FROM pg_locks WHERE NOT granted AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
    FROM ft_tasks WHERE task_id='wait'`).Scan(&live, &waiting)
				if err != nil || !live {
					t.Fatal("writer did not reach the lock before expiry", err)
				}
				if waiting {
					break
				}
				time.Sleep(10 * time.Millisecond)
			}
			if _, err = tx.Exec(ctx, `SELECT pg_sleep(GREATEST(0, extract(epoch FROM lease_until-clock_timestamp()))::double precision + 0.03) FROM ft_tasks`); err != nil {
				t.Fatal(err)
			}
			if err = tx.Rollback(ctx); err != nil {
				t.Fatal(err)
			}
			if e := <-done; !errors.Is(e, errStale) {
				t.Fatal("write was not rejected after waiting past lease expiry", e)
			}
			var intact bool
			err = s.QueryRow(ctx, `SELECT status='running' AND fence=1 AND lease_until<=clock_timestamp()
    AND NOT EXISTS(SELECT FROM ft_effects) FROM ft_tasks WHERE task_id='wait'`).Scan(&intact)
			if err != nil || !intact {
				t.Fatal("stale write changed task or business effect", err)
			}
		})
	}
}
