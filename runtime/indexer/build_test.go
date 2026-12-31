package indexer

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func writeGo(t *testing.T, dir, rel, src string) {
	t.Helper()
	file := filepath.Join(dir, rel)
	if err := os.MkdirAll(filepath.Dir(file), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(file, []byte(strings.ReplaceAll(src, "~", "`")), 0600); err != nil {
		t.Fatal(err)
	}
}

func mustBuild(t *testing.T, dir string) (Catalog, []byte, []byte) {
	t.Helper()
	b, s, err := Build(dir)
	if err != nil {
		t.Fatal(err)
	}
	var v struct {
		Graph Catalog
		Extra []Edge
	}
	if err := json.Unmarshal(b, &v); err != nil {
		t.Fatal(err)
	}
	if v.Graph.Models == nil || v.Graph.Links == nil || v.Graph.Conditional == nil || v.Extra == nil {
		t.Fatal("MCP graph collections must be JSON arrays, even when empty")
	}
	return v.Graph, b, s
}

func TestEvidenceAndStableIdentity(t *testing.T) {
	dir := t.TempDir()
	src := `package sample
//line virtual.go:880
type Org struct {
 ID int ~gorm:"primaryKey"~
}
type Member struct {
 ID int ~gorm:"primaryKey"~
 OrgID int ~gorm:"column:org_ref"~
 Org *Org ~gorm:"foreignKey:OrgID"~
}
type Audit struct {
 ID int ~gorm:"primary_key"~
 MemberID int
 Hidden int ~gorm:"-"~
}
func init(){panic("never-run")}
`
	writeGo(t, dir, "model/domain.go", strings.ReplaceAll(src, "\n", "\r\n"))
	for _, name := range []string{"model/unit_test.go", "vendor/ignored.go", ".git/snapshot.go", "node_modules/ignored.go"} {
		writeGo(t, dir, name, "not Go")
	}
	g, b, s := mustBuild(t, dir)
	if st := g.Stats; st.Scanned != 1 || st.Entities != 3 || st.Declared != 1 || st.Inferred != 1 || st.Fields != 5 || len(st.SourceSHA256) != 64 {
		t.Fatal(st)
	}
	if links := g.Links; len(links) != 2 || links[0].Kind != "declared" || links[0].From.Column != "org_ref" ||
		links[0].To.Entity != "Org" || links[1].Kind != "inferred" || links[1].From.Entity != "Audit" || links[1].To.Entity != "Member" {
		t.Fatalf("wrong directed proof chain: %+v", links)
	}
	if bytes.Contains(s, []byte("never-run")) || bytes.Contains(s, []byte("Hidden")) || bytes.Contains(b, []byte("virtual.go")) {
		t.Fatal("unexpected evidence projection")
	}
	var rows [][3]any
	if err := json.Unmarshal(s, &rows); err != nil {
		t.Fatal(err)
	}
	want := []int{3, 4, 6, 7, 8, 9, 11, 12, 13}
	if len(rows) != len(want) {
		t.Fatal(rows)
	}
	lines := strings.Split(strings.ReplaceAll(src, "~", "`"), "\n")
	for i, n := range want {
		if rows[i] != [3]any{"model/domain.go", float64(n), lines[n-1]} {
			t.Fatalf("wrong physical source row %v", rows[i])
		}
	}
	_, b2, s2 := mustBuild(t, dir)
	if !bytes.Equal(b, b2) || !bytes.Equal(s, s2) {
		t.Fatal("nondeterministic snapshot")
	}
	writeGo(t, dir, "model/domain.go", strings.ReplaceAll(src, "\n", "\r\n")+"// unregistered change")
	_, b3, s3 := mustBuild(t, dir)
	if bytes.Equal(b, b3) || !bytes.Equal(s, s3) {
		t.Fatal("tree identity must cover non-projected source changes")
	}
}

func TestCompositeAndPackageAmbiguity(t *testing.T) {
	dir := t.TempDir()
	writeGo(t, dir, "billing/charges.go", `package billing
type Account struct {Region,Code string ~gorm:"primaryKey"~}
type Charge struct {
 ID int ~gorm:"primaryKey"~
 Zone,Buyer string
 Account *Account ~gorm:"foreignKey:Zone,Buyer;references:Region,Code"~
}`)
	writeGo(t, dir, "legacy/user.go", `package legacy
type Account struct {ID int64 ~xorm:"'account_key' pk"~}`)
	writeGo(t, dir, "unknown/a.go", `package unknown
type Attempt struct{ID int64 ~xorm:"pk"~;AccountID int64}`)
	g, _, _ := mustBuild(t, dir)
	if len(g.Links) != 1 || len(g.Links[0].And) != 1 {
		t.Fatal("ambiguous or partial proof", g.Links)
	}
	edge := g.Links[0]
	second := edge.And[0]
	if edge.To.Entity != "billing.Account" || edge.To.Field != "Region" || second.To.Field != "Code" || second.From.Field != "Buyer" || second.Evidence.Line != 6 || second.Kind != "declared" || second.Rule != edge.Rule {
		t.Fatalf("bad composite: %+v", edge)
	}
}

func TestRejectInvalidSnapshot(t *testing.T) {
	for _, src := range []string{
		"not Go",
		"package test\ntype NoORM struct{ID int}",
		`package test
type Ambiguous struct{ID int ~gorm:"primaryKey"~; Alias string ~gorm:"column:id"~}`,
		strings.Repeat(" ", maxFileBytes+1),
	} {
		dir := t.TempDir()
		writeGo(t, dir, "bad.go", src)
		if b, s, err := Build(dir); err == nil || b != nil || s != nil {
			t.Fatal("invalid input published")
		}
	}
}

func TestSourceMutationAndLinks(t *testing.T) {
	dir := t.TempDir()
	writeGo(t, dir, "t.go", `package test
type Entity struct{ID int ~gorm:"primaryKey"~}`)
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	g, manifest, err := index(root)
	if err != nil {
		t.Fatal(err)
	}
	writeGo(t, dir, "t.go", "package test")
	if _, err := collectSites(root, g, manifest); err == nil {
		t.Fatal("accepted evidence from a different snapshot")
	}
	outside := t.TempDir()
	writeGo(t, outside, "v.go", `package test
type External struct{ID int ~gorm:"primaryKey"~}`)
	if err := os.Symlink(filepath.Join(outside, "v.go"), filepath.Join(dir, "linked.go")); err != nil {
		if os.IsPermission(err) || strings.Contains(err.Error(), "privilege") {
			t.Log("host does not permit symlink creation")
			return
		}
		t.Fatal(err)
	}
	if _, _, err := Build(dir); err == nil || !strings.Contains(err.Error(), "linked Go source") {
		t.Fatal("linked data not rejected", err)
	}
}
