package main

import (
	"go/ast"
	"go/token"
	"strings"
)

// Only retain small syntax facts. No package loading or user code execution.
type fact struct {
	Loc
	pkg, from, to, rule string
	pairs               map[string]string // target primary key -> referencing field
}

func ident(e ast.Expr) string {
	if x, ok := e.(*ast.Ident); ok {
		return x.Name
	}
	return ""
}
func local(e ast.Expr) string {
	if x, ok := e.(*ast.StarExpr); ok {
		return ident(x.X)
	}
	return ident(e)
}
func selector(e ast.Expr) (string, string) {
	if x, ok := e.(*ast.SelectorExpr); ok {
		return ident(x.X), x.Sel.Name
	}
	return "", ""
}
func (u unit) collect(fn *ast.FuncDecl, c *Catalog) {
	// A two-argument getter alone does not prove it filters on both keys.
	if name, ok := strings.CutPrefix(fn.Name.Name, "get"); ok && fn.Recv == nil && name != "" {
		ast.Inspect(fn.Body, func(n ast.Node) bool {
			x, ok := n.(*ast.CompositeLit)
			if !ok || ident(x.Type) != name {
				return true
			}
			keys := map[string]string{}
			for _, el := range x.Elts {
				if kv, ok := el.(*ast.KeyValueExpr); ok {
					keys[ident(kv.Key)] = ident(kv.Value)
				}
			}
			if keys["Owner"] == "owner" && keys["Name"] == "name" {
				c.getters[u.pkg+"."+name] = u.loc(x)
			}
			return false
		})
	}
	// Only use local function results when we can see the return type
	// in the same file and the binding is not reassigned or shadowed.
	bindings := map[string]string{}
	for _, list := range []*ast.FieldList{fn.Recv, fn.Type.Params} {
		if list == nil {
			continue
		}
		for _, p := range list.List {
			if t := local(p.Type); ast.IsExported(t) {
				for _, name := range p.Names {
					bindings[name.Name] = t
				}
			}
		}
	}
	starts := map[string]token.Pos{}
	for _, stmt := range fn.Body.List {
		a, ok := stmt.(*ast.AssignStmt)
		if !ok || a.Tok != token.DEFINE || len(a.Rhs) != 1 || len(a.Lhs) == 0 {
			continue
		}
		call, ok := a.Rhs[0].(*ast.CallExpr)
		if !ok {
			continue
		}
		name := ident(a.Lhs[0])
		if t := u.returns[ident(call.Fun)]; name != "" && name != "_" && t != "" && bindings[name] == "" {
			bindings[name] = t
			starts[name] = a.Pos()
		}
	}
	if len(bindings) == 0 {
		return
	}
	// Ignore a binding if shadowed anywhere in this function.
	ast.Inspect(fn.Body, func(n ast.Node) bool {
		switch x := n.(type) {
		case *ast.FuncLit:
			return false
		case *ast.AssignStmt:
			for _, e := range x.Lhs {
				if starts[ident(e)] != x.Pos() {
					delete(bindings, ident(e))
				}
			}
		case *ast.RangeStmt:
			delete(bindings, ident(x.Key))
			delete(bindings, ident(x.Value))
		case *ast.ValueSpec:
			for _, e := range x.Names {
				delete(bindings, e.Name)
			}
		}
		return true
	})
	if len(bindings) == 0 {
		return
	}
	ast.Inspect(fn.Body, func(n ast.Node) bool {
		switch x := n.(type) {
		case *ast.FuncLit:
			return false
		case *ast.CompositeLit:
			if ident(x.Type) == "" {
				return true
			}
			groups := map[string]map[string]string{}
			var order []string
			for _, elem := range x.Elts {
				kv, ok := elem.(*ast.KeyValueExpr)
				if !ok {
					continue
				}
				v, field := selector(kv.Value)
				if starts[v] >= x.Pos() || bindings[v] == "" || ident(kv.Key) == "" {
					continue
				}
				if groups[v] == nil {
					order = append(order, v)
					groups[v] = map[string]string{}
				}
				groups[v][field] = ident(kv.Key)
			}
			for _, v := range order {
				if len(groups[v]) >= 2 {
					c.facts = append(c.facts, fact{u.loc(x), u.pkg, ident(x.Type), bindings[v], "key-copy", groups[v]})
				}
			}
		case *ast.CallExpr:
			name := ident(x.Fun)
			if len(x.Args) != 2 || !strings.HasPrefix(name, "get") {
				return true
			}
			a, left := selector(x.Args[0])
			b, right := selector(x.Args[1])
			target := strings.TrimPrefix(name, "get")
			if starts[a] < x.Pos() && a == b && bindings[a] != "" && left == "Owner" && right == target {
				c.facts = append(c.facts, fact{u.loc(x), u.pkg, bindings[a], target, "getter-arguments", map[string]string{"Owner": left, "Name": right}})
			}
		}
		return true
	})
}
