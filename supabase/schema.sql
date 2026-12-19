-- MemoryMesh Cloud Sync Schema for Supabase Postgres
-- Run once in the Supabase SQL Editor.

create extension if not exists "pgcrypto";

-- 1. Personal Sync Tokens (hashed with SHA-256; raw mm_tok_... is shown only once on creation)
create table if not exists public.mm_tokens (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references auth.users(id) on delete cascade,
    label text not null default 'Laptop',
    token_prefix text not null,
    token_hash text not null unique,
    created_at timestamptz not null default now(),
    last_used_at timestamptz,
    revoked_at timestamptz
);

create index if not exists idx_mm_tokens_user on public.mm_tokens(user_id);
create index if not exists idx_mm_tokens_hash on public.mm_tokens(token_hash) where revoked_at is null;

-- 2. Append-Only Event Log per User (set-union convergence across laptops & agents)
create table if not exists public.mm_events (
    user_id uuid not null references auth.users(id) on delete cascade,
    event_id text not null,
    kind text not null,
    payload jsonb not null,
    agent_id text not null default 'unknown',
    recorded_at timestamptz not null,
    origin text not null default 'cloud',
    created_at timestamptz not null default now(),
    primary key (user_id, event_id)
);

create index if not exists idx_mm_events_user_recorded on public.mm_events(user_id, recorded_at desc);
CREATE INDEX IF NOT EXISTS idx_mm_events_user_rec_eid_asc ON mm_events (user_id, recorded_at ASC, event_id ASC);

-- 3. Row-Level Security (RLS) so each user can only access their own rows
alter table public.mm_tokens enable row level security;
alter table public.mm_events enable row level security;

drop policy if exists "Users manage own tokens" on public.mm_tokens;
create policy "Users manage own tokens"
    on public.mm_tokens
    for all
    using (auth.uid() = user_id)
    with check (auth.uid() = user_id);

drop policy if exists "Users access own events" on public.mm_events;
create policy "Users access own events"
    on public.mm_events
    for all
    using (auth.uid() = user_id)
    with check (auth.uid() = user_id);
