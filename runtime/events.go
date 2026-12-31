package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5"
)

const (
	streamRoute = "GET /tasks/{id}/stream"
	streamSlots = 16 // per API process, independent of the worker admission quota
)

type eventQuery struct {
	cursor int64
	limit  int
	before bool
}

func parseEventQuery(r *http.Request, stream bool) (eventQuery, bool) {
	q := eventQuery{limit: 50}
	args, err := url.ParseQuery(r.URL.RawQuery)
	if err != nil || !validID.MatchString(r.PathValue("id")) || (args.Has("after") && args.Has("before")) {
		return q, false
	}
	for key, values := range args {
		if len(values) != 1 {
			return q, false
		}
		value, err := strconv.ParseUint(values[0], 10, 63)
		if err != nil {
			return q, false
		}
		switch {
		case key == "after":
			q.cursor = int64(value)
		case !stream && key == "before" && value > 0:
			q.cursor, q.before = int64(value), true
		case !stream && key == "limit" && value > 0 && value <= 100:
			q.limit = int(value)
		default:
			return q, false
		}
	}
	// EventSource keeps the original query string across reconnects.
	if ids := r.Header.Values("Last-Event-ID"); stream && len(ids) != 0 {
		last, err := strconv.ParseUint(ids[0], 10, 63)
		if err != nil || len(ids) != 1 {
			return q, false
		}
		q.cursor = int64(last)
	}
	return q, true
}

type eventRow struct {
	id int64
	json.RawMessage
}

type eventPage struct {
	Status  string     `json:"status"`
	Events  []eventRow `json:"events"`
	HasMore bool       `json:"has_more"`
	Cursor  int64      `json:"cursor"`
}

// Read status and one keyset page from a single MVCC snapshot. The task row
// lock serializes lifecycle writers before they allocate event IDs. There is
// no global ordering guarantee between tasks. No DB connection is retained
// when a slow client is reading or waiting for the next poll.
func (s *store) readEvents(ctx context.Context, id string, q eventQuery) (eventPage, error) {
	page := eventPage{Cursor: q.cursor, Events: []eventRow{}}
	order := "> $2 ORDER BY id ASC"
	if q.before {
		order = "< $2 ORDER BY id DESC"
	}
	rows, err := s.Query(ctx, `SELECT t.status, coalesce(e.id,0), to_jsonb(e)
		FROM ft_tasks t LEFT JOIN LATERAL (
			SELECT * FROM ft_events WHERE task_id=t.task_id AND id `+order+` LIMIT $3
		) e ON true WHERE t.task_id=$1 ORDER BY e.id ASC`, id, q.cursor, q.limit+1)
	if err != nil {
		return page, err
	}
	defer rows.Close()
	for rows.Next() {
		var e eventRow
		if err := rows.Scan(&page.Status, &e.id, &e.RawMessage); err != nil {
			return page, err
		}
		if e.id > 0 {
			page.Events = append(page.Events, e)
		}
	}
	if err := rows.Err(); err != nil {
		return page, err
	}
	if page.Status == "" {
		return page, pgx.ErrNoRows
	}
	if len(page.Events) > q.limit {
		page.HasMore = true
		if q.before {
			page.Events = page.Events[1:]
		} else {
			page.Events = page.Events[:q.limit]
		}
	}
	if n := len(page.Events); n > 0 {
		page.Cursor = page.Events[n-1].id
		if q.before {
			page.Cursor = page.Events[0].id
		}
	}
	return page, nil
}

func (s *store) registerEvents(mux *http.ServeMux) {
	slots := make(chan struct{}, streamSlots)
	mux.HandleFunc("GET /tasks/{id}/events", func(w http.ResponseWriter, r *http.Request) {
		q, ok := parseEventQuery(r, false)
		if !ok {
			respond(w, 400, map[string]string{"error": "invalid event query"})
			return
		}
		page, err := s.readEvents(r.Context(), r.PathValue("id"), q)
		if err != nil {
			reject(w, err)
			return
		}
		respond(w, 200, page)
	})
	mux.HandleFunc(streamRoute, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.Header().Set("Allow", "GET")
			http.Error(w, "requires GET", 405)
			return
		}
		if origin := r.Header.Get("Origin"); origin != "" && origin != "http://"+r.Host {
			http.Error(w, "origin", 403)
			return
		}
		q, ok := parseEventQuery(r, true)
		if !ok {
			respond(w, 400, map[string]string{"error": "invalid stream cursor"})
			return
		}
		select {
		case slots <- struct{}{}:
			defer func() { <-slots }()
		default:
			w.Header().Set("Retry-After", "2")
			respond(w, 429, map[string]string{"error": "stream capacity reached"})
			return
		}
		s.streamEvents(w, r, q)
	})
}

func writeFrame(w http.ResponseWriter, format string, args ...any) error {
	control := http.NewResponseController(w)
	if err := control.SetWriteDeadline(time.Now().Add(3 * time.Second)); err != nil && !errors.Is(err, http.ErrNotSupported) {
		return err
	}
	defer control.SetWriteDeadline(time.Time{})
	if _, err := fmt.Fprintf(w, format, args...); err != nil {
		return err
	}
	return control.Flush()
}

func (s *store) streamEvents(w http.ResponseWriter, r *http.Request, q eventQuery) {
	ctx, cancel := context.WithTimeout(r.Context(), 11*time.Minute)
	defer cancel()
	id := r.PathValue("id")
	poll := time.NewTicker(400 * time.Millisecond)
	defer poll.Stop()
	var lastWrite time.Time
	for ctx.Err() == nil {
		read, stop := context.WithTimeout(ctx, 2*time.Second)
		page, err := s.readEvents(read, id, q)
		stop()
		if err != nil {
			if lastWrite.IsZero() {
				reject(w, err)
			}
			// Once started, EOF prompts reconnection using the last flushed ID.
			return
		}
		if lastWrite.IsZero() {
			w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
			w.Header().Set("Cache-Control", "no-store, no-transform")
			w.Header().Set("X-Accel-Buffering", "no")
			w.Header().Set("X-Content-Type-Options", "nosniff")
			if writeFrame(w, "retry: 1500\n\n") != nil {
				return
			}
			lastWrite = time.Now()
		}
		for _, e := range page.Events {
			if ctx.Err() != nil || writeFrame(w, "id: %d\ndata: %s\n\n", e.id, e.RawMessage) != nil {
				return
			}
			lastWrite = time.Now()
		}
		q.cursor = page.Cursor
		if page.HasMore {
			continue
		}
		if page.Status != "running" && page.Status != "queued" {
			// done marks task termination. Later duplicate-delivery diagnostics
			// remain available through /events or a new stream at this cursor.
			_ = writeFrame(w, "event: done\ndata: {\"status\":%q,\"cursor\":%d}\n\n", page.Status, page.Cursor)
			return
		}
		if time.Since(lastWrite) >= 8*time.Second {
			if writeFrame(w, ": keep-alive\n\n") != nil {
				return
			}
			lastWrite = time.Now()
		}
		select {
		case <-ctx.Done():
			return
		case <-poll.C:
		}
	}
}
