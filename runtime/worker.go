package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"regexp"
	"time"
)

// One graph process per consumer and one request per stream. Closing a broken
// stream discards late replies, so a new claim never reads the previous output.
type graph struct {
	cmd *exec.Cmd
	in  io.WriteCloser
	out *bufio.Reader
}

var errGraph = errors.New("graph execution failed")
var graphErrorCode = regexp.MustCompile("^[A-Za-z_][A-Za-z0-9_]{0,63}$")

type reply struct {
	OK     bool            `json:"ok"`
	Error  string          `json:"error"`
	Result json.RawMessage `json:"result"`
}

func (g *graph) close() {
	graphUp.Store(false)
	if g.cmd == nil {
		return
	}
	_ = g.in.Close()
	_ = g.cmd.Process.Kill()
	_ = g.cmd.Wait()
	*g = graph{}
}
func (g *graph) start(ctx context.Context) error {
	exe := os.Getenv("FT_PYTHON")
	if exe == "" {
		exe = "python"
	}
	cmd := exec.CommandContext(ctx, exe, "-B", "-u", "-m", "durable.entry")
	cmd.Stderr = os.Stderr
	// No AMQP credentials are needed in the graph.
	cmd.Env = append(os.Environ(), "FT_AMQP_URL=")
	if !labEnabled() {
		cmd.Env = append(cmd.Env, "FT_LAB=0")
	}
	in, err := cmd.StdinPipe()
	if err != nil {
		return err
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	g.cmd = cmd
	g.in = in
	g.out = bufio.NewReader(out)
	timer := time.AfterFunc(120*time.Second, func() { _ = cmd.Process.Kill() })
	defer timer.Stop()
	line, err := g.out.ReadBytes('\n')
	var ready struct{ Ready bool }
	if err != nil || json.Unmarshal(line, &ready) != nil || !ready.Ready {
		g.close()
		return errors.New("graph startup failed")
	}
	graphUp.Store(true)
	graphStarted.Store(true)
	return nil
}
func (g *graph) invoke(j *job, done chan<- reply) {
	if !allowFault(j.Fault) {
		done <- reply{Error: "injection_disabled"}
		return
	}
	var r reply
	if json.NewEncoder(g.in).Encode(j) == nil {
		b, err := g.out.ReadBytes('\n')
		if err == nil && json.Unmarshal(b, &r) == nil {
			if !r.OK {
				done <- r
				return
			}
			var identity struct {
				ID     string `json:"task_id"`
				Thread string `json:"thread_id"`
				Status string `json:"status"`
			}
			if json.Unmarshal(r.Result, &identity) == nil && identity.ID == j.ID && identity.Thread == j.Thread && identity.Status != "" {
				done <- r
				return
			}
		}
	}
	done <- reply{Error: "graph_stream_lost"}
}

func (s *store) work(signal context.Context, url, name string) error {
	if !validID.MatchString(name) {
		return errors.New("invalid worker name")
	}
	gate := newDrainGate(signal, 20*time.Second)
	defer gate.stop()
	ctx := gate.ctx
	srv, startErr := s.workerProbes(signal)
	if startErr != nil {
		return startErr
	}
	defer srv.Close()
	var g graph
	if err := g.start(ctx); err != nil {
		return err
	}
	defer g.close()
	pid := os.Getpid()
	touch := func() {
		c, done := context.WithTimeout(ctx, 2*time.Second)
		defer done()
		_, err := s.Exec(c, `INSERT INTO ft_workers(worker_id,pid,subscribed) VALUES ($1,$2,$3) ON CONFLICT(worker_id)
  DO UPDATE SET pid=excluded.pid,seen_at=clock_timestamp(),subscribed=excluded.subscribed`, name, pid, subReady.Load())
		if err != nil && ctx.Err() == nil {
			slog.Warn("worker.heartbeat", "worker_id", name, "error.type", safeError(err))
		}
	}
	stopped := make(chan struct{})
	go func() {
		defer close(stopped)
		tick := time.NewTicker(time.Second)
		defer tick.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
				touch()
			}
		}
	}()
	handle := func(c context.Context, id string) error {
		if !validID.MatchString(id) {
			return nil
		}
		if g.cmd == nil {
			if err := g.start(ctx); err != nil {
				return err
			}
		}
		if err := signal.Err(); err != nil {
			return err
		}
		j, err := s.claim(c, id, name)
		if err != nil || j == nil {
			return err
		}
		c, endAttempt := startAttempt(c, j)
		defer func() { endAttempt(err) }()
		logger := attemptLogger(c, j)
		logger.Info("worker.claimed", "retry", j.Fence > 1)
		responses := make(chan reply, 1)
		go g.invoke(j, responses)
		// Start heartbeats before the graph's expensive retrieval. Never let a stale
		// claim settle, even when the model finishes while cancellation is in flight.
		abandoned := false
		ticker := time.NewTicker(400 * time.Millisecond)
		defer ticker.Stop()
		interrupt := func() {
			_ = g.cmd.Process.Kill()
			<-responses
			g.close()
		}
		for {
			select {
			case <-c.Done():
				interrupt()
				err = c.Err()
				return err
			case <-ticker.C:
				beat, done := context.WithTimeout(c, time.Second)
				if abandoned {
					done()
					if time.Now().UnixMilli() >= j.Deadline {
						interrupt()
						return nil
					}
					continue
				}
				if lateProbe(j) && s.latePaused(beat, j) {
					abandoned = true
					done()
					logger.Warn("worker.late_probe_abandoned")
					continue
				}
				err = s.renew(beat, j)
				done()
				if err != nil {
					interrupt()
					if errors.Is(err, errStale) {
						return nil
					}
					return err
				}
			case r := <-responses:
				if !r.OK {
					if r.Error == "graph_stream_lost" {
						g.close()
					}
					if !graphErrorCode.MatchString(r.Error) {
						r.Error = "execution_failure"
					}
					logger.Warn("worker.graph_failed", "error.type", r.Error)
				}
				txctx, span := begin(c, "worker.settle", j.ID, "")
				err = s.settle(txctx, j, r.Result, r.Error)
				finish(span, err)
				if abandoned && errors.Is(err, errStale) {
					return s.recordRejectedSettle(c, j, r)
				}
				if err == nil && !r.OK {
					err = errGraph
					return nil
				}
				if errors.Is(err, errStale) {
					return nil
				}
				return err
			}
		}
	}
	consume(ctx, url, gate, handle)
	<-stopped
	end, stop := context.WithTimeout(context.Background(), 2*time.Second)
	defer stop()
	_, _ = s.Exec(end, "DELETE FROM ft_workers WHERE worker_id=$1 AND pid=$2", name, pid)
	return nil
}
