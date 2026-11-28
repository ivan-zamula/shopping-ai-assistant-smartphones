CREATE TABLE IF NOT EXISTS public.ssa_sessions (
    id uuid PRIMARY KEY,
    token_hash bytea NOT NULL UNIQUE,
    snapshot jsonb NOT NULL DEFAULT '{}',
    expires_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS public.ssa_jobs (
    id uuid PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES public.ssa_sessions(id) ON DELETE CASCADE,
    client_request_id uuid NOT NULL,
    payload jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    submitted_at timestamptz NOT NULL,
    deadline_at timestamptz NOT NULL,
    expires_at timestamptz,
    result jsonb,
    error jsonb,
    UNIQUE (session_id, client_request_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ssa_one_active_job
ON public.ssa_jobs (session_id) WHERE status IN ('queued', 'running');

CREATE INDEX IF NOT EXISTS ssa_queue_order
ON public.ssa_jobs (submitted_at, id) WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS public.ssa_events (
    job_id uuid NOT NULL REFERENCES public.ssa_jobs(id) ON DELETE CASCADE,
    seq integer NOT NULL CHECK (seq BETWEEN 1 AND 16),
    kind text NOT NULL CHECK (kind IN ('status', 'step')),
    data jsonb NOT NULL,
    PRIMARY KEY (job_id, seq)
);
