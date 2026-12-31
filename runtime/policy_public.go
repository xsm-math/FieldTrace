//go:build !fieldtrace_lab

package main

import (
	"context"
	"net/http"
)

// An environment variable cannot add test routes to this binary.
const compiledForLab = false

func labEnabled() bool                                                         { return false }
func allowFault(f string) bool                                                 { return f == "" }
func (s *store) registerLab(mux *http.ServeMux)                                {}
func lateProbe(j *job) bool                                                    { return false }
func (s *store) latePaused(c context.Context, j *job) bool                     { return false }
func (s *store) recordRejectedSettle(c context.Context, j *job, r reply) error { return errStale }
