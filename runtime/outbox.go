package main

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
)

// A claim version protects a single outbox row. It never grants task ownership:
// only claim() can advance a task fence. Expiration uses the database clock.
type publication struct {
	row, generation int64
	id, parent      string
	envelope        []byte
}

func (s *store) reservePublication(ctx context.Context) (*publication, error) {
	var m publication
	err := s.QueryRow(ctx, `WITH picked AS (
        SELECT o.id,t.traceparent,t.input
        FROM ft_outbox o JOIN ft_tasks t USING(task_id)
        WHERE o.published_at IS NULL AND o.ready_at<=statement_timestamp()
        AND (o.claim_until IS NULL OR o.claim_until<=statement_timestamp())
        ORDER BY o.ready_at,o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED
    ) UPDATE ft_outbox o
      SET claim_generation=claim_generation+1,claim_until=clock_timestamp()+interval '8 seconds'
      FROM picked p WHERE o.id=p.id
      RETURNING o.id,o.claim_generation,o.task_id,p.traceparent,p.input`).
		Scan(&m.row, &m.generation, &m.id, &m.parent, &m.envelope)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &m, nil
}

// The broker can accept a message before this transaction commits. If this
// process dies the next publisher may send it again. Task fences, receipts and
// the unique effect key make that safe; this is still at-least-once delivery.
func (s *store) completePublication(ctx context.Context, m *publication, quarantine bool) error {
	return pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		// Every event writer for this task takes the same row lock before it
		// obtains an event ID. A cursor must not skip a later-committing event.
		// Acquire locks before testing expiry; a lock wait may consume the lease.
		if _, err := tx.Exec(ctx, `SELECT 1 FROM ft_tasks t JOIN ft_outbox o USING(task_id)
            WHERE t.task_id=$1 AND o.id=$2 FOR UPDATE OF t,o`, m.id, m.row); err != nil {
			return err
		}
		const ownedRow = ` WHERE id=$1 AND task_id=$2 AND claim_generation=$3
             AND published_at IS NULL AND claim_until>statement_timestamp()`
		query := `UPDATE ft_outbox SET published_at=clock_timestamp(),claim_until=NULL` + ownedRow
		if quarantine {
			query = `DELETE FROM ft_outbox` + ownedRow
		}
		tag, err := tx.Exec(ctx, query, m.row, m.id, m.generation)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return errStale
		}
		if quarantine {
			return rejectInjected(ctx, tx, m.id, "", 0)
		}
		return event(ctx, tx, m.id, "", 0, "published", map[string]any{
			"outbox_id": m.row, "generation": m.generation,
		})
	})
}

// A failed publish closes the AMQP session. Release early for the reconnect
// loop where possible; a crash or unavailable database falls back to expiry.
// A late failure must not revoke somebody else's right to publish.
func (s *store) releasePublication(ctx context.Context, m *publication) error {
	_, err := s.Exec(ctx, `UPDATE ft_outbox SET claim_until=NULL
        WHERE id=$1 AND claim_generation=$2 AND published_at IS NULL`, m.row, m.generation)
	return err
}

func (s *store) next(ctx context.Context, publish func(context.Context, string) error) (bool, error) {
	ctx, stop := context.WithTimeout(ctx, 6*time.Second)
	defer stop()
	m, err := s.reservePublication(ctx)
	if err != nil || m == nil {
		return false, err
	}
	var in input
	if json.Unmarshal(m.envelope, &in) != nil || !allowFault(in.Fault) {
		return true, s.completePublication(ctx, m, true)
	}
	// reservePublication has fully committed. No connection or row lock is
	// held while waiting for mandatory return / publisher confirmation.
	pubctx, span := begin(ctx, "outbox.publish", m.id, m.parent)
	err = publish(pubctx, m.id)
	finish(span, err)
	if err != nil {
		if releaseErr := s.releasePublication(ctx, m); releaseErr != nil {
			return true, errors.Join(err, releaseErr)
		}
		return true, err
	}
	return true, s.completePublication(ctx, m, false)
}
