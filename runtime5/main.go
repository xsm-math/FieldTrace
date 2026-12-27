// Package main executes a durable, bounded, local FieldTrace job queue.
// A planner may request a single whitelisted operation per turn. Only the
// executor sees external clients. Committed observations survive process death.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
)

type Input struct {
	ID, Repo, Question, Followup string
	History                      []string
	Budget, TimeoutMS            int
}
type Command struct {
	Kind string
	Args json.RawMessage
}
type Observation struct {
	Command
	Data   json.RawMessage
	Tokens int
}
type Event struct {
	At            time.Time
	Stage         string
	Attempt, Code int
	MS            float64
}
type Record struct {
	Input                   Input
	Signature, State, Error string
	Start, Deadline, End    time.Time
	Trace                   []Event
	Journal                 []Observation
	Tokens                  int
	Result                  json.RawMessage
}
type Job struct {
	Record
	done   chan struct{}
	cancel context.CancelFunc
}
type Server struct {
	sync.Mutex
	jobs         map[string]*Job
	q            chan *Job
	dir, backend string
	client       *http.Client
	rejected     int
}

var idRE = regexp.MustCompile("^[a-z0-9][a-z0-9_-]{0,79}$")

func open(dir, backend string, workers, capacity int) (*Server, error) {
	if workers < 1 || capacity < 1 {
		return nil, errors.New("invalid pool size")
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	s := &Server{jobs: map[string]*Job{}, q: make(chan *Job, capacity), dir: dir, backend: backend, client: &http.Client{Timeout: 60 * time.Second}}
	files, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	var pending []*Job
	for _, f := range files {
		if !strings.HasSuffix(f.Name(), ".json") {
			continue
		}
		b, e := os.ReadFile(filepath.Join(dir, f.Name()))
		j := &Job{done: make(chan struct{})}
		if e != nil || json.Unmarshal(b, &j.Record) != nil || !idRE.MatchString(j.Input.ID) || j.Input.ID+".json" != f.Name() {
			return nil, fmt.Errorf("bad checkpoint %s", f.Name())
		}
		if j.End.IsZero() {
			j.Trace = append(j.Trace, Event{Stage: "recover", At: time.Now()})
			j.State = "queued"
			pending = append(pending, j)
		} else {
			close(j.done)
		}
		s.jobs[j.Input.ID] = j
	}
	for i := 0; i < workers; i++ {
		go func() {
			for j := range s.q {
				s.run(j)
			}
		}()
	}
	for _, j := range pending {
		s.q <- j
	}
	return s, nil
}

// One writer per state directory. Serialize before rename. Never acknowledge a failed commit.
func (s *Server) save(j *Job) error {
	name := filepath.Join(s.dir, j.Input.ID+".json")
	b, err := json.Marshal(j.Record)
	if err != nil {
		return err
	}
	f, err := os.OpenFile(name+".tmp", os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	e := f.Close()
	if err != nil {
		return err
	}
	if e != nil {
		return e
	}
	return os.Rename(name+".tmp", name)
}
func (s *Server) finish(j *Job, state, why string) {
	if !j.End.IsZero() {
		return
	}
	j.End = time.Now()
	j.State = state
	j.Error = why
	if j.cancel != nil {
		j.cancel()
	}
	if e := s.save(j); e != nil {
		j.State = "storage_error"
		j.Error = e.Error()
		log.Print(e)
	}
	close(j.done)
}
func (s *Server) post(ctx context.Context, path string, body []byte, out any) (int, error) {
	req, e := http.NewRequestWithContext(ctx, "POST", s.backend+"/"+path, bytes.NewReader(body))
	if e != nil {
		return 400, e
	}
	req.Header.Set("Content-Type", "application/json")
	res, e := s.client.Do(req)
	if e != nil {
		return 0, e
	}
	defer res.Body.Close()
	b, e := io.ReadAll(io.LimitReader(res.Body, 4<<20))
	if e != nil {
		return 0, e
	}
	if res.StatusCode != 200 {
		return res.StatusCode, fmt.Errorf("adapter %d %.160s", res.StatusCode, b)
	}
	return 200, json.Unmarshal(b, out)
}
func (s *Server) call(ctx context.Context, j *Job, stage, path string, in, out any) error {
	b, err := json.Marshal(in)
	if err != nil {
		return err
	}
	for a := 1; a <= 3; a++ {
		start := time.Now()
		code, e := s.post(ctx, path, b, out)
		s.Lock()
		if j.End.IsZero() {
			j.Trace = append(j.Trace, Event{start, stage, a, code, float64(time.Since(start).Microseconds()) / 1000})
		}
		s.Unlock()
		if e == nil || a == 3 || !(code == 0 || code == 429 || code == 502 || code == 503 || code == 504) {
			return e
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(time.Duration(50*a) * time.Millisecond):
		}
	}
	return errors.New("retry limit")
}
func validate(c Command) error {
	var a struct {
		Entity, Query string
		Messages      []struct{ Role, Content string }
		Limit         int
	}
	if len(c.Args) == 0 || len(c.Args) > 131072 || json.Unmarshal(c.Args, &a) != nil {
		return errors.New("bad arguments")
	}
	switch c.Kind {
	case "model":
		if a.Limit > 0 && a.Limit <= 512 && len(a.Messages) > 0 && len(a.Messages) <= 12 {
			return nil
		}
	case "describe":
		if a.Entity != "" && len(a.Entity) <= 512 {
			return nil
		}
	case "lookup":
		if a.Query != "" && len(a.Query) <= 512 {
			return nil
		}
	case "done":
		var v struct{ Status string }
		if json.Unmarshal(c.Args, &v) == nil && (v.Status == "answer" || v.Status == "missing" || v.Status == "unresolved") {
			return nil
		}
	}
	return errors.New("invalid command " + c.Kind)
}
func (s *Server) run(j *Job) {
	s.Lock()
	if !j.End.IsZero() {
		s.Unlock()
		return
	}
	ctx, cancel := context.WithDeadline(context.Background(), j.Deadline)
	defer cancel()
	j.cancel = cancel
	j.State = "planning"
	s.Unlock()
	for {
		var c Command
		err := s.call(ctx, j, "plan", "plan", struct {
			Input   Input
			Journal []Observation
		}{j.Input, j.Journal}, &c)
		if err == nil {
			err = validate(c)
		}
		s.Lock()
		if !j.End.IsZero() {
			s.Unlock()
			return
		}
		if ctx.Err() != nil {
			s.finish(j, "timeout", ctx.Err().Error())
			s.Unlock()
			return
		}
		if err != nil {
			s.finish(j, "failed", err.Error())
			s.Unlock()
			return
		}
		if c.Kind == "done" {
			j.Result = c.Args
			s.finish(j, "complete", "")
			s.Unlock()
			return
		}
		if len(j.Journal) >= 24 || c.Kind == "model" && j.Tokens >= j.Input.Budget {
			s.finish(j, "budget", "step or token limit")
			s.Unlock()
			return
		}
		j.State = c.Kind
		index := len(j.Journal)
		s.Unlock()
		var resp struct {
			Data   json.RawMessage
			Tokens int
		}
		err = s.call(ctx, j, c.Kind, "act", struct {
			ID, Repo string
			Index    int
			Command  Command
		}{j.Input.ID, j.Input.Repo, index, c}, &resp)
		s.Lock()
		if !j.End.IsZero() {
			s.Unlock()
			return
		}
		if ctx.Err() != nil {
			s.finish(j, "timeout", ctx.Err().Error())
			s.Unlock()
			return
		}
		if err != nil {
			s.finish(j, "failed", err.Error())
			s.Unlock()
			return
		}
		if len(resp.Data) == 0 || resp.Tokens < 0 || (c.Kind == "model") != (resp.Tokens > 0) {
			s.finish(j, "failed", "invalid observation")
			s.Unlock()
			return
		}
		j.Journal = append(j.Journal, Observation{c, resp.Data, resp.Tokens})
		j.Tokens += resp.Tokens
		j.State = "planning"
		if j.Tokens > j.Input.Budget {
			s.finish(j, "budget", "post-call token limit")
			s.Unlock()
			return
		}
		if err = s.save(j); err != nil {
			s.finish(j, "storage_error", err.Error())
			s.Unlock()
			return
		}
		s.Unlock()
	}
}

func (s *Server) submit(in Input) (*Job, int) {
	if !idRE.MatchString(in.ID) || !idRE.MatchString(in.Repo) || strings.TrimSpace(in.Question) == "" || len(in.Question) > 4096 || len(in.Followup) > 2048 || in.TimeoutMS < 0 || in.TimeoutMS > 600000 || in.Budget < 0 {
		return nil, 400
	}
	raw, _ := json.Marshal(in)
	sig := fmt.Sprintf("%x", sha256.Sum256(raw))
	if j := s.jobs[in.ID]; j != nil {
		if sig != j.Signature {
			return nil, 409
		}
		return j, 200
	}
	if len(s.q) == cap(s.q) {
		s.rejected++
		return nil, 429
	}
	if in.Budget == 0 {
		in.Budget = 16000
	}
	if in.TimeoutMS == 0 {
		in.TimeoutMS = 90000
	}
	total := 0
	for i := len(in.History) - 1; i >= 0; i-- {
		total += len(in.History[i])
		if len(in.History)-i > 4 || total > 2048 {
			in.History = in.History[i+1:]
			break
		}
	}
	now := time.Now()
	j := &Job{Record: Record{Input: in, Signature: sig, State: "queued", Start: now, Deadline: now.Add(time.Duration(in.TimeoutMS) * time.Millisecond)}, done: make(chan struct{})}
	if err := s.save(j); err != nil {
		log.Print(err)
		return nil, 500
	}
	s.jobs[in.ID] = j
	s.q <- j
	return j, 202
}
func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	var in Input
	if r.Method == "POST" && r.URL.Path == "/jobs" {
		d := json.NewDecoder(http.MaxBytesReader(w, r.Body, 32768))
		d.DisallowUnknownFields()
		if d.Decode(&in) != nil || d.Decode(&struct{}{}) != io.EOF {
			w.WriteHeader(400)
			return
		}
	}
	s.Lock()
	defer s.Unlock()
	if r.Method == "GET" && r.URL.Path == "/metrics" {
		counts := map[string]int{"rejected": s.rejected, "queue_depth": len(s.q)}
		for _, v := range s.jobs {
			counts[v.State]++
			counts["tokens"] += v.Tokens
		}
		json.NewEncoder(w).Encode(counts)
		return
	}
	var j *Job
	code := 200
	switch {
	case r.Method == "POST" && r.URL.Path == "/jobs":
		j, code = s.submit(in)
	case (r.Method == "GET" || r.Method == "DELETE") && strings.HasPrefix(r.URL.Path, "/jobs/"):
		j = s.jobs[strings.TrimPrefix(r.URL.Path, "/jobs/")]
		if j == nil {
			code = 404
		} else if r.Method == "DELETE" {
			s.finish(j, "cancelled", "cancel requested")
		}
	default:
		code = 404
	}
	if j == nil {
		w.WriteHeader(code)
		return
	}
	if r.URL.Query().Has("wait") {
		s.Unlock()
		select {
		case <-j.done:
		case <-r.Context().Done():
		}
		s.Lock()
	}
	b, e := json.Marshal(j.Record)
	if e != nil {
		w.WriteHeader(500)
		return
	}
	s.Unlock()
	defer s.Lock()
	w.WriteHeader(code)
	w.Write(b)
}
func main() {
	port := flag.Int("port", 17051, "loopback listener")
	backend := flag.Int("backend", 17052, "local adapter port")
	dir := flag.String("dir", "journal5", "single-writer checkpoints")
	workers := flag.Int("workers", 4, "worker count")
	cap := flag.Int("queue", 16, "waiting slots")
	flag.Parse()
	s, e := open(*dir, fmt.Sprintf("http://127.0.0.1:%d", *backend), *workers, *cap)
	if e != nil {
		log.Fatal(e)
	}
	srv := &http.Server{Addr: fmt.Sprintf("127.0.0.1:%d", *port), Handler: s, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second}
	log.Fatal(srv.ListenAndServe())
}
