// Package indexer projects a trusted local Go tree into the read-only FieldTrace
// graph and a strictly matching set of source lines. It never runs user code,
// loads Go packages, invokes a compiler, or fetches modules.
package indexer

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"
)

const (
	maxFiles     = 12000
	maxFileBytes = 4 << 20
	maxBytes     = 96 << 20
	maxEntities  = 2048
	maxFields    = 50000
	maxSiteBytes = 8192
)

func safePath(path string) bool {
	return utf8.ValidString(path) && !strings.ContainsAny(path, "\\:") && strings.IndexFunc(path, unicode.IsControl) == -1
}

func readSource(root *os.Root, path string) ([]byte, error) {
	local, err := filepath.Localize(path)
	if err != nil {
		return nil, err
	}
	stat, err := root.Lstat(local)
	if err != nil || !stat.Mode().IsRegular() || stat.Size() > maxFileBytes {
		return nil, fmt.Errorf("expected a bounded regular file: %s", path)
	}
	f, err := root.Open(local)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !os.SameFile(info, stat) {
		return nil, fmt.Errorf("source changed during scan: %s", path)
	}
	data, err := io.ReadAll(io.LimitReader(f, maxFileBytes+1))
	if err != nil || len(data) > maxFileBytes || !utf8.Valid(data) {
		return nil, fmt.Errorf("invalid or oversized Go file: %s", path)
	}
	return data, nil
}

// collectSites mirrors agent16.tools._lines. All line numbers are physical
// positions: a //line directive may not redirect the projection. Never store a
// whole file. Reread only indexed files, checking the first-pass digest.
func collectSites(root *os.Root, c *Catalog, manifest map[string][32]byte) ([]byte, error) {
	seen := map[Loc]bool{}
	for _, m := range c.Models {
		seen[m.Loc] = true
		for _, f := range m.Fields {
			seen[f.Loc] = true
		}
	}
	for _, edge := range c.Links {
		seen[edge.Evidence] = true
		for _, part := range edge.And {
			seen[part.Evidence] = true
		}
	}
	locs := make([]Loc, 0, len(seen))
	for site := range seen {
		locs = append(locs, site)
	}
	sort.Slice(locs, func(i, j int) bool {
		if locs[i].File != locs[j].File {
			return locs[i].File < locs[j].File
		}
		return locs[i].Line < locs[j].Line
	})
	last := ""
	var lines [][]byte
	out := make([][3]any, 0, len(locs))
	for _, site := range locs {
		if last != site.File {
			data, err := readSource(root, site.File)
			if err != nil {
				return nil, err
			}
			if sha256.Sum256(data) != manifest[site.File] {
				return nil, fmt.Errorf("source changed between passes: %s", site.File)
			}
			lines = bytes.Split(data, []byte{'\n'})
			last = site.File
		}
		if site.Line < 1 || site.Line > len(lines) {
			return nil, fmt.Errorf("source line outside file")
		}
		line := bytes.TrimSuffix(lines[site.Line-1], []byte{'\r'})
		if len(line) > maxSiteBytes || len(bytes.TrimSpace(line)) == 0 {
			return nil, fmt.Errorf("invalid evidence at %s:%d", site.File, site.Line)
		}
		out = append(out, [3]any{site.File, site.Line, string(line)})
	}
	return json.Marshal(out)
}

// Build returns the graph bundle and its allowlisted source projection in
// deterministic JSON. SourceSHA256 covers all included paths and file bytes,
// including changes outside the allowlist. The caller owns version publication.
func Build(dir string) (bundle, sites []byte, err error) {
	if dir == "" {
		return nil, nil, fmt.Errorf("missing source directory")
	}
	dir = filepath.Clean(dir)
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
		return nil, nil, fmt.Errorf("expected an unlinked source directory")
	}
	root, err := os.OpenRoot(dir)
	if err != nil {
		return nil, nil, err
	}
	defer root.Close()
	c, manifest, err := index(root)
	if err != nil {
		return nil, nil, err
	}
	sites, err = collectSites(root, c, manifest)
	if err != nil {
		return nil, nil, err
	}
	bundle, err = json.Marshal(struct {
		Graph *Catalog `json:"graph"`
		Extra []Edge   `json:"extra"`
	}{c, []Edge{}})
	if err != nil {
		return nil, nil, err
	}
	return bundle, sites, nil
}
