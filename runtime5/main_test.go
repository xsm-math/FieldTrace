package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func testDir(t *testing.T) string {
	d, err := os.MkdirTemp("", "ft5-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(d) })
	return d
}

func TestValidation(t *testing.T) {
	for _, c := range []Command{
		{"shell", json.RawMessage("{}")},
		{"lookup", json.RawMessage("{}")},
		{"describe", json.RawMessage("null")},
		{"model", json.RawMessage(`{"Messages":[{}],"Limit":1024}`)},
		{"done", json.RawMessage(`{"Status":"invented"}`)},
	} {
		if validate(c) == nil {
			t.Errorf("unexpected acceptance %s", c.Kind)
		}
	}
	for _, id := range []string{"../x", "a/b", "", strings.Repeat("x", 81)} {
		if idRE.MatchString(id) {
			t.Errorf("invalid id %s", id)
		}
	}
}
func TestStateMachine(t *testing.T) {
	var tries atomic.Int32
	adapter := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/act" {
			if tries.Add(1) == 1 {
				w.WriteHeader(503)
				return
			}
			w.Write([]byte(`{"Data":{"Status":"missing"},"Tokens":0}`))
			return
		}
		var req Record
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			t.Error(err)
			return
		}
		if len(req.Input.History) > 4 {
			t.Error("context overflow")
		}
		if len(req.Journal) == 0 {
			w.Write([]byte(`{"Kind":"lookup","Args":{"Query":"x"}}`))
			return
		}
		w.Write([]byte(`{"Kind":"done","Args":{"status":"missing"}}`))
	}))
	defer adapter.Close()
	dir := testDir(t)
	s, err := open(dir, adapter.URL, 2, 3)
	if err != nil {
		t.Fatal(err)
	}
	defer close(s.q)
	inp := Input{ID: "a", Question: "x", Repo: "src", History: []string{"0", "1", "2", "3", "4"}}
	send := func(s *Server, x Input) int {
		b, _ := json.Marshal(x)
		w := httptest.NewRecorder()
		s.ServeHTTP(w, httptest.NewRequest("POST", "/jobs?wait", bytes.NewReader(b)))
		return w.Code
	}
	if send(s, inp) != 202 || send(s, inp) != 200 || tries.Load() != 2 {
		t.Fatal("dedup or retry")
	}
	j := s.jobs["a"]
	if j.State != "complete" || len(j.Trace) != 4 || len(j.Journal) != 1 {
		t.Fatal(j.State)
	}
	restored, err := open(dir, adapter.URL, 1, 1)
	if err != nil {
		t.Fatal(err)
	}
	defer close(restored.q)
	if send(restored, inp) != 200 || tries.Load() != 2 {
		t.Fatal("duplicate execution after restart")
	}
	inp.Question = "different"
	if send(restored, inp) != 409 {
		t.Fatal("conflict")
	}
}
func TestCorruption(t *testing.T) {
	dir := testDir(t)
	if err := os.WriteFile(filepath.Join(dir, "a.json"), []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := open(dir, "", 1, 1); err == nil {
		t.Fatal("corrupt record accepted")
	}
}
func TestDeadline(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { time.Sleep(100 * time.Millisecond) }))
	defer server.Close()
	s, err := open(testDir(t), server.URL, 1, 1)
	if err != nil {
		t.Fatal(err)
	}
	defer close(s.q)
	s.Lock()
	j, code := s.submit(Input{ID: "a", Question: "question", Repo: "test", TimeoutMS: 20})
	s.Unlock()
	if code != 202 {
		t.Fatal(code)
	}
	<-j.done
	if j.State != "timeout" {
		t.Fatal(j.State)
	}
}

func TestSimultaneousDuplicate(t *testing.T) {
	var requests atomic.Int32
	adapter := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		time.Sleep(30 * time.Millisecond)
		w.Write([]byte(`{"Kind":"done","Args":{"status":"missing"}}`))
	}))
	defer adapter.Close()
	s, err := open(testDir(t), adapter.URL, 4, 8)
	if err != nil {
		t.Fatal(err)
	}
	defer close(s.q)
	status := make(chan int, 64)
	for i := 0; i < 64; i++ {
		go func() {
			w := httptest.NewRecorder()
			r := httptest.NewRequest("POST", "/jobs?wait", strings.NewReader(`{"ID":"same","Repo":"x","Question":"a"}`))
			s.ServeHTTP(w, r)
			status <- w.Code
		}()
	}
	counts := map[int]int{}
	for i := 0; i < 64; i++ {
		counts[<-status]++
	}
	if counts[200] != 63 || counts[202] != 1 || requests.Load() != 1 {
		t.Fatalf("responses %v planner %d", counts, requests.Load())
	}
}
