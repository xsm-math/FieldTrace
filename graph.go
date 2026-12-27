package main

import (
	"sort"
	"strings"
)

type Pair struct{ From, To *Field }
type Edge struct {
	Pair
	And           []Pair `json:",omitempty"`
	Kind, Rule    string
	Evidence      Loc
	Corroboration *Loc `json:",omitempty"`
}

func (e Edge) reverse() Edge {
	out := Edge{Pair: Pair{e.To, e.From}, Kind: e.Kind, Rule: e.Rule, Evidence: e.Evidence, Corroboration: e.Corroboration}
	for _, p := range e.And {
		out.And = append(out.And, Pair{p.To, p.From})
	}
	return out
}
func (c *Catalog) resolve(pkg, name string) *Model {
	if pkg != "." {
		if local := c.byName[pkg+"."+name]; len(local) == 1 {
			return local[0]
		}
	}
	if all := c.byName[name]; len(all) == 1 {
		return all[0]
	}
	return nil
}
func fields(m *Model, names string) []*Field {
	if names == "" {
		return m.pk()
	}
	var out []*Field
	for _, name := range strings.Split(names, ",") {
		out = append(out, m.field(strings.TrimSpace(name)))
	}
	return out
}
func (c *Catalog) connect(namesOnly bool) {
	used := map[string]bool{}
	add := func(from, to []*Field, kind, rule string, at Loc) bool {
		if len(from) == 0 || len(from) != len(to) {
			return false
		}
		e := Edge{Kind: kind, Rule: rule, Evidence: at}
		if rule == "getter-arguments" {
			if to[0] == nil {
				return false
			}
			target := c.byName[to[0].Entity][0]
			loc, ok := c.getters[target.Package+"."+target.Name]
			if !ok {
				return false
			}
			e.Corroboration = &loc
		}
		var sig string
		for i, a := range from {
			b := to[i]
			if a == nil || b == nil || a.Entity == b.Entity || strings.TrimPrefix(a.Type, "*") != strings.TrimPrefix(b.Type, "*") {
				return false
			}
			sig += a.Entity + "." + a.Field + "=" + b.Entity + "." + b.Field + ";"
			p := Pair{a, b}
			if i == 0 {
				e.Pair = p
			} else {
				e.And = append(e.And, p)
			}
		}
		if used[sig] {
			return true
		}
		used[sig] = true
		c.Links = append(c.Links, e)
		c.graph[e.From.Entity] = append(c.graph[e.From.Entity], e)
		c.graph[e.To.Entity] = append(c.graph[e.To.Entity], e.reverse())
		if kind == "declared" {
			c.Stats.Declared++
		} else {
			c.Stats.Inferred++
		}
		c.Stats.ByRule[rule]++
		return true
	}
	// Resolve declarations before allowing weaker naming heuristics.
	blocked := map[*Field]bool{}
	if !namesOnly {
		for _, m := range c.Models {
			for _, h := range m.hints {
				if h.fk == "" {
					continue
				}
				dst := c.resolve(m.Package, h.target)
				if dst == nil {
					continue
				}
				src := m
				if h.many || m.field(strings.TrimSpace(strings.Split(h.fk, ",")[0])) == nil {
					src, dst = dst, src
				}
				fk := fields(src, h.fk)
				for _, f := range fk {
					blocked[f] = true
				}
				add(fk, fields(dst, h.refs), "declared", "gorm-foreignKey", h.Loc)
			}
		}
		for _, x := range c.facts {
			a, b := c.resolve(x.pkg, x.from), c.resolve(x.pkg, x.to)
			if a == nil || b == nil || a.Package != x.pkg || b.Package != x.pkg || len(b.pk()) < 2 {
				continue
			}
			var fk []*Field
			for _, pk := range b.pk() {
				fk = append(fk, a.field(x.pairs[pk.Field]))
			}
			// Copying an entire primary key to another PK often creates a view/DTO.
			nonKey := false
			for _, f := range fk {
				if f != nil && f.Primary == "" {
					nonKey = true
				}
			}
			if nonKey {
				add(fk, b.pk(), "inferred", x.rule, x.Loc)
			}
		}
	}
	for _, m := range c.Models {
		for _, f := range m.Fields {
			if !namesOnly && !blocked[f] && m.ORM == "gorm" {
				if target := c.alternateKey(m, f); target != nil {
					add([]*Field{f}, []*Field{target}, "inferred", "unique-key-name", f.Loc)
					continue
				}
			}
			if blocked[f] || len(f.Field) <= 2 || !strings.HasSuffix(f.Field, "ID") {
				continue
			}
			base := strings.TrimSuffix(f.Field, "ID")
			dst := c.resolve(m.Package, base)
			rule := "name-ID"
			at := f.Loc
			if !namesOnly {
				// Prefer a package-local type sharing the source prefix over
				// an unrelated global type (e.g. ActionRunJob.TaskID).
				if dst == nil || dst.Package != m.Package {
					for i := len(m.Name) - 1; i > 0; i-- {
						if m.Name[i] < 'A' || m.Name[i] > 'Z' {
							continue
						}
						if local := c.resolve(m.Package, m.Name[:i]+base); local != nil && local.Package == m.Package && local != m {
							// A local join type such as IssueUser can also
							// concatenate two complete entity names.
							if dst != nil && len(c.byName[m.Package+"."+m.Name[:i]]) != 0 {
								continue
							}
							dst = local
							rule = "local-prefix-ID"
							break
						}
					}
				}
				for _, h := range m.hints {
					if h.name == base && !h.many && h.fk == "" && astType(h.target) {
						dst = c.resolve(m.Package, h.target)
						rule = "typed-companion"
						at = h.Loc
						break
					}
				}
			}
			if dst != nil && len(dst.pk()) == 1 && dst.pk()[0].Field == "ID" {
				add([]*Field{f}, dst.pk(), "inferred", rule, at)
			}
		}
	}
	for _, edges := range c.graph {
		sort.SliceStable(edges, func(i, j int) bool {
			a, b := edges[i], edges[j]
			if a.Kind != b.Kind {
				return a.Kind < b.Kind
			}
			if a.To.Entity != b.To.Entity {
				return a.To.Entity < b.To.Entity
			}
			// Prefer forward links, then an exact role match.
			if (a.From.Primary == "") != (b.From.Primary == "") {
				return a.From.Primary == ""
			}
			left := a.From.Field == a.To.Entity+"ID"
			right := b.From.Field == b.To.Entity+"ID"
			if left != right {
				return left
			}
			return a.From.Column < b.From.Column
		})
	}
}
func astType(s string) bool { return s != "" && s[0] >= 'A' && s[0] <= 'Z' }

// BFS stores all shortest predecessors, including parallel edges. Only materialize
// the first five paths, so a dense graph cannot cause unbounded path expansion.
func (c *Catalog) paths(a, b string) Reply {
	dist := map[string]int{a: 0}
	pred := map[string][]Edge{}
	q := []string{a}
	for len(q) > 0 {
		u := q[0]
		q = q[1:]
		if u == b {
			break
		}
		for _, e := range c.graph[u] {
			v := e.To.Entity
			if _, ok := dist[v]; !ok {
				dist[v] = dist[u] + 1
				q = append(q, v)
			}
			if dist[v] == dist[u]+1 {
				pred[v] = append(pred[v], e)
			}
		}
	}
	if len(pred[b]) == 0 {
		return Reply{Status: "missing"}
	}
	r := Reply{Status: "candidate"}
	buf := make([]Edge, dist[b])
	var visit func(string)
	visit = func(v string) {
		if len(r.Alternatives) >= 4 {
			r.Truncated = true
			return
		}
		if v == a {
			p := append([]Edge(nil), buf...)
			if r.Path == nil {
				r.Path = p
			} else {
				r.Alternatives = append(r.Alternatives, p)
			}
			return
		}
		for _, e := range pred[v] {
			buf[dist[v]-1] = e
			visit(e.From.Entity)
			if r.Truncated {
				return
			}
		}
	}
	visit(b)
	return r
}

// Join two bounded sets of shortest paths and reject repeated entities.
func (c *Catalog) via(a, mid, b string) Reply {
	if mid == a || mid == b {
		return Reply{Status: "invalid"}
	}
	l, r := c.paths(a, mid), c.paths(mid, b)
	if l.Path == nil || r.Path == nil {
		return Reply{Status: "missing"}
	}
	out := Reply{Status: "missing", Truncated: l.Truncated || r.Truncated}
	for _, left := range append([][]Edge{l.Path}, l.Alternatives...) {
		for _, right := range append([][]Edge{r.Path}, r.Alternatives...) {
			p := append(append([]Edge{}, left...), right...)
			seen := map[string]bool{a: true}
			for _, e := range p {
				seen[e.To.Entity] = true
			}
			if len(seen) != len(p)+1 {
				continue
			}
			if out.Path == nil {
				out.Status = "candidate"
				out.Path = p
			} else if len(out.Alternatives) < 4 {
				out.Alternatives = append(out.Alternatives, p)
			} else {
				out.Truncated = true
				return out
			}
		}
	}
	return out
}
