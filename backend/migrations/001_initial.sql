CREATE TABLE IF NOT EXISTS schema_migrations (version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS recruiters (
    id text PRIMARY KEY, google_sub text UNIQUE NOT NULL, email text NOT NULL, name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS auth_sessions (
    id text PRIMARY KEY, recruiter_id text NOT NULL REFERENCES recruiters(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS interviews (
    id text PRIMARY KEY, recruiter_id text NOT NULL REFERENCES recruiters(id), draft jsonb NOT NULL,
    share_token text UNIQUE, is_open boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS plan_versions (
    id text PRIMARY KEY, interview_id text NOT NULL REFERENCES interviews(id) ON DELETE CASCADE,
    number integer NOT NULL, plan jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(interview_id, number)
);
CREATE TABLE IF NOT EXISTS attempts (
    id text PRIMARY KEY, interview_id text NOT NULL REFERENCES interviews(id),
    plan_version_id text NOT NULL REFERENCES plan_versions(id), resume_hash text UNIQUE NOT NULL,
    ip_hash text NOT NULL, status text NOT NULL DEFAULT 'ready', consent jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), started_at timestamptz, deadline timestamptz,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '30 days', ended_at timestamptz,
    disconnected_at timestamptz, finish_reason text, revision integer NOT NULL DEFAULT 0,
    pending_turn_id text, response_state text NOT NULL DEFAULT 'idle',
    owner_id text, lease_until timestamptz, report jsonb, reviewer_decision jsonb,
    covered_questions jsonb NOT NULL DEFAULT '[]',
    current_objective text
);
CREATE TABLE IF NOT EXISTS turns (
    id text PRIMARY KEY, attempt_id text NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    sequence bigserial NOT NULL, request_id text NOT NULL, speaker text NOT NULL,
    text text NOT NULL DEFAULT '', heard_text text NOT NULL DEFAULT '',
    elapsed_ms integer NOT NULL DEFAULT 0, delivery text NOT NULL DEFAULT 'committed',
    generation integer, metadata jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(attempt_id, request_id)
);
CREATE TABLE IF NOT EXISTS evaluation_jobs (
    attempt_id text PRIMARY KEY REFERENCES attempts(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'pending', attempts integer NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(), lease_until timestamptz, error_code text
);
CREATE TABLE IF NOT EXISTS analysis_results (
    id text PRIMARY KEY, attempt_id text NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    source_turn_id text NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
    result jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS diagnostics (
    id bigserial PRIMARY KEY, attempt_id text NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    turn_id text, name text NOT NULL, value double precision NOT NULL,
    kind text NOT NULL DEFAULT 'server', created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS quota_reservations (
    id text PRIMARY KEY, pool text NOT NULL, tokens integer NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS quota_cooldowns (pool text PRIMARY KEY, until_at timestamptz NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_interview ON attempts(interview_id, created_at DESC);
CREATE INDEX IF NOT EXISTS attempts_expiry ON attempts(expires_at);
CREATE INDEX IF NOT EXISTS turns_attempt ON turns(attempt_id, sequence);
CREATE INDEX IF NOT EXISTS jobs_ready ON evaluation_jobs(status, available_at);
CREATE INDEX IF NOT EXISTS quota_pool_time ON quota_reservations(pool, created_at);
CREATE INDEX IF NOT EXISTS diagnostics_attempt ON diagnostics(attempt_id, id);
INSERT INTO schema_migrations(version) VALUES (1) ON CONFLICT DO NOTHING;
