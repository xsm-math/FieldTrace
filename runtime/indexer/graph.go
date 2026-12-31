package indexer

import "strings"

type Edge struct {
	From, To   *Field
	And        []Edge `json:",omitempty"`
	Kind, Rule string
	Evidence   Loc
}

func (c *Catalog) resolve(pkg, name string) *Model {
	key := pkg + "." + name
	if pkg == "." {
		key = "./" + name
	}
	if local := c.byName[key]; len(local) == 1 {
		return local[0]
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

func (c *Catalog) connect() {
	used := map[string]bool{}
	add := func(from, to []*Field, kind, rule string, at Loc) bool {
		if len(from) == 0 || len(from) != len(to) {
			return false
		}
		e := Edge{Kind: kind, Rule: rule, Evidence: at}
		var sig string
		for i, a := range from {
			b := to[i]
			if a == nil || b == nil || a.Entity == b.Entity || strings.TrimPrefix(a.Type, "*") != strings.TrimPrefix(b.Type, "*") {
				return false
			}
			sig += a.Entity + "." + a.Field + "=" + b.Entity + "." + b.Field + ";"
			p := Edge{From: a, To: b, Kind: kind, Rule: rule, Evidence: at}
			if i == 0 {
				e.From, e.To = a, b
			} else {
				e.And = append(e.And, p)
			}
		}
		if used[sig] {
			return true
		}
		used[sig] = true
		c.Links = append(c.Links, e)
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
	for _, m := range c.Models {
		for _, f := range m.Fields {
			if !blocked[f] && m.ORM == "gorm" {
				if target := c.alternateKey(m, f); target != nil {
					add([]*Field{f}, []*Field{target}, "inferred", "unique-key-name", f.Loc)
					continue
				}
			}
			if blocked[f] || len(f.Field) <= 2 || !(strings.HasSuffix(f.Field, "ID") || strings.HasSuffix(f.Field, "Id")) {
				continue
			}
			base := f.Field[:len(f.Field)-2]
			dst := c.resolve(m.Package, base)
			rule := "name-ID"
			at := f.Loc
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
			if dst == nil {
				continue
			}
			pk := dst.pk()
			if len(pk) == 1 && (pk[0].Field == "ID" || pk[0].Field == "Id") {
				add([]*Field{f}, pk, "inferred", rule, at)
			}
		}
	}
}

func astType(s string) bool { return s != "" && s[0] >= 'A' && s[0] <= 'Z' }
