package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"regexp"
	"strconv"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

var sqlState = regexp.MustCompile("^[0-9A-Z]{5}$")

// Classify wrapped errors without serializing their text, SQL, URIs or stack.
func safeError(e error) string {
	var p *pgconn.PgError
	var op *net.OpError
	switch {
	case e == nil:
		return "ok"
	case errors.Is(e, context.DeadlineExceeded):
		return "timeout"
	case errors.Is(e, context.Canceled):
		return "cancelled"
	case errors.Is(e, errFull):
		return "capacity"
	case errors.Is(e, errConflict):
		return "idempotency_conflict"
	case errors.Is(e, errStale):
		return "lease_lost"
	case errors.Is(e, errNoConfirm):
		return "mq_unconfirmed"
	case errors.Is(e, errReturned):
		return "mq_unroutable"
	case errors.Is(e, errGraph):
		return "graph_failed"
	case errors.Is(e, errRepository):
		return "invalid_repository"
	case errors.Is(e, errOTLPNetwork):
		return "collector_unavailable"
	case errors.Is(e, errOTLPResponse):
		return "collector_rejected"
	case errors.Is(e, errOTLPEndpoint):
		return "invalid_local_otlp_endpoint"
	case errors.As(e, &p) && sqlState.MatchString(p.Code):
		return "postgres_" + p.Code
	case errors.As(e, &op):
		if op.Timeout() {
			return "network_timeout"
		}
		return "network"
	}
	return fmt.Sprintf("%T", e)
}

func run() error {
	if len(os.Args) != 2 {
		return errors.New("expected migrate, index, api, or worker")
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	stopTrace, err := tracing(ctx)
	if err != nil {
		return err
	}
	defer stopTrace()
	if f := os.Getenv("FT_STOP_FILE"); f != "" {
		go func() {
			for {
				select {
				case <-ctx.Done():
					return
				case <-time.After(250 * time.Millisecond):
					if _, err := os.Stat(f); err == nil {
						cancel()
						return
					}
				}
			}
		}()
	}
	dsn := os.Getenv("FT_DATABASE_URL")
	if dsn == "" {
		return errors.New("missing database")
	}
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		return err
	}
	cfg.MaxConns = 6
	cfg.ConnConfig.ConnectTimeout = 4 * time.Second
	cfg.ConnConfig.RuntimeParams["statement_timeout"] = "8000"
	cfg.ConnConfig.RuntimeParams["idle_in_transaction_session_timeout"] = "10000"
	db, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return err
	}
	defer db.Close()
	if err = db.Ping(ctx); err != nil {
		return err
	}
	s := &store{db, 16}
	if n := os.Getenv("FT_CAPACITY"); n != "" {
		v, e := strconv.Atoi(n)
		if e != nil || v < 1 || v > 1000 {
			return errors.New("invalid capacity")
		}
		s.capacity = v
	}
	url := os.Getenv("FT_AMQP_URL")
	switch os.Args[1] {
	case "migrate":
		_, err = db.Exec(ctx, schema)
		return err
	case "index":
		return s.importIndex(ctx)
	case "api":
		return s.api(ctx, url)
	case "worker":
		return s.work(ctx, url, os.Getenv("FT_WORKER_ID"))
	default:
		return errors.New("invalid command")
	}
}
func role() string {
	if len(os.Args) == 2 {
		switch os.Args[1] {
		case "api", "worker", "migrate", "index":
			return os.Args[1]
		}
	}
	return "unknown"
}

func main() {
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr, nil)).With("service", "fieldtrace."+role()))
	if err := run(); err != nil {
		slog.Error("runtime.stopped", "error.type", safeError(err))
		os.Exit(1)
	}
}
