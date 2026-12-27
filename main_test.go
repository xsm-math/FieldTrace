package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func fixture(t *testing.T, files map[string]string) *Catalog {
	t.Helper()
	root := t.TempDir()
	for name, src := range files {
		p := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(p), 0755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte("package sample\n"+strings.ReplaceAll(src, "~", "`")), 0644); err != nil {
			t.Fatal(err)
		}
	}
	c, err := index(root, false)
	if err != nil {
		t.Fatal(err)
	}
	return c
}
func TestRecursive(t *testing.T) {
	src := `type Thing struct {
 Key string ~xorm:"'the_key' pk" json:"apiKey,omitempty"~
 Note string ~xorm:"varchar(20) DEFAULT 'hello'"~
 Ignore string ~xorm:"-"~
 A,B int
 private int
 }`
	c := fixture(t, map[string]string{"a/x.go": src, "b/y.go": src, "z_test.go": src, "bad.go": "@", "vendor/foo/a.go": src})
	if c.Stats.Entities != 2 || c.Stats.Fields != 8 || len(c.Stats.Errors) != 1 || c.Stats.Tests != 1 {
		t.Fatal(c.Stats)
	}
	if r := c.call(Call{Tool: "describe", Entity: "Thing"}); r.Status != "clarify" || strings.Join(r.Options, ",") != "a.Thing,b.Thing" {
		t.Fatal(r)
	}
	for _, q := range []string{"KEY", "the_key", "apiKey"} {
		r := c.call(Call{Tool: "lookup", Query: q, Entity: "a.Thing"})
		if r.Status != "ok" || r.Fields[0].Line != 3 || r.Fields[0].Primary != "tag" || r.Fields[0].File != "a/x.go" {
			t.Fatal(r)
		}
	}
	if c.fields["ignore"] != nil || c.fields["hello"] != nil {
		t.Fatal(c.fields)
	}
}
func TestExplicit(t *testing.T) {
	c := fixture(t, map[string]string{"m.go": `
 type Member struct {Tenant,Code string ~gorm:"primaryKey"~}
 type Invoice struct {
 ID int ~gorm:"primary_key"~
 Tenant string
 BuyerCode string ~gorm:"column:customer_code"~
 Buyer *Member ~gorm:"foreignKey:Tenant,BuyerCode;references:Tenant,Code"~
 }
 `})
	r := c.paths("Member", "Invoice")
	if len(r.Path) != 1 || len(r.Path[0].And) != 1 || r.Path[0].And[0].To.Column != "customer_code" || r.Path[0].Kind != "declared" || c.Stats.Fields != 5 {
		t.Fatal(c.Stats, r)
	}
}
func TestHasMany(t *testing.T) {
	c := fixture(t, map[string]string{"a.go": `
 type Team struct{ID int ~gorm:"primaryKey"~; Members []Person ~gorm:"foreignKey:Group"~}
 type Person struct{ID int ~gorm:"primaryKey"~; Group int}`})
	if len(c.Links) != 1 || c.Links[0].From.Field != "Group" || c.Stats.Declared != 1 {
		t.Fatal(c.Links)
	}
}
func TestComposite(t *testing.T) {
	c := fixture(t, map[string]string{"x.go": `
 type Customer struct {Owner,Name string ~xorm:"pk"~}
 type Token struct {Owner,Name string ~xorm:"pk"~;Login,Org string}
 type View struct {Owner,Name string ~xorm:"pk"~}
 func copy(c *Customer){ _=Token{Login:c.Name, Org:c.Owner}; _=View{Owner:c.Owner,Name:c.Name} }
 func incomplete(c *Customer){_=Token{Login:c.Name}}
 `})
	if c.Stats.Inferred != 1 || len(c.Links[0].And) != 1 || c.Links[0].From.Field != "Org" {
		t.Fatal(c.Links)
	}
}
func TestGetter(t *testing.T) {
	for _, pair := range []bool{false, true} {
		pred := "Name:name"
		if pair {
			pred += ",Owner:owner"
		}
		c := fixture(t, map[string]string{"d.go": `
 type Pay struct{ Owner,Name string ~xorm:"pk"~; Method string }
 type Method struct{ Owner,Name string ~xorm:"pk"~ }
 func handle(p Pay){getMethod(p.Owner,p.Method)}
 func getMethod(owner,name string){_=Method{` + pred + `}}
 `})
		if (len(c.Links) == 1) != pair {
			t.Fatal(c.Stats)
		}
		if pair && c.Links[0].Corroboration == nil {
			t.Fatal(c.Links)
		}
	}
}
func TestParallelAndVia(t *testing.T) {
	var s strings.Builder
	s.WriteString(`type User struct{ID int64 ~xorm:"pk"~}
 type Activity struct{ID int64 ~xorm:"pk"~;UserID int64}
 type Entry struct{ID int64 ~xorm:"pk"~; ActivityID int64;`)
	for i := 0; i < 7; i++ {
		fmt.Fprintf(&s, "Role%dID int64;Role%d *User ~xorm:\"-\"~;", i, i)
	}
	c := fixture(t, map[string]string{"m.go": s.String() + "}"})
	r := c.call(Call{Tool: "path", Entity: "Entry", Target: "User"})
	if !r.Truncated || len(r.Alternatives) != 4 || r.Path[0].From.Field != "Role0ID" {
		t.Fatal(r)
	}
	r = c.call(Call{Tool: "path", Entity: "Entry", Target: "User", Via: "Activity"})
	if len(r.Path) != 2 || r.Path[0].To.Entity != "Activity" {
		t.Fatal(r)
	}
}
func TestCollisionAndIncompatible(t *testing.T) {
	c := fixture(t, map[string]string{"z.go": `type A struct{ID int64 ~xorm:"pk"~; B, C int ~json:"alias"~; DeptID string}
 type Dept struct{ID int64 ~xorm:"pk"~}
 type External struct{ID int64; Other string}`})
	if c.Stats.Entities != 2 || c.Stats.Inferred != 0 {
		t.Fatal(c.Stats)
	}
	if r := c.call(Call{Tool: "lookup", Query: "alias", Entity: "A"}); r.Ambiguous != "field" || len(r.Options) != 2 {
		t.Fatal(r)
	}
	if r := c.call(Call{Tool: "path", Entity: "A", Target: "Dept"}); r.Status != "missing" {
		t.Fatal(r)
	}
}

func TestLocalReturn(t *testing.T) {
	c := fixture(t, map[string]string{"m.go": `
 type Product struct{Owner,Name string ~xorm:"pk"~}
 type Receipt struct{Owner,Name string ~xorm:"pk"~;ProductName string}
 func load()(*Product,error){return nil,nil}
 func buy(){p,err:=load();_=err;_=Receipt{Owner:p.Owner,ProductName:p.Name}}
 func shadow(){p,err:=load();_=err;p=nil;_=Receipt{Name:p.Name,ProductName:p.Owner}}
 `})
	if len(c.Links) != 1 || c.Links[0].And[0].From.Field != "ProductName" {
		t.Fatal(c.Links)
	}
}
