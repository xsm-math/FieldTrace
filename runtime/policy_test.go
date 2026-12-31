package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const prefix = `{"task_id":"t","repo":"night","question":"example"`

func TestInjectionBoundary(t *testing.T) {
	for _, v := range []string{"", "true", "0", "1"} {
		t.Run("flag_"+v, func(t *testing.T) {
			t.Setenv("FT_LAB", v)
			want := compiledForLab && v == "1"
			if labEnabled() != want {
				t.Fatal("wrong mode")
			}
			if !allowFault("") || allowFault("unknown") {
				t.Fatal("allowlist")
			}
			s := &store{}
			routes := s.routes()
			mux := http.NewServeMux()
			s.registerLab(mux)
			for _, path := range []string{"/tasks/t/duplicate", "/tasks/t/release"} {
				r := httptest.NewRequest("POST", path, nil)
				_, matched := mux.Handler(r)
				if (matched != "") != want {
					t.Fatal(path, " registration")
				}
				if !want {
					r.Host = "127.0.0.1:18538"
					r.Header.Set("Content-Type", "application/json")
					w := httptest.NewRecorder()
					routes.ServeHTTP(w, r)
					if w.Code != 404 {
						t.Fatalf("test route %s returned %d", path, w.Code)
					}
				}
			}
			for _, fault := range []string{"before", "uncertain", "committed", "late"} {
				if allowFault(fault) != want {
					t.Fatal("wrong fault policy", fault)
				}
				if !want {
					_, err := s.submit(context.Background(), input{Fault: fault})
					if !errors.Is(err, errDisabled) {
						t.Fatal("unexpected submit")
					}
					j := &job{input: input{Fault: fault}, Fence: 1}
					if lateProbe(j) {
						t.Fatal("unexpected lease abandonment")
					}
					buf := new(bytes.Buffer)
					g := &graph{in: noopCloser{buf}}
					results := make(chan reply, 1)
					g.invoke(j, results)
					if (<-results).Error != "injection_disabled" || buf.Len() != 0 {
						t.Fatal("unsafe graph dispatch")
					}
				}
			}
			if !want {
				for _, body := range []string{`,"fault":"before"}`, `,"fault":"late"}`, `,"FaUlT":"committed"}`, `,"fault":""}`, `,"fault":null}`, `,"fault":"uncertain","fault":""}`} {
					r := httptest.NewRequest("POST", "/tasks", strings.NewReader(prefix+body))
					r.Host = "localhost:18538"
					r.Header.Set("Content-Type", "application/json")
					w := httptest.NewRecorder()
					routes.ServeHTTP(w, r)
					if w.Code != 400 {
						t.Fatalf("fault admission returned %d", w.Code)
					}
				}
			}
			in := input{Mode: "mock", Timeout: 120000}
			d := json.NewDecoder(strings.NewReader(prefix + "}"))
			d.DisallowUnknownFields()
			if decodeInput(d, &in) != nil || !valid(in) {
				t.Fatal("ordinary task denied")
			}
			if want {
				d = json.NewDecoder(strings.NewReader(prefix + `,"fault":"late"}`))
				d.DisallowUnknownFields()
				if decodeInput(d, &in) != nil || in.Fault != "late" || !valid(in) {
					t.Fatal("lab unavailable")
				}
			}
		})
	}
}

type noopCloser struct{ io.Writer }

func (noopCloser) Close() error { return nil }

// Optional: this runs only against the isolated, opt-in PostgreSQL test schema.
func TestRestoredLabRows(t *testing.T) {
	s := isolated(t)
	t.Setenv("FT_LAB", "0")
	c := context.Background()
	for _, phase := range []string{"outbox", "delivery"} {
		if ok, e := s.submit(c, input{ID: phase, Timeout: 60000}); !ok || e != nil {
			t.Fatal(e)
		}
		if _, e := s.Exec(c, `UPDATE ft_tasks SET input=jsonb_set(input,'{fault}','"late"') WHERE task_id=$1`, phase); e != nil {
			t.Fatal(e)
		}
		if phase == "outbox" {
			if ok, e := s.next(c, func(context.Context, string) error { t.Fatal("published"); return nil }); !ok || e != nil {
				t.Fatal(e)
			}
		} else if j, e := s.claim(c, phase, "w1"); e != nil || j != nil {
			t.Fatal("claimed", e)
		}
		var failed bool
		if e := s.QueryRow(c, `SELECT status='failed' AND lease_until IS NULL FROM ft_tasks WHERE task_id=$1`, phase).Scan(&failed); e != nil || !failed {
			t.Fatal("missing rejection", e)
		}
	}
}
