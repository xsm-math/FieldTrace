package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"regexp"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/xsm-math/FieldTrace/runtime/indexer"
)

var repoPattern = regexp.MustCompile("^[a-z][a-z0-9_-]{0,39}$")
var versionPattern = regexp.MustCompile("^[0-9a-f]{64}$")
var errRepository = errors.New("unknown repository")

func validRepo(slug string) bool { return repoPattern.MatchString(slug) }

type repository struct {
	ID      string `json:"id"`
	Name    string `json:"name"`
	Version string `json:"version"`
}

func (s *store) registerRepositories(mux *http.ServeMux) {
	mux.HandleFunc("GET /repositories", func(w http.ResponseWriter, r *http.Request) {
		rows, err := s.Query(r.Context(), "SELECT repo,display_name,version FROM ft_repositories ORDER BY repo='night' DESC,repo")
		if err != nil {
			reject(w, err)
			return
		}
		items, err := pgx.CollectRows(rows, pgx.RowToStructByPos[repository])
		if err != nil {
			reject(w, err)
			return
		}
		respond(w, 200, map[string]any{"repositories": items})
	})
}

func snapshotID(data []byte) string {
	digest := sha256.Sum256(data)
	return hex.EncodeToString(digest[:])
}

// Only the operator CLI can publish. Build, hash and run the actual read-only
// registry + retrieval preflight before opening a database transaction.
func (s *store) importIndex(ctx context.Context) error {
	slug := os.Getenv("FT_INDEX_REPO")
	version := os.Getenv("FT_INDEX_VERSION")
	if !validRepo(slug) || slug == "night" || slug == "coze" || slug == "lake" {
		return errRepository
	}
	var data []byte
	if version == "" {
		bundle, sites, err := indexer.Build("/input")
		if err != nil {
			return fmt.Errorf("index scan: %w", err)
		}
		data, err = json.Marshal(struct {
			Format int             `json:"format"`
			Bundle json.RawMessage `json:"bundle"`
			Sites  json.RawMessage `json:"sites"`
		}{1, bundle, sites})
		if err != nil {
			return err
		}
		version = snapshotID(data)
	} else {
		if !versionPattern.MatchString(version) {
			return errors.New("invalid snapshot id")
		}
		if err := s.QueryRow(ctx, "SELECT payload FROM ft_snapshots WHERE repo=$1 AND version=$2", slug, version).Scan(&data); err != nil {
			return err
		}
	}
	if len(data) > 12<<20 || snapshotID(data) != version {
		return errors.New("invalid snapshot size or digest")
	}
	validate, done := context.WithTimeout(ctx, 75*time.Second)
	defer done()
	cmd := exec.CommandContext(validate, "python", "-B", "-m", "agent16.snapshots", slug+"@"+version)
	cmd.Env = []string{"PYTHONUTF8=1", "HOME=/tmp", "PYTHONHASHSEED=0"}
	cmd.Stdin = bytes.NewReader(data)
	// Never print fields, comments, prompts or partial JSON from untrusted input.
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("index validation: %w", err)
	}
	if err := s.activate(ctx, slug, version, data); err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(repository{slug, slug, version})
}

func (s *store) activate(ctx context.Context, slug, version string, data []byte) error {
	if !validRepo(slug) || !versionPattern.MatchString(version) || snapshotID(data) != version {
		return errRepository
	}
	return pgx.BeginFunc(ctx, s.Pool, func(tx pgx.Tx) error {
		result, err := tx.Exec(ctx, `INSERT INTO ft_snapshots(repo,version,payload) VALUES ($1,$2,$3)
   ON CONFLICT DO NOTHING`, slug, version, data)
		if err != nil {
			return err
		}
		if result.RowsAffected() == 0 {
			var same bool
			if err := tx.QueryRow(ctx, "SELECT payload=$3 FROM ft_snapshots WHERE repo=$1 AND version=$2", slug, version, data).Scan(&same); err != nil {
				return err
			}
			if !same {
				return errors.New("snapshot digest conflict")
			}
		}
		_, err = tx.Exec(ctx, `INSERT INTO ft_repositories(repo,display_name,version) VALUES ($1,$1,$2)
   ON CONFLICT(repo) DO UPDATE SET version=excluded.version,activated_at=clock_timestamp()`, slug, version)
		return err
	})
}
