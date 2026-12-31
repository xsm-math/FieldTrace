package indexer

import (
	"crypto/sha256"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"go/types"
	"io/fs"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"unicode"
)

type Loc struct {
	File string
	Line int
}

type Field struct {
	Entity, Field, Column, JSON, Type string
	Loc
	Tag          string `json:",omitempty"`
	ColumnSource string
	Primary      string `json:",omitempty"`
}

type Model struct {
	Name, Key, Package, ORM string
	Loc
	Fields []*Field
	hints  []hint
}

type hint struct {
	Loc
	name, target, fk, refs string
	many                   bool
}

type Stats struct {
	GoFiles, Scanned, Tests, Structs  int
	Entities, Fields                  int
	ExplicitPK, ImplicitPK, Composite int
	Declared, Inferred                int
	ByRule                            map[string]int
	SourceSHA256                      string
}

type Catalog struct {
	Stats       Stats
	Models      []*Model
	Links       []Edge
	Conditional []Edge
	byName      map[string][]*Model
	facts       []fact
}

func snake(s string) string {
	var out []rune
	a := []rune(s)
	for i, r := range a {
		if i > 0 && unicode.IsUpper(r) && (unicode.IsLower(a[i-1]) || unicode.IsDigit(a[i-1]) || (i+1 < len(a) && unicode.IsLower(a[i+1]) && unicode.IsUpper(a[i-1]))) {
			out = append(out, '_')
		}
		out = append(out, unicode.ToLower(r))
	}
	return string(out)
}

var xparts = regexp.MustCompile(`'[^']*'|[^\s(]+\([^)]*\)|\S+`)
var keywords = regexp.MustCompile(`^(?:pk|autoincr|not|null|notnull|unique|index|created|updated|deleted|version|utc|local|cascade|json|jsonb|extends|unsigned|bool|boolean|bit|tinyint|smallint|mediumint|int|integer|bigint|serial|bigserial|float|double|real|decimal|numeric|money|binary|varbinary|char|varchar|nvarchar|nchar|text|longtext|mediumtext|tinytext|blob|longblob|mediumblob|tinyblob|bytea|datetime|date|time|timestamp|timestampz|year|enum|set|clob|uuid|->|<-|[0-9]+)$`)

type options struct {
	pk, skip         bool
	column, fk, refs string
}

func tags(g, x string) options {
	var o options
	for _, p := range strings.Split(g, ";") {
		k, v, _ := strings.Cut(strings.TrimSpace(p), ":")
		v = strings.TrimSpace(v)
		switch strings.ToLower(k) {
		case "-":
			o.skip = v == "" || v == "all"
		case "primarykey", "primary_key":
			o.pk = !strings.EqualFold(v, "false")
		case "column":
			o.column = v
		case "foreignkey", "foreign_key":
			o.fk = v
		case "references", "association_foreignkey", "associationforeignkey":
			o.refs = v
		}
	}
	parts := xparts.FindAllString(x, -1)
	for i := 0; i < len(parts); i++ {
		word := parts[i]
		k := strings.ToLower(word)
		switch k {
		case "-":
			o.skip = true
		case "pk":
			o.pk = true
		case "default", "comment":
			i++
		default:
			if !strings.Contains(k, "(") && !keywords.MatchString(k) {
				o.column = strings.Trim(word, "'")
			}
		}
	}
	return o
}

func (m *Model) field(name string) *Field {
	for _, f := range m.Fields {
		if f.Field == name {
			return f
		}
	}
	return nil
}

func (m *Model) pk() []*Field {
	var out []*Field
	for _, f := range m.Fields {
		if f.Primary != "" {
			out = append(out, f)
		}
	}
	return out
}

func typeName(e ast.Expr) string {
	switch x := e.(type) {
	case *ast.StarExpr:
		return typeName(x.X)
	case *ast.ArrayType:
		return typeName(x.Elt)
	case *ast.Ident:
		return x.Name
	case *ast.SelectorExpr:
		return x.Sel.Name
	}
	return ""
}

type unit struct {
	returns   map[string]string
	file, pkg string
	set       *token.FileSet
}

func (u unit) loc(n ast.Node) Loc { return Loc{u.file, u.set.PositionFor(n.Pos(), false).Line} }

func (u unit) model(t *ast.TypeSpec, s *ast.StructType) *Model {
	m := &Model{Name: t.Name.Name, Package: u.pkg, Loc: u.loc(t)}
	for _, a := range s.Fields.List {
		var tag reflect.StructTag
		if a.Tag != nil {
			v, _ := strconv.Unquote(a.Tag.Value)
			tag = reflect.StructTag(v)
		}
		g, x := tag.Get("gorm"), tag.Get("xorm")
		if x != "" {
			m.ORM = "xorm"
		} else if g != "" {
			m.ORM = "gorm"
		}
		o := tags(g, x)
		j, _, _ := strings.Cut(tag.Get("json"), ",")
		if j == "-" {
			j = ""
		}
		for _, id := range a.Names {
			if !id.IsExported() {
				continue
			}
			if o.skip || o.fk != "" {
				_, many := a.Type.(*ast.ArrayType)
				m.hints = append(m.hints, hint{u.loc(id), id.Name, typeName(a.Type), o.fk, o.refs, many})
				continue
			}
			f := &Field{Field: id.Name, Column: snake(id.Name), ColumnSource: "convention", JSON: j, Tag: string(tag), Type: types.ExprString(a.Type), Loc: u.loc(id)}
			if o.column != "" {
				f.Column = o.column
				f.ColumnSource = "tag"
			}
			if o.pk {
				f.Primary = "tag"
			}
			m.Fields = append(m.Fields, f)
		}
	}
	return m
}

// index uses directory-relative package identities, so colliding type names
// in different packages do not become interchangeable join targets.
func index(root *os.Root) (*Catalog, map[string][32]byte, error) {
	c := &Catalog{byName: map[string][]*Model{}, Links: []Edge{}, Conditional: []Edge{}}
	c.Stats.ByRule = map[string]int{}
	manifest := map[string][32]byte{}
	tree := sha256.New()
	total := 0
	var models []*Model
	registered := map[string]bool{}
	err := fs.WalkDir(root.FS(), ".", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		name := d.Name()
		if d.IsDir() && path != "." && (name == "vendor" || name == "node_modules" || strings.HasPrefix(name, ".")) {
			return filepath.SkipDir
		}
		if d.Type()&fs.ModeSymlink != 0 && strings.HasSuffix(name, ".go") {
			return fmt.Errorf("linked Go source rejected")
		}
		if !d.Type().IsRegular() || !strings.HasSuffix(name, ".go") || strings.HasPrefix(name, ".") {
			return nil
		}
		c.Stats.GoFiles++
		if strings.HasSuffix(name, "_test.go") {
			c.Stats.Tests++
			return nil
		}
		if len(path) > 512 || !safePath(path) || c.Stats.Scanned >= maxFiles {
			return fmt.Errorf("Go file count or path limit exceeded")
		}
		src, err := readSource(root, path)
		if err != nil {
			return err
		}
		total += len(src)
		if total > maxBytes {
			return fmt.Errorf("Go source size limit exceeded")
		}
		sum := sha256.Sum256(src)
		manifest[path] = sum
		fmt.Fprintf(tree, "%s%c%x\n", path, 0, sum)
		u := unit{map[string]string{}, path, filepath.ToSlash(filepath.Dir(path)), token.NewFileSet()}
		f, err := parser.ParseFile(u.set, path, src, parser.SkipObjectResolution)
		if err != nil {
			return fmt.Errorf("Go parse failed in %s", path)
		}
		c.Stats.Scanned++
		for _, decl := range f.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Recv != nil || fn.Type.Results == nil || len(fn.Type.Results.List) == 0 {
				continue
			}
			result := local(fn.Type.Results.List[0].Type)
			if ast.IsExported(result) {
				u.returns[fn.Name.Name] = result
			}
		}
		for _, decl := range f.Decls {
			switch v := decl.(type) {
			case *ast.GenDecl:
				for _, sp := range v.Specs {
					t, ok := sp.(*ast.TypeSpec)
					if !ok || t.Assign.IsValid() {
						continue
					}
					if s, ok := t.Type.(*ast.StructType); ok {
						c.Stats.Structs++
						models = append(models, u.model(t, s))
					}
				}
			case *ast.FuncDecl:
				if v.Body == nil {
					continue
				}
				if v.Name.Name == "init" {
					ast.Inspect(v.Body, func(n ast.Node) bool {
						if a, ok := n.(*ast.CallExpr); ok && typeName(a.Fun) == "RegisterModel" && len(a.Args) > 0 {
							if b, ok := a.Args[0].(*ast.CallExpr); ok && typeName(b.Fun) == "new" && len(b.Args) == 1 {
								registered[u.pkg+"."+typeName(b.Args[0])] = true
							}
						}
						return true
					})
				}
				u.collect(v, c)
			}
		}
		return nil
	})
	if err != nil {
		return nil, nil, err
	}
	c.Stats.SourceSHA256 = fmt.Sprintf("%x", tree.Sum(nil))
	for _, m := range models {
		if len(m.pk()) == 0 {
			id := m.field("ID")
			if id == nil {
				id = m.field("Id")
			}
			if id == nil {
				continue
			}
			if m.ORM == "" && registered[m.Package+"."+m.Name] {
				m.ORM = "xorm"
			}
			if m.ORM == "" || m.ORM == "xorm" && id.Type != "int64" {
				continue
			}
			id.Primary = "convention"
			c.Stats.ImplicitPK++
		} else {
			c.Stats.ExplicitPK++
		}
		if len(m.pk()) > 1 {
			c.Stats.Composite++
		}
		c.Models = append(c.Models, m)
		c.byName[m.Name] = append(c.byName[m.Name], m)
	}
	c.Stats.Entities = len(c.Models)
	for _, m := range c.Models {
		k := m.Package + "." + m.Name
		if m.Package == "." {
			k = "./" + m.Name
		}
		c.byName[k] = append(c.byName[k], m)
	}
	keys := map[string]bool{}
	for _, m := range c.Models {
		m.Key = m.Name
		if len(c.byName[m.Name]) > 1 {
			m.Key = m.Package + "." + m.Name
			if m.Package == "." {
				m.Key = "./" + m.Name
			}
			if len(c.byName[m.Key]) > 1 {
				m.Key = fmt.Sprintf("%s:%d.%s", m.File, m.Line, m.Name)
				c.byName[m.Key] = []*Model{m}
			}
		}
		if keys[m.Key] || len(m.Key) > 512 {
			return nil, nil, fmt.Errorf("duplicate or oversized model key")
		}
		keys[m.Key] = true
		columns := map[string]bool{}
		for _, f := range m.Fields {
			f.Entity = m.Key
			c.Stats.Fields++
			if len(f.Column) > 512 || len(f.Field) > 512 || len(f.Tag) > maxSiteBytes || len(f.Type) > maxSiteBytes {
				return nil, nil, fmt.Errorf("oversized column metadata")
			}
			if columns[f.Column] {
				return nil, nil, fmt.Errorf("ambiguous physical column in %s", m.Key)
			}
			columns[f.Column] = true
		}
	}
	if len(c.Models) == 0 {
		return nil, nil, fmt.Errorf("no eligible ORM models")
	}
	if len(c.Models) > maxEntities || c.Stats.Fields > maxFields {
		return nil, nil, fmt.Errorf("schema size limit exceeded")
	}
	sort.Slice(c.Models, func(i, j int) bool { return c.Models[i].Key < c.Models[j].Key })
	c.connect()
	return c, manifest, nil
}
