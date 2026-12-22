-- Apply once as migration owner after review. No production data or login credentials included.
-- Use a new, non-owner login. See threads-operations.md for provisioning.
begin;
create role wm_threads_runtime nologin noinherit nosuperuser nocreatedb nocreaterole noreplication nobypassrls;
create schema wm_threads;
revoke all on schema wm_threads from public, anon, authenticated, service_role;
grant usage on schema wm_threads to wm_threads_runtime;
set local search_path = wm_threads, pg_catalog;

create table accounts (
  id text primary key check (id ~ '^[0-9]{1,50}$'),
  runtime_role name unique not null default 'wm_threads_runtime',
  username text, connection_status text not null default 'disconnected',
  scopes text[] not null default '{}', expires_at timestamptz, verified_at timestamptz,
  last_error text, created_at timestamptz not null default now()
);
alter table accounts enable row level security;
create policy bound on accounts to wm_threads_runtime
 using (runtime_role = current_user) with check (runtime_role = current_user);
grant select,update(username,connection_status,scopes,expires_at,verified_at,last_error)
 on accounts to wm_threads_runtime;

create function bound_account() returns text language sql stable security invoker
 set search_path = '' as $$select id from wm_threads.accounts where runtime_role=current_user$$;
revoke all on function bound_account() from public;
grant execute on function bound_account() to wm_threads_runtime;

create table members (
  account_id text not null default bound_account() references accounts,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null check(role in ('owner','admin','reviewer','viewer')),
  primary key(account_id,user_id)
);
create table prompts (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), instructions text not null, tone text not null,
  created_by uuid not null, created_at timestamptz not null default now(),
  unique(account_id,id)
);
create table settings (
  account_id text primary key default bound_account() references accounts,
  mode text not null default 'semi_auto' check(mode in ('semi_auto','auto')),
  automation_enabled boolean not null default false,
  generation bigint not null default 0,
  search_interval_minutes int not null default 60 check(search_interval_minutes between 15 and 1440),
  search_limit int not null default 10 check(search_limit between 1 and 50),
  max_analyses_per_run int not null default 3 check(max_analyses_per_run between 1 and 20),
  daily_analysis_limit int not null default 30 check(daily_analysis_limit between 0 and 500),
  daily_publish_limit int not null default 3 check(daily_publish_limit between 0 and 100),
  active_prompt_id uuid, next_run_at timestamptz, paused_reason text,
  foreign key (account_id,active_prompt_id) references prompts(account_id,id)
);
create table keywords (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), keyword text not null check(length(keyword) between 1 and 80),
  enabled boolean not null default true, last_searched_at timestamptz,
  created_at timestamptz not null default now()
);
create unique index keyword_unique on keywords(account_id,lower(keyword));
create table posts (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), remote_id text not null,
  author text not null, body text not null, permalink text, posted_at timestamptz,
  keywords text[] not null default '{}', created_at timestamptz not null default now(),
  retention_until timestamptz not null default now()+interval '30 days',
  unique(account_id,remote_id), unique(account_id,id)
);
create table runs (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), keyword text not null, found int not null,
  inserted int not null, queued int not null, created_at timestamptz not null default now()
);
create table analyses (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), post_id uuid not null,
  decision text not null check(decision in ('candidate','review','skip')),
  summary text not null, facts text[] not null, missing_info text[] not null, reason text not null,
  model text not null, prompt_version text not null, input_tokens int, output_tokens int, elapsed_ms int,
  created_at timestamptz not null default now(), unique(account_id,id,post_id),
  foreign key(account_id,post_id) references posts(account_id,id)
);
create table drafts (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), post_id uuid not null, analysis_id uuid not null,
  revision int not null default 1, body text not null, status text not null default 'unreviewed'
    check(status in ('unreviewed','approved','rejected','superseded','queued','published','uncertain')),
  approved_by uuid, approved_at timestamptz, created_at timestamptz not null default now(),
  unique(account_id,post_id,revision), unique(account_id,id,post_id),
  foreign key(account_id,analysis_id,post_id) references analyses(account_id,id,post_id)
);
create unique index one_draft on drafts(account_id,post_id) where status <> 'superseded';
create table publications (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), post_id uuid not null, draft_id uuid not null,
  container_id text, reply_id text, permalink text,
  status text not null check(status in ('reserved','creating','publishing','published','uncertain','failed')),
  error_code text, created_at timestamptz not null default now(), published_at timestamptz,
  unique(account_id,reply_id),
  foreign key(account_id,draft_id,post_id) references drafts(account_id,id,post_id)
);
create unique index one_publication on publications(account_id,post_id) where status <> 'failed';
create table jobs (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), kind text not null check(kind in ('search','analyze','regenerate','publish')),
  post_id uuid, draft_id uuid, keyword text, actor uuid, generation bigint,
  status text not null default 'queued' check(status in ('queued','running','completed','failed','cancelled','uncertain')),
  attempts int not null default 0, error_code text, due_at timestamptz not null default now(),
  created_at timestamptz not null default now(), finished_at timestamptz,
  foreign key(account_id,post_id) references posts(account_id,id),
  foreign key(account_id,draft_id,post_id) references drafts(account_id,id,post_id)
);
create unique index one_pending_post on jobs(account_id,post_id)
  where status in ('queued','running') and kind in ('analyze','regenerate');
create unique index one_pending_publish on jobs(account_id,post_id)
  where status in ('queued','running','uncertain') and kind='publish';
create unique index one_pending_search on jobs(account_id,lower(keyword))
  where status in ('queued','running') and kind='search';
create index job_ready on jobs(account_id,due_at) where status='queued';
create index post_history on posts(account_id,created_at desc);
create index analysis_history on analyses(account_id,post_id,created_at desc);
create table audit_logs (
  account_id text not null default bound_account() references accounts,
  id uuid primary key default gen_random_uuid(), actor uuid, event text not null, target uuid, code text,
  created_at timestamptz not null default now()
);
create table usage (
  account_id text not null default bound_account() references accounts,
  day date not null, analyses int not null default 0, publications int not null default 0,
  primary key(account_id,day)
);
do $$
declare t text;
begin
  foreach t in array array['members','prompts','settings','keywords','posts','runs',
      'analyses','drafts','publications','jobs','audit_logs','usage'] loop
    execute format('alter table %I enable row level security',t);
    execute format('create policy own on %I to wm_threads_runtime
       using (account_id = (select wm_threads.bound_account()))
       with check (account_id = (select wm_threads.bound_account()))',t);
    execute format('grant select,insert on %I to wm_threads_runtime',t);
  end loop;
end $$;
-- Only the migration owner provisions or changes an owner, including through direct SQL.
create policy no_owner_insert on members as restrictive for insert to wm_threads_runtime
 with check (role <> 'owner');
create policy no_owner_update on members as restrictive for update to wm_threads_runtime
 using (role <> 'owner') with check (role <> 'owner');
create policy no_owner_delete on members as restrictive for delete to wm_threads_runtime
 using (role <> 'owner');
grant update on members,settings,keywords,posts,analyses,drafts,publications,jobs,usage to wm_threads_runtime;
grant delete on members,keywords to wm_threads_runtime;
revoke all on all tables in schema wm_threads from public,anon,authenticated,service_role;
revoke all on all functions in schema wm_threads from public,anon,authenticated,service_role;
commit;
