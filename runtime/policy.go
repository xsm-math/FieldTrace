package main

import (
	"context"
	"encoding/json"
	"errors"

	"github.com/jackc/pgx/v5"
)

// Public clients cannot specify fault, including empty or null values.
// Decode with the caller's size limit and DisallowUnknownFields setting.
func decodeInput(d *json.Decoder, in *input) error {
	if labEnabled() {
		return d.Decode(in)
	}
	var a struct {
		ID       string `json:"task_id"`
		Repo     string `json:"repo"`
		Question string `json:"question"`
		Followup string `json:"followup"`
		Mode     string `json:"mode"`
		Timeout  int64  `json:"timeout_ms"`
	}
	a.Mode, a.Timeout = in.Mode, in.Timeout
	if err := d.Decode(&a); err != nil {
		return err
	}
	*in = input{ID: a.ID, Repo: a.Repo, Question: a.Question, Followup: a.Followup, Mode: a.Mode, Timeout: a.Timeout}
	return nil
}

var errDisabled = errors.New("injection disabled")

// A lab snapshot accidentally restored into the regular service must never
// request a pause, including tasks already put on the broker. The caller
// holds a row lock or acquires it here in the same database transaction.
func rejectInjected(ctx context.Context, tx pgx.Tx, id, worker string, fence int64) error {
	tag, err := tx.Exec(ctx, `UPDATE ft_tasks SET status='failed', lease_until=NULL,
        retry_at=NULL, ended_at=clock_timestamp()
        WHERE task_id=$1 AND (
            ($2='' AND status='queued') OR
            ($2<>'' AND status='running' AND worker_id=$2 AND fence=$3))`, id, worker, fence)
	if err != nil || tag.RowsAffected() == 0 {
		return err
	}
	return event(ctx, tx, id, worker, fence, "failed", map[string]any{"failure": "injection_disabled"})
}
