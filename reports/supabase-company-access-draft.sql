-- 검토용 SQL 초안. 운영 DB에 적용한 이력은 없습니다.
-- 마켓 profiles.role, 가게 승인, store_staff_members와 별도로 사내 권한을 관리합니다.
-- 대상 프로젝트, 역할 생성 권한, 함수 소유권과 승인 절차를 실제 적용 전에 검토합니다.

begin;

create schema wm_ai_private;
revoke all on schema wm_ai_private from public, anon, authenticated;

create table wm_ai_private.company_memberships (
    user_id uuid primary key references auth.users(id) on delete cascade,
    company_role text not null check (company_role in ('staff', 'admin')),
    active boolean not null default false,
    approved_by uuid references auth.users(id) on delete set null,
    approved_at timestamptz,
    check (not active or approved_at is not null)
);

alter table wm_ai_private.company_memberships enable row level security;
revoke all on wm_ai_private.company_memberships from public, anon, authenticated;

-- 아래 읽기 역할은 사내 데이터 자체에 접근할 권한을 받지 않습니다.
create role wm_ai_company_role_reader nologin noinherit nobypassrls;
grant usage on schema wm_ai_private, auth, public to wm_ai_company_role_reader;
grant select (user_id, company_role, active) on wm_ai_private.company_memberships to wm_ai_company_role_reader;

create policy wm_ai_company_role_reader_own_active
on wm_ai_private.company_memberships for select to wm_ai_company_role_reader
using (user_id = (select auth.uid()) and active);

create function public.wm_ai_my_company_role()
returns text
language sql
stable
security definer
set search_path = ''
as $$
    select membership.company_role
    from wm_ai_private.company_memberships as membership
    where membership.user_id = (select auth.uid()) and membership.active;
$$;

revoke all on function public.wm_ai_my_company_role() from public, anon, authenticated;
grant create on schema public to wm_ai_company_role_reader;
alter function public.wm_ai_my_company_role() owner to wm_ai_company_role_reader;
revoke create on schema public from wm_ai_company_role_reader;
grant execute on function public.wm_ai_my_company_role() to authenticated;

commit;

-- 멤버십 승인·회수는 승인자와 변경 이력을 확인할 수 있는 관리 경로에서 수행합니다.
-- 입찰, 원가, 비공개 문서의 읽기 정책은 각 데이터 영역의 소유권·업무 범위에 따로 적용합니다.
