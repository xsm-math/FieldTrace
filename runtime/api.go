package main

import (
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

//go:embed index.html
var index []byte
var validID = regexp.MustCompile("^[a-z0-9][a-z0-9_-]{0,79}$")

func valid(i input) bool {
	return validID.MatchString(i.ID) && validRepo(i.Repo) &&
		strings.TrimSpace(i.Question) != "" && len(i.Question) <= 4096 && len(i.Followup) <= 2048 &&
		!strings.ContainsRune(i.Question+i.Followup, 0) && i.Timeout >= 250 && i.Timeout <= 600000 &&
		(i.Mode == "mock" || i.Mode == "qwen") && allowFault(i.Fault)
}

func respond(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}
func reject(w http.ResponseWriter, err error) {
	code, reason := 503, "storage unavailable"
	switch {
	case errors.Is(err, errRepository):
		code, reason = 400, "unknown repository"
	case errors.Is(err, errConflict):
		code, reason = 409, "task_id reused with different input"
	case errors.Is(err, pgx.ErrNoRows):
		code, reason = 404, "unknown task"
	case errors.Is(err, errFull):
		w.Header().Set("Retry-After", "1")
		code, reason = 429, "queue full"
	default:
		log.Printf("storage: %s", safeError(err))
	}
	respond(w, code, map[string]string{"error": reason})
}

// One statement gives the reader a consistent snapshot of task, result and audit counters.
const snapshot = `SELECT jsonb_build_object(
 'task_id',t.task_id,'thread_id',t.thread_id,'status',t.status,'worker_id',t.worker_id,'fence',t.fence,
 'created_at',t.created_at,'deadline',t.deadline,'ended_at',t.ended_at,'lease_until',t.lease_until,
 'question',t.input->>'question','index_version',t.index_version,'trace_id',split_part(t.traceparent,'-',2),
 'mode',t.input->>'mode','repo',t.input->>'repo','result',b.result,'effect_count',CASE WHEN b.task_id IS NULL THEN 0 ELSE 1 END,
 'receipt_count',(SELECT count(*) FROM ft_receipts WHERE task_id=t.task_id),
 'checkpoint_count',(SELECT count(*) FROM checkpoints WHERE thread_id=t.thread_id),
 'events',COALESCE((SELECT jsonb_agg(to_jsonb(e) ORDER BY e.id) FROM (
    SELECT * FROM ft_events WHERE task_id=t.task_id ORDER BY id DESC LIMIT 50
 ) e),'[]'::jsonb),
 'events_truncated',EXISTS(SELECT 1 FROM ft_events WHERE task_id=t.task_id OFFSET 50)
 ) FROM ft_tasks t LEFT JOIN ft_effects b USING(task_id) WHERE t.task_id=$1`

func (s *store) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /{$}", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'")
		w.Write(index)
	})
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) {
		var workers, pids, ready json.RawMessage
		err := s.QueryRow(r.Context(), `SELECT coalesce(jsonb_agg(worker_id ORDER BY worker_id),'[]'::jsonb),coalesce(jsonb_object_agg(worker_id,pid),'{}'::jsonb),
        coalesce(jsonb_agg(worker_id ORDER BY worker_id) FILTER (WHERE subscribed),'[]'::jsonb)
  FROM ft_workers WHERE seen_at>clock_timestamp()-interval '7 seconds'`).Scan(&workers, &pids, &ready)
		if err != nil {
			reject(w, err)
			return
		}
		respond(w, 200, map[string]any{"ok": true, "broker": pubReady.Load(), "model": os.Getenv("FT_ALLOW_QWEN") == "1", "workers": workers, "ready_workers": ready, "pids": pids, "pid": os.Getpid(), "capacity": s.capacity, "lab": labEnabled()})
	})
	mux.HandleFunc("POST /tasks", func(w http.ResponseWriter, r *http.Request) {
		in := input{Timeout: 120000, Mode: "mock"}
		d := json.NewDecoder(http.MaxBytesReader(w, r.Body, 32768))
		d.DisallowUnknownFields()
		if decodeInput(d, &in) != nil || d.Decode(&struct{}{}) != io.EOF || !valid(in) {
			respond(w, 400, map[string]string{"error": "invalid task"})
			return
		}
		if in.Mode == "qwen" && os.Getenv("FT_ALLOW_QWEN") != "1" {
			respond(w, 400, map[string]string{"error": "local model not enabled"})
			return
		}
		ctx, span := begin(r.Context(), "api.admit", in.ID, "")
		created, err := s.submit(ctx, in)
		finish(span, err)
		if err != nil {
			reject(w, err)
			return
		}
		status := 200
		if created {
			status = 202
		}
		w.Header().Set("Location", "/tasks/"+in.ID)
		respond(w, status, map[string]any{"task_id": in.ID, "created": created})
	})
	mux.HandleFunc("GET /tasks/{id}", func(w http.ResponseWriter, r *http.Request) {
		var b json.RawMessage
		if err := s.QueryRow(r.Context(), snapshot, r.PathValue("id")).Scan(&b); err != nil {
			reject(w, err)
			return
		}
		respond(w, 200, b)
	})
	mux.HandleFunc("POST /tasks/{id}/cancel", func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("id")
		if err := s.cancel(r.Context(), id); err != nil {
			reject(w, err)
			return
		}
		respond(w, 200, map[string]string{"task_id": id})
	})
	s.registerLab(mux)
	s.registerEvents(mux)
	s.registerRepositories(mux)
	s.registerMetrics(mux)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !permittedHost(r.Host) {
			http.Error(w, "local only", 403)
			return
		}
		if r.Method == "POST" {
			if o := r.Header.Get("Origin"); o != "" && o != "http://"+r.Host {
				http.Error(w, "origin", 403)
				return
			}
			if typ, _, _ := strings.Cut(r.Header.Get("Content-Type"), ";"); typ != "application/json" {
				http.Error(w, "requires JSON", 415)
				return
			}
		}
		// Streams enforce a separate lifetime and per-query / per-flush deadlines.
		if _, pattern := mux.Handler(r); pattern == streamRoute {
			mux.ServeHTTP(w, r)
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 6*time.Second)
		defer cancel()
		mux.ServeHTTP(w, r.WithContext(ctx))
	})
}

func (s *store) api(ctx context.Context, url string) error {
	go pump(ctx, url, s.next)
	go func() {
		ticks := time.NewTicker(200 * time.Millisecond)
		defer ticks.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticks.C:
				c, done := context.WithTimeout(ctx, 3*time.Second)
				if err := s.expire(c); err != nil && ctx.Err() == nil {
					log.Printf("sweep %s", safeError(err))
				}
				done()
			}
		}
	}()
	srv := http.Server{Addr: ":18535", Handler: s.probes(ctx, false, s.routes()), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, WriteTimeout: 12 * time.Second, IdleTimeout: 20 * time.Second,
		BaseContext: func(net.Listener) context.Context { return ctx }}
	finished := make(chan struct{})
	go func() {
		<-ctx.Done()
		tail, done := context.WithTimeout(context.Background(), 5*time.Second)
		defer done()
		_ = srv.Shutdown(tail)
		close(finished)
	}()
	if err := srv.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	<-finished
	return nil
}
