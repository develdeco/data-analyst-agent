-- App state: threads, runs (the Review screen), feedback and eval candidates, reports.
CREATE TABLE IF NOT EXISTS threads (
    thread_id   text PRIMARY KEY,
    role        text NOT NULL,
    user_name   text NOT NULL,
    title       text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS runs (
    run_id        text PRIMARY KEY,
    thread_id     text NOT NULL REFERENCES threads,
    kind          text NOT NULL,
    role          text NOT NULL,
    question      text NOT NULL,
    status        text NOT NULL,
    cost_usd      double precision NOT NULL DEFAULT 0,
    latency_ms    double precision NOT NULL DEFAULT 0,
    sql_attempts  integer NOT NULL DEFAULT 0,
    trace_url     text,
    summary       jsonb NOT NULL,          -- full RunSummary
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS runs_thread_idx ON runs (thread_id, created_at);
CREATE INDEX IF NOT EXISTS runs_created_idx ON runs (created_at DESC);

CREATE TABLE IF NOT EXISTS feedback (
    feedback_id  bigserial PRIMARY KEY,
    run_id       text NOT NULL REFERENCES runs,
    verdict      text NOT NULL CHECK (verdict IN ('wrong', 'right')),
    note         text NOT NULL DEFAULT '',
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- "Mark as wrong" turns a run into a candidate eval case for later curation.
CREATE TABLE IF NOT EXISTS eval_candidates (
    candidate_id  bigserial PRIMARY KEY,
    run_id        text NOT NULL REFERENCES runs,
    role          text NOT NULL,
    turns         jsonb NOT NULL,          -- list of user messages in the thread up to this run
    agent_sql     text,
    note          text NOT NULL DEFAULT '',
    status        text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'accepted', 'rejected')),
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS reports (
    report_id   text PRIMARY KEY,
    run_id      text NOT NULL REFERENCES runs,
    title       text NOT NULL,
    markdown    text NOT NULL,
    html        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
