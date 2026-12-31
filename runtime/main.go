package main

import (
	"context"
	"errors"
	"fmt"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
	"log"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"
)

func safeError(e error) string {
	var p *pgconn.PgError
	if errors.As(e, &p) {
		return p.Code + " " + p.Message
	}
	return fmt.Sprintf("%T", e)
}
func run() error {
	if len(os.Args) != 2 {
		return errors.New("expected migrate, api, or worker")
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
	case "api":
		return s.api(ctx, url)
	case "worker":
		return s.work(ctx, url, os.Getenv("FT_WORKER_ID"))
	default:
		return errors.New("invalid command")
	}
}
func main() {
	if err := run(); err != nil {
		log.Fatal(safeError(err))
	}
}
