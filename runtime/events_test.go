package main

import (
	"bufio"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestEventRequestBounds(t *testing.T) {
	handler := (&store{}).routes()
	for _, tc := range []struct {
		path, header, value string
		want                int
	}{
		{"x/events?limit=0", "", "", 400},
		{"x/events?limit=101", "", "", 400},
		{"x/events?after=9223372036854775808", "", "", 400},
		{"x/events?after=1&before=3", "", "", 400},
		{"x/events?before=0", "", "", 400},
		{"x/events?after=0&after=1", "", "", 400},
		{"x/stream?before=2", "", "", 400},
		{"x/stream?after=%ZZ", "", "", 400},
		{"x/stream", "Last-Event-ID", "-1", 400},
		{"x/stream", "Origin", "http://localhost:9999", 403},
		{"x%2Fy/stream", "", "", 400},
	} {
		r := httptest.NewRequest("GET", "/tasks/"+tc.path, nil)
		r.Host = "localhost:18541"
		if tc.header != "" {
			r.Header.Set(tc.header, tc.value)
		}
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, r)
		if w.Code != tc.want {
			t.Errorf("%s got %d, want %d", tc.path, w.Code, tc.want)
		}
	}
}

// One connection only. Cancelling must still work while the reader is live.
func TestLiveStreamAndReconnect(t *testing.T) {
	s := isolated(t)
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	in := input{ID: "live", Repo: "night", Question: "join", Mode: "mock", Timeout: 60000}
	if ok, err := s.submit(ctx, in); err != nil || !ok {
		t.Fatal(err)
	}
	server := httptest.NewServer(s.routes())
	defer server.Close()
	client := server.Client()
	client.Timeout = 6 * time.Second
	url := server.URL + "/tasks/live/stream?after=0"
	res, err := client.Get(url)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	if res.StatusCode != 200 || !strings.HasPrefix(res.Header.Get("Content-Type"), "text/event-stream") {
		t.Fatal("stream not available", res.StatusCode)
	}
	reader := bufio.NewReader(res.Body)
	for {
		line, err := reader.ReadString('\n')
		if err != nil {
			t.Fatal(err)
		}
		if strings.HasPrefix(line, "id: ") {
			if line != "id: 1\n" {
				t.Fatal("unexpected first id")
			}
			break
		}
	}
	if err := s.cancel(ctx, in.ID); err != nil {
		t.Fatal(err)
	}
	body, err := io.ReadAll(reader)
	if err != nil || !strings.Contains(string(body), "id: 2\n") || !strings.HasSuffix(string(body), "event: done\ndata: {\"status\":\"cancelled\",\"cursor\":2}\n\n") {
		t.Fatal("missing live terminal event", err)
	}
	// The original URL still says after=0, as with a browser reconnect.
	req, err := http.NewRequestWithContext(ctx, "GET", url, nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Last-Event-ID", "1")
	replay, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer replay.Body.Close()
	body, err = io.ReadAll(replay.Body)
	if err != nil || strings.Count(string(body), "\nid: ") != 1 || !strings.Contains(string(body), "id: 2\n") {
		t.Fatal("cursor ignored or repeated event", err)
	}
}

// The quota is for open sockets, not database connections. New subscriptions
// get an explicit backoff while existing streams can still reach completion.
func TestStreamCapacityAndRelease(t *testing.T) {
	s := isolated(t)
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	in := input{ID: "capacity", Repo: "night", Question: "join", Mode: "mock", Timeout: 60000}
	if ok, err := s.submit(ctx, in); err != nil || !ok {
		t.Fatal(err)
	}
	server := httptest.NewServer(s.routes())
	defer server.Close()
	client := server.Client()
	client.Timeout = 6 * time.Second
	open := func(want int) *http.Response {
		t.Helper()
		res, err := client.Get(server.URL + "/tasks/capacity/stream")
		if err != nil {
			t.Fatal(err)
		}
		if res.StatusCode != want {
			res.Body.Close()
			t.Fatal("unexpected subscriber response", res.StatusCode)
		}
		return res
	}
	var readers []io.ReadCloser
	for range streamSlots {
		body := open(200).Body
		defer body.Close()
		readers = append(readers, body)
	}
	limited := open(429)
	limited.Body.Close()
	if limited.Header.Get("Retry-After") == "" {
		t.Fatal("missing backoff")
	}
	if err := s.cancel(ctx, in.ID); err != nil {
		t.Fatal(err)
	}
	for _, body := range readers {
		data, err := io.ReadAll(body)
		if err != nil || !strings.Contains(string(data), "event: done") {
			t.Fatal("open subscribers did not finish", err)
		}
	}
	open(200).Body.Close()
}

func TestEventHistoryAndBoundedSnapshot(t *testing.T) {
	s := isolated(t)
	ctx := context.Background()
	in := input{ID: "hist", Repo: "night", Mode: "mock", Question: "join", Timeout: 60000}
	if ok, err := s.submit(ctx, in); err != nil || !ok {
		t.Fatal(err)
	}
	if _, err := s.Exec(ctx, `CREATE TEMP TABLE checkpoints(thread_id text);
		INSERT INTO ft_events(task_id,kind,detail)
		SELECT 'hist','node',jsonb_build_object('line',chr(10)||'id: 999')
		FROM generate_series(2,103)`); err != nil {
		t.Fatal(err)
	}
	if err := s.cancel(ctx, in.ID); err != nil {
		t.Fatal(err)
	}
	handler := s.routes()
	get := func(path string, status int) []byte {
		t.Helper()
		r := httptest.NewRequest("GET", "/tasks/"+path, nil)
		r.Host = "localhost:18541"
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, r)
		if w.Code != status {
			t.Fatalf("%s returned %d, want %d", path, w.Code, status)
		}
		return w.Body.Bytes()
	}
	for _, tc := range []struct {
		path             string
		first, n, cursor int
		more, truncated  bool
	}{
		{"hist", 55, 50, 0, false, true},
		{"hist/events?after=1&limit=2", 2, 2, 3, true, false},
		{"hist/events?before=55&limit=50", 5, 50, 5, true, false},
		{"hist/events?before=5", 1, 4, 1, false, false},
		{"hist/events?after=104", 0, 0, 104, false, false},
	} {
		var page struct {
			Events    []struct{ ID int }
			Cursor    int
			More      bool `json:"has_more"`
			Truncated bool `json:"events_truncated"`
			Status    string
		}
		err := json.Unmarshal(get(tc.path, 200), &page)
		if err != nil || page.Status != "cancelled" || page.Events == nil || len(page.Events) != tc.n ||
			page.Cursor != tc.cursor || page.More != tc.more || page.Truncated != tc.truncated {
			t.Fatal("wrong page", tc.path, err)
		}
		for i, e := range page.Events {
			if e.ID != tc.first+i {
				t.Fatal("wrong event order", tc.path, e.ID)
			}
		}
	}
	body := string(get("hist/stream", 200))
	if strings.Count(body, "\nid: ") != 104 || strings.Count(body, "event: done") != 1 || !strings.Contains(body, "id: 104\n") {
		t.Fatal("incomplete or malformed replay")
	}
	get("missing/stream", 404)
	get("missing/events", 404)
}
