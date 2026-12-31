-- Business state belongs to Go. Official LangGraph migrations own checkpoints*.
-- Operator-published immutable snapshots; only the current pointer changes.
CREATE TABLE IF NOT EXISTS ft_snapshots(
 repo text NOT NULL CHECK(repo NOT IN ('night','lake','coze')),
 version text NOT NULL CHECK(version ~ '^[0-9a-f]{64}$'),
 payload bytea NOT NULL CHECK(octet_length(payload)<=12582912),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(repo,version)
);
CREATE TABLE IF NOT EXISTS ft_repositories(
 repo text PRIMARY KEY, display_name text NOT NULL, version text NOT NULL,
 activated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK ((repo IN ('night','lake','coze'))=(version='builtin-v1'))
);
INSERT INTO ft_repositories(repo,display_name,version)
 VALUES ('night','Nightingale','builtin-v1'), ('lake','Apache DevLake','builtin-v1'),
 ('coze','Coze Studio','builtin-v1') ON CONFLICT DO NOTHING;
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
CREATE INDEX IF NOT EXISTS ft_completed_at ON ft_tasks(ended_at DESC) WHERE ended_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS ft_pending ON ft_tasks(deadline,lease_until) WHERE status IN ('queued','running');
ALTER TABLE ft_tasks ADD COLUMN IF NOT EXISTS index_version text NOT NULL DEFAULT 'builtin-v1';
-- Each active task owns one slot. Past tasks keep their number for diagnostics,
-- but the partial index frees it in the same transaction as the terminal state.
-- Run migrate with old writers stopped. Number legacy active rows deterministically.
ALTER TABLE ft_tasks ADD COLUMN IF NOT EXISTS admission_slot integer;
WITH missing AS (
 SELECT task_id, row_number() OVER (ORDER BY created_at,task_id)
      + (SELECT coalesce(max(admission_slot),0) FROM ft_tasks WHERE status IN ('queued','running')) AS slot
 FROM ft_tasks WHERE status IN ('queued','running') AND admission_slot IS NULL
)
UPDATE ft_tasks t SET admission_slot=m.slot FROM missing m WHERE t.task_id=m.task_id;
CREATE UNIQUE INDEX IF NOT EXISTS ft_active_slot ON ft_tasks(admission_slot) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS ft_outbox (
 id bigserial PRIMARY KEY, task_id text NOT NULL REFERENCES ft_tasks, ready_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 published_at timestamptz
);
-- Outbox publish leases are distinct from the task execution fence.
ALTER TABLE ft_outbox ADD COLUMN IF NOT EXISTS claim_generation bigint NOT NULL DEFAULT 0;
ALTER TABLE ft_outbox ADD COLUMN IF NOT EXISTS claim_until timestamptz;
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

