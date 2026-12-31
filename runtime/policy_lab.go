//go:build fieldtrace_lab

package main

import (
	"context"
	"net/http"
	"os"

	"github.com/jackc/pgx/v5"
)

const compiledForLab = true

// Both the API and worker must be built and started in an isolated lab.
func labEnabled() bool { return os.Getenv("FT_LAB") == "1" }
func allowFault(f string) bool {
	switch f {
	case "":
		return true
	case "before", "uncertain", "committed", "late":
		return labEnabled()
	default:
		return false
	}
}

func (s *store) registerLab(mux *http.ServeMux) {
	if labEnabled() {
		mux.HandleFunc("POST /tasks/{id}/release", s.releaseLate)
		mux.HandleFunc("POST /tasks/{id}/duplicate", func(w http.ResponseWriter, r *http.Request) {
			id := r.PathValue("id")
			tag, err := s.Exec(r.Context(), "INSERT INTO ft_outbox(task_id) SELECT task_id FROM ft_tasks WHERE task_id=$1", id)
			if err != nil {
				reject(w, err)
				return
			}
			if tag.RowsAffected() != 1 {
				reject(w, pgx.ErrNoRows)
				return
			}
			respond(w, 202, map[string]string{"task_id": id})
		})
	}
}

func lateProbe(j *job) bool {
	return labEnabled() && j.Fault == "late" && j.Fence == 1
}

func (s *store) latePaused(ctx context.Context, j *job) bool {
	var paused bool
	err := s.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM ft_events
		WHERE task_id=$1 AND worker_id=$2 AND fence=$3 AND kind='paused' AND detail->>'phase'='late')`,
		j.ID, j.Worker, j.Fence).Scan(&paused)
	return err == nil && paused
}

// The only extra HTTP operation, registered exclusively on the private lab API.
// It adds an event, not a task state mutation. A must not resume until B commits.
func (s *store) releaseLate(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	err := pgx.BeginFunc(r.Context(), s.Pool, func(tx pgx.Tx) error {
		ctx := r.Context()
		if err := lockTask(ctx, tx, id); err != nil {
			return err
		}
		var fence int64
		var released bool
		err := tx.QueryRow(ctx, `SELECT fence,
			EXISTS(SELECT 1 FROM ft_events WHERE task_id=$1 AND kind='late_release')
			FROM ft_tasks WHERE task_id=$1 AND status='succeeded' AND fence>1 AND input->>'fault'='late'
			AND EXISTS(SELECT 1 FROM ft_events WHERE task_id=$1 AND fence=1 AND kind='paused' AND detail->>'phase'='late')`, id).Scan(&fence, &released)
		if err != nil || released {
			return err
		}
		return event(ctx, tx, id, "", fence, "late_release", nil)
	})
	if err != nil {
		reject(w, err)
		return
	}
	respond(w, 202, map[string]string{"task_id": id})
}

func (s *store) recordRejectedSettle(ctx context.Context, j *job, r reply) error {
	attempted := "error"
	if r.OK && r.Error == "" {
		attempted = "success"
	}
	tag, err := s.Exec(ctx, `INSERT INTO ft_events(task_id,worker_id,fence,kind,detail)
		SELECT task_id,$2,$3,'stale_settle_rejected',jsonb_build_object(
		'attempted',$4::text,'winner',worker_id,'winner_fence',fence)
		FROM (SELECT task_id,worker_id,fence FROM ft_tasks
              WHERE task_id=$1 AND status='succeeded' AND worker_id<>$2 AND fence>$3 FOR UPDATE) locked`,
		j.ID, j.Worker, j.Fence, attempted)
	if err == nil && tag.RowsAffected() != 1 {
		return errStale
	}
	return err
}
