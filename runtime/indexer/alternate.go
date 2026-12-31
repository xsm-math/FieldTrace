package indexer

import (
	"reflect"
	"strings"
)

// A bare unique flag is a single-column constraint. A named unique index
// may span multiple fields, so don't treat individual components as keys.
func uniqueField(m *Model, f *Field) bool {
	if f.Primary != "" && len(m.pk()) == 1 {
		return true
	}
	tag := reflect.StructTag(f.Tag).Get("gorm")
	for _, part := range strings.Split(tag, ";") {
		switch strings.ToLower(strings.TrimSpace(part)) {
		case "unique", "uniqueindex", "unique_index":
			return true
		}
	}
	return false
}

// Only consider an unambiguous target of the same type. Never use a single
// component of a compound primary key without an additional unique constraint.
func (c *Catalog) alternateKey(m *Model, f *Field) *Field {
	for _, suffix := range []string{"UUID", "UID", "Code", "Key", "Slug", "Name", "Id"} {
		base, ok := strings.CutSuffix(f.Field, suffix)
		if !ok || base == "" {
			continue
		}
		target := c.resolve(m.Package, base)
		if target == nil || target == m || target.ORM != "gorm" {
			continue
		}
		var candidate *Field
		for _, g := range target.Fields {
			if (g.Field == suffix || g.Field == f.Field) && uniqueField(target, g) &&
				strings.TrimPrefix(f.Type, "*") == strings.TrimPrefix(g.Type, "*") {
				if candidate != nil {
					return nil
				}
				candidate = g
			}
		}
		if candidate != nil {
			return candidate
		}
	}
	return nil
}
