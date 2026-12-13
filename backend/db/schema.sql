-- Idempotent. Applied by scripts/ingest.py, or paste into Supabase SQL editor.
create extension if not exists vector;

create table if not exists chunks (
    chunk_id  text primary key,
    doc       text not null,
    heading   text not null,
    text      text not null,
    tiers     text[] not null,
    embedding vector(768) not null
);

create index if not exists chunks_embedding_hnsw
    on chunks using hnsw (embedding vector_cosine_ops);

-- Block Supabase's public REST API from reading this table. The backend connects
-- as the postgres role, which bypasses RLS.
alter table chunks enable row level security;

-- One row per AI turn, for monitoring (log D62). No message text: timings, models, checks and cost only.
create table if not exists turn_metrics (
    id                bigint generated always as identity primary key,
    at                timestamptz not null,
    workspace_id      text not null,
    session_id        text not null,
    latency_ms        real not null,
    models            text[] not null,
    used_fallback     boolean not null,
    redrafts          smallint not null,
    escalation_reason text,
    error_code        text,
    cost_usd          double precision not null
);

create index if not exists turn_metrics_at on turn_metrics (at);

-- Which answer checks sent a draft back on this turn, one reason per draft (log D90). Reasons only, no text.
alter table turn_metrics add column if not exists gate_blocks text[] not null default '{}';

alter table turn_metrics enable row level security;

-- The last 24 hours in one row; scripts/check_metrics.py judges it nightly. security_invoker keeps the
-- table's RLS in force, so Supabase's public REST API cannot read it through the view.
create or replace view turn_metrics_24h with (security_invoker = true) as
select
    count(*)::int                                                        as turns,
    percentile_cont(0.95) within group (order by latency_ms)             as p95_latency_ms,
    avg(used_fallback::int)::float                                       as fallback_rate,
    avg((redrafts > 0)::int)::float                                      as redraft_rate,
    avg((escalation_reason is not null)::int)::float                     as escalation_rate,
    avg((error_code is not null)::int)::float                            as error_rate,
    (sum(cost_usd) / nullif(count(distinct session_id), 0))::float      as cost_per_conversation_usd
from turn_metrics
where at > now() - interval '24 hours';

-- One row per nightly live sweep, after its single rerun of failed scenarios (log D63). Shown on /status.
create table if not exists eval_runs (
    id               bigint generated always as identity primary key,
    at               timestamptz not null,
    passed           int not null,
    total            int not null,
    failed           text[] not null,
    reruns           int not null,
    median_answer_ms real,
    cost_usd         double precision not null
);

alter table eval_runs enable row level security;

-- The customer's answer to "Did this solve it?", one row per conversation; a new answer replaces the old (log D68).
-- Yes or no only, nothing typed. Shown on /status next to the share of conversations that needed a person.
create table if not exists conversation_feedback (
    session_id   text primary key,
    workspace_id text not null,
    at           timestamptz not null,
    resolved     boolean not null
);

create index if not exists conversation_feedback_at on conversation_feedback (at);

alter table conversation_feedback enable row level security;
