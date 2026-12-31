package main

import (
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

//go:embed schema.sql
var schema string

type store struct {
	*pgxpool.Pool
	capacity int
}
type input struct {
	ID       string `json:"task_id"`
	Repo     string `json:"repo"`
	Question string `json:"question"`
	Followup string `json:"followup"`
	Mode     string `json:"mode"`
	Timeout  int64  `json:"timeout_ms"`
	Fault    string `json:"fault"`
}
type job struct {
	input
	Thread   string `json:"thread_id"`
	Worker   string `json:"worker_id"`
	Fence    int64  `json:"fence"`
	Deadline int64  `json:"deadline_ms"`
	Budget   int    `json:"budget"`
	Parent   string `json:"traceparent,omitempty"`
}

const attempts = 3

var (
	errConflict = errors.New("idempotency conflict")
	errFull     = errors.New("admission limit")
	errStale    = errors.New("claim no longer valid")
)

func event(ctx context.Context, tx pgx.Tx, id, worker string, fence int64, kind string, info map[string]any) error {
	if info == nil {
		info = map[string]any{}
	}
	_, err := tx.Exec(ctx, "INSERT INTO ft_events(task_id,worker_id,fence,kind,detail) VALUES ($1,$2,$3,$4,$5)", id, worker, fence, kind, info)
	return err
}
func enqueue(ctx context.Context, tx pgx.Tx, id string) error {
	// A redelivered message can arrive before the scheduled retry. The task
	// owns the eligibility timestamp and the outbox copies that exact value.
	tag, err := tx.Exec(ctx, `INSERT INTO ft_outbox(task_id,ready_at)
    SELECT task_id,COALESCE(retry_at,statement_timestamp()) FROM ft_tasks WHERE task_id=$1`, id)
	if err == nil && tag.RowsAffected() != 1 {
		return errStale
	}
	return err
}

// A WHERE predicate can be evaluated before a row lock wait. Acquire the lock
// separately so each time-dependent write samples the server time afterwards.
func lockTask(ctx context.Context, tx pgx.Tx, id string) error {
	_, err := tx.Exec(ctx, "SELECT 1 FROM ft_tasks WHERE task_id=$1 FOR UPDATE", id)
	return err
}

// One short admission critical section bounds the sum of active tasks even with two APIs.
// Idempotency is tested before capacity. The original deadline is never extended.
func (s *store) submit(ctx context.Context, in input) (bool, error) {
	if !allowFault(in.Fault) {
		return false, errDisabled
	}
	created := false
	err := pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(35839211)"); err != nil {
			return err
		}
		var same bool
		err := tx.QueryRow(ctx, "SELECT input=$2::jsonb FROM ft_tasks WHERE task_id=$1", in.ID, in).Scan(&same)
		if err == nil {
			if !same {
				return errConflict
			}
			return nil
		}
		if !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		var n int
		if err = tx.QueryRow(ctx, "SELECT count(*) FROM ft_tasks WHERE status IN ('queued','running')").Scan(&n); err != nil {
			return err
		}
		if n >= s.capacity {
			return errFull
		}
		_, err = tx.Exec(ctx, `INSERT INTO ft_tasks(task_id,thread_id,input,status,deadline,traceparent)
    VALUES ($1,$2,$3,'queued',clock_timestamp()+$4::bigint*interval '1 millisecond',$5)`, in.ID, "ft35:"+in.Mode+":"+in.ID, in, in.Timeout, header(ctx))
		if err != nil {
			return err
		}
		if err = enqueue(ctx, tx, in.ID); err != nil {
			return err
		}
		created = true
		return event(ctx, tx, in.ID, "", 0, "queued", nil)
	})
	return created, err
}

// Lock only the outbox row while awaiting mandatory publisher confirmation.
// A crash after broker confirmation but before COMMIT is an intentional duplicate window.
func (s *store) next(ctx context.Context, publish func(context.Context, string) error) (bool, error) {
	ctx, stop := context.WithTimeout(ctx, 6*time.Second)
	defer stop()
	found := false
	err := pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		var msg int64
		var id string
		var parent string
		var envelope []byte
		err := tx.QueryRow(ctx, `SELECT id,task_id,traceparent,input FROM ft_outbox o JOIN ft_tasks USING (task_id) WHERE published_at IS NULL AND ready_at<=clock_timestamp()
   ORDER BY ready_at,id LIMIT 1 FOR UPDATE OF o SKIP LOCKED`).Scan(&msg, &id, &parent, &envelope)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		if err != nil {
			return err
		}
		found = true
		var in input
		if json.Unmarshal(envelope, &in) != nil || !allowFault(in.Fault) {
			// Quarantine only the disallowed row. Do not claim that it was published.
			if err := rejectInjected(ctx, tx, id, "", 0); err != nil {
				return err
			}
			_, err := tx.Exec(ctx, "DELETE FROM ft_outbox WHERE id=$1 AND published_at IS NULL", msg)
			return err
		}
		pubctx, span := begin(ctx, "outbox.publish", id, parent)
		err = publish(pubctx, id)
		finish(span, err)
		if err != nil {
			return err
		}
		if _, err = tx.Exec(ctx, "UPDATE ft_outbox SET published_at=clock_timestamp() WHERE id=$1", msg); err != nil {
			return err
		}
		return event(ctx, tx, id, "", 0, "published", map[string]any{"outbox_id": msg})
	})
	return found, err
}

func (s *store) claim(ctx context.Context, id, worker string) (*job, error) {
	var j job
	var ok bool
	err := pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		if err := lockTask(ctx, tx, id); err != nil {
			return err
		}
		var raw []byte
		err := tx.QueryRow(ctx, `UPDATE ft_tasks SET status='running',worker_id=$2,fence=fence+1,
    retry_at=NULL,lease_until=least(deadline,statement_timestamp()+interval '4 seconds')
    WHERE task_id=$1 AND status='queued' AND deadline>statement_timestamp()
      AND (retry_at IS NULL OR retry_at<=statement_timestamp())
    RETURNING thread_id,input,fence,floor(extract(epoch from deadline)*1000)::bigint,traceparent`, id, worker).
			Scan(&j.Thread, &raw, &j.Fence, &j.Deadline, &j.Parent)
		if errors.Is(err, pgx.ErrNoRows) {
			// Premature duplicates cannot consume a retry. Its scheduled outbox
			// record still exists. Sweep owns abandoned leases and expired tasks.
			_, err = tx.Exec(ctx, `INSERT INTO ft_events(task_id,worker_id,fence,kind,detail)
     SELECT task_id,$2,fence,'duplicate',jsonb_build_object('observed',status) FROM ft_tasks WHERE task_id=$1`, id, worker)
			return err
		}
		if err != nil {
			return err
		}
		if err = json.Unmarshal(raw, &j.input); err != nil || !allowFault(j.Fault) {
			return rejectInjected(ctx, tx, id, worker, j.Fence)
		}
		j.Budget = 1344
		j.Worker = worker
		ok = true
		return event(ctx, tx, id, worker, j.Fence, "claimed", nil)
	})
	if err != nil || !ok {
		return nil, err
	}
	return &j, nil
}

const owned = `task_id=$1 AND worker_id=$2 AND fence=$3 AND status='running'
  AND deadline>statement_timestamp() AND lease_until>statement_timestamp()`

func (s *store) renew(ctx context.Context, j *job) error {
	return pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		if err := lockTask(ctx, tx, j.ID); err != nil {
			return err
		}
		tag, err := tx.Exec(ctx, `UPDATE ft_tasks SET lease_until=least(deadline,statement_timestamp()+interval '4 seconds') WHERE `+owned, j.ID, j.Worker, j.Fence)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return errStale
		}
		return nil
	})
}

func (s *store) settle(ctx context.Context, j *job, result json.RawMessage, failure string) error {
	return pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		if err := lockTask(ctx, tx, j.ID); err != nil {
			return err
		}
		state := "succeeded"
		if failure != "" {
			state = "queued"
			if j.Fence >= attempts {
				state = "failed"
			}
		}
		tag, err := tx.Exec(ctx, `UPDATE ft_tasks SET status=$4,lease_until=NULL,
      retry_at=CASE WHEN $4='queued' THEN statement_timestamp()+$3::bigint*interval '250 milliseconds' END,
      ended_at=CASE WHEN $4='queued' THEN NULL ELSE statement_timestamp() END WHERE `+owned,
			j.ID, j.Worker, j.Fence, state)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return errStale
		}
		switch state {
		case "succeeded":
			_, err = tx.Exec(ctx, "INSERT INTO ft_effects(task_id,worker_id,fence,result) VALUES($1,$2,$3,$4)", j.ID, j.Worker, j.Fence, result)
		case "queued":
			err = enqueue(ctx, tx, j.ID)
		}
		if err != nil {
			return err
		}
		return event(ctx, tx, j.ID, j.Worker, j.Fence, state, map[string]any{"failure": failure})
	})
}

func (s *store) cancel(ctx context.Context, id string) error {
	return pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		if err := lockTask(ctx, tx, id); err != nil {
			return err
		}
		var worker, state string
		var fence int64
		err := tx.QueryRow(ctx, `UPDATE ft_tasks SET status=CASE WHEN deadline<=statement_timestamp() THEN 'timed_out' ELSE 'cancelled' END,
   lease_until=NULL,retry_at=NULL,ended_at=statement_timestamp() WHERE task_id=$1 AND status IN ('queued','running')
   RETURNING worker_id,fence,status`, id).Scan(&worker, &fence, &state)
		if errors.Is(err, pgx.ErrNoRows) {
			return tx.QueryRow(ctx, "SELECT status FROM ft_tasks WHERE task_id=$1", id).Scan(&state)
		}
		if err != nil {
			return err
		}
		return event(ctx, tx, id, worker, fence, state, nil)
	})
}

func (s *store) expire(ctx context.Context) error {
	return pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		rows, err := tx.Query(ctx, `WITH lost AS (
     SELECT task_id FROM ft_tasks WHERE status IN ('queued','running')
      AND (deadline<=statement_timestamp() OR lease_until<=statement_timestamp())
      ORDER BY deadline LIMIT 32 FOR UPDATE SKIP LOCKED
    ) UPDATE ft_tasks t SET
    status=CASE WHEN deadline<=statement_timestamp() THEN 'timed_out' WHEN fence >= $1 THEN 'failed' ELSE 'queued' END,
    lease_until=NULL,retry_at=NULL,ended_at=CASE WHEN deadline<=statement_timestamp() OR fence >= $1 THEN statement_timestamp() END
    FROM lost WHERE t.task_id=lost.task_id RETURNING t.task_id,worker_id,fence,status`, attempts)
		if err != nil {
			return err
		}
		type item struct {
			id, w  string
			f      int64
			status string
		}
		var items []item
		for rows.Next() {
			var r item
			if err = rows.Scan(&r.id, &r.w, &r.f, &r.status); err != nil {
				rows.Close()
				return err
			}
			items = append(items, r)
		}
		if err = rows.Err(); err != nil {
			return err
		}
		for _, r := range items {
			kind := r.status
			if kind == "queued" {
				if err = enqueue(ctx, tx, r.id); err != nil {
					return err
				}
				kind = "lease_expired"
			}
			if err = event(ctx, tx, r.id, r.w, r.f, kind, map[string]any{"source": "sweeper"}); err != nil {
				return err
			}
		}
		return nil
	})
}
