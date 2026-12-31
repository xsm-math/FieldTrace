-- Scope belongs to an opt-in runtime instance, never to an HTTP parameter.
CREATE TABLE IF NOT EXISTS ft37_control (
 scope text PRIMARY KEY, epoch text NOT NULL, force_model boolean NOT NULL,
 admission integer NOT NULL CHECK(admission in (1,2)), streak integer NOT NULL,
 refreshed timestamptz NOT NULL DEFAULT clock_timestamp(), warmup boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS ft37_votes (
 scope text REFERENCES ft37_control(scope) ON DELETE CASCADE,
 fingerprint text NOT NULL, source_task text NOT NULL REFERENCES ft_tasks,
 letter text NOT NULL, in_tokens integer NOT NULL, out_tokens integer NOT NULL,
 signature text NOT NULL, expires timestamptz NOT NULL,
 PRIMARY KEY(scope,fingerprint)
);
CREATE INDEX IF NOT EXISTS ft37_expiry ON ft37_votes(expires);
