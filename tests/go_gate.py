"""Check go test -json output from stdin or one JSONL file, without echoing raw logs."""
import argparse
import json
import sys


RUNTIME = "github.com/xsm-math/FieldTrace/runtime"

# A missing test also fails the gate. For example, a bad -run argument or a
# build constraint must not silently remove the DB and reconnection coverage.
REQUIRED = {
    "TestFenceAndAdmission",
    "TestPinSurvivesPublication",
    "TestMetricsSQL",
    "TestTransactionalRollbackAndRetryLimit",
    "TestLockWaitCannotExtendLease",
    "TestRestoredLabRows",
    "TestInjectionBoundary",
    "TestPublishDoesNotPinPool",
    "TestOutboxGenerationFencesLateConfirms",
    "TestConcurrentAdmissionSlots",
    "TestAdmissionMigration",
    "TestLiveStreamAndReconnect",
    "TestStreamCapacityAndRelease",
    "TestEventHistoryAndBoundedSnapshot",
}


def verify(lines):
    pending = set()
    passed = set()
    issues = []
    for n, line in enumerate(lines, 1):
        try:
            event = json.loads(line)
            action = event["Action"]
            package = event.get("Package") or event.get("ImportPath")
            test = event.get("Test", "")
            if not all(isinstance(v, str) for v in (action, package, test)):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            issues.append(("invalid record", n))
            continue
        key = (package, test)
        if action in {"start", "run"}:
            pending.add(key)
        elif action in {"fail", "skip", "build-fail"}:
            pending.discard(key)
            issues.append((action, package, test))
        elif action == "pass":
            if key not in pending:
                issues.append(("missing start", package, test))
            pending.discard(key)
            passed.add(key)

    for key in sorted(pending):
        issues.append(("incomplete", *key))
    for name in sorted(REQUIRED | {""}):
        if (RUNTIME, name) not in passed:
            issues.append(("required pass missing", RUNTIME, name))
    return {
        "passed": not issues,
        "packages": sum(not name for _, name in passed),
        "tests": sum(bool(name) and "/" not in name for _, name in passed),
        "subtests": sum("/" in name for _, name in passed),
        "issues": issues,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jsonl", nargs="?", type=argparse.FileType("rb"), default=sys.stdin.buffer)
    report = verify(parser.parse_args().jsonl)
    print(json.dumps(report, ensure_ascii=True))
    if not report["passed"]:
        raise SystemExit(1)
