-- Business state belongs to Go. Official LangGraph migrations own checkpoints*.
CREATE TABLE IF NOT EXISTS ft_tasks (
 task_id text PRIMARY KEY,
 thread_id text UNIQUE NOT NULL,
 input jsonb NOT NULL,
 status text NOT NULL CHECK (status IN ('queued','running','succeeded','failed','cancelled','timed_out')),
 worker_id text NOT NULL DEFAULT '',
 fence bigint NOT NULL DEFAULT 0 CHECK (fence >= 0),
 lease_until timestamptz,
 deadline timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 ended_at timestamptz,
 CHECK ((status='running')=(lease_until IS NOT NULL)),
 CHECK ((status IN ('queued','running'))=(ended_at IS NULL))
);
-- Additive migrations also cover databases created by the initial lab build.
ALTER TABLE ft_tasks ADD COLUMN IF NOT EXISTS retry_at timestamptz;
CREATE INDEX IF NOT EXISTS ft_pending ON ft_tasks(deadline,lease_until) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS ft_outbox (
 id bigserial PRIMARY KEY, task_id text NOT NULL REFERENCES ft_tasks, ready_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 published_at timestamptz
);
CREATE INDEX IF NOT EXISTS ft_unpublished ON ft_outbox(ready_at,id) WHERE published_at IS NULL;
CREATE TABLE IF NOT EXISTS ft_events (
 id bigserial PRIMARY KEY, task_id text NOT NULL REFERENCES ft_tasks, worker_id text NOT NULL DEFAULT '',
 fence bigint NOT NULL DEFAULT 0, kind text NOT NULL, detail jsonb NOT NULL DEFAULT '{}',
 at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS ft_trace ON ft_events(task_id,id);
CREATE TABLE IF NOT EXISTS ft_receipts (
 task_id text NOT NULL REFERENCES ft_tasks, call_id text NOT NULL,
 result jsonb NOT NULL, worker_id text NOT NULL, fence bigint NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(task_id,call_id)
);
-- The published query report is the sole business effect in this read-only application.
CREATE TABLE IF NOT EXISTS ft_effects (
 task_id text PRIMARY KEY REFERENCES ft_tasks, worker_id text NOT NULL, fence bigint NOT NULL,
 result jsonb NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS ft_workers (
 worker_id text PRIMARY KEY, pid int NOT NULL, seen_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
ALTER TABLE ft_workers ADD COLUMN IF NOT EXISTS subscribed boolean NOT NULL DEFAULT false;
ALTER TABLE ft_tasks ADD COLUMN IF NOT EXISTS traceparent text NOT NULL DEFAULT '';

