// FieldTrace serves read-only schema queries over JSON lines.
package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"sort"
	"strings"
	"time"
)

type Call struct{ Tool, Query, Entity, Target, Via string }
type Reply struct {
	Status       string
	Options      []string `json:",omitempty"`
	Fields       []*Field `json:",omitempty"`
	Path         []Edge   `json:",omitempty"`
	Alternatives [][]Edge `json:",omitempty"`
	Truncated    bool     `json:",omitempty"`
	Ambiguous    string   `json:",omitempty"`
}

func (c *Catalog) call(r Call) Reply {
	switch r.Tool {
	case "lookup":
		if r.Query == "" {
			return Reply{Status: "invalid"}
		}
	case "describe":
		if r.Entity == "" {
			return Reply{Status: "invalid"}
		}
	case "path":
		if r.Entity == "" || r.Target == "" {
			return Reply{Status: "invalid"}
		}
	default:
		return Reply{Status: "unsupported"}
	}
	args := []string{r.Entity}
	if r.Tool == "path" {
		args = append(args, r.Target, r.Via)
	}
	for i, name := range args {
		if name == "" {
			continue
		}
		matches := c.byName[name]
		if len(matches) == 0 {
			return Reply{Status: "missing"}
		}
		if len(matches) > 1 {
			out := Reply{Status: "clarify", Ambiguous: []string{"entity", "target", "via"}[i]}
			for _, m := range matches {
				out.Options = append(out.Options, m.Key)
			}
			sort.Strings(out.Options)
			return out
		}
		args[i] = matches[0].Key
	}
	if r.Tool == "path" {
		if args[0] == args[1] {
			return Reply{Status: "invalid"}
		}
		if args[2] != "" {
			return c.via(args[0], args[2], args[1])
		}
		return c.paths(args[0], args[1])
	}
	if r.Tool == "describe" {
		return Reply{Status: "ok", Fields: c.byName[args[0]][0].Fields}
	}
	var hits []*Field
	opts := map[string]bool{}
	for _, f := range c.fields[strings.ToLower(r.Query)] {
		if args[0] == "" || args[0] == f.Entity {
			hits = append(hits, f)
			opts[f.Entity] = true
		}
	}
	if len(hits) == 0 {
		return Reply{Status: "missing"}
	}
	out := Reply{Status: "ok", Fields: hits}
	if len(hits) > 1 {
		out.Status = "clarify"
		out.Ambiguous = "entity"
		if len(opts) == 1 {
			out.Ambiguous = "field"
			opts = map[string]bool{}
			for _, f := range hits {
				opts[f.Field] = true
			}
		}
		for name := range opts {
			out.Options = append(out.Options, name)
		}
		sort.Strings(out.Options)
	}
	return out
}
func main() {
	dump := flag.Bool("dump", false, "export catalog as JSON and exit")
	names := flag.Bool("names-only", false, "ablation: infer links only by <Type>ID")
	flag.Parse()
	if flag.NArg() != 1 {
		fmt.Fprintln(os.Stderr, "fieldtrace [-dump] [-names-only] <Go source directory>")
		os.Exit(2)
	}
	start := time.Now()
	c, err := index(flag.Arg(0), *names)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	c.Stats.BuildMS = float64(time.Since(start).Microseconds()) / 1000
	json.NewEncoder(os.Stderr).Encode(c.Stats)
	out := json.NewEncoder(os.Stdout)
	if *dump {
		if err := out.Encode(c); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	in := bufio.NewScanner(os.Stdin)
	for in.Scan() {
		var r Call
		if json.Unmarshal(in.Bytes(), &r) != nil {
			out.Encode(Reply{Status: "invalid"})
			continue
		}
		if err := out.Encode(c.call(r)); err != nil {
			break
		}
	}
	if err := in.Err(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
