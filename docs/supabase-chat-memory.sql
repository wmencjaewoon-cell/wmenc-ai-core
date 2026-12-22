-- Apply after the Web conversation-history migration in the approved project.
begin;

create index if not exists wm_ai_memory_question_search_idx on public.wm_ai_conversation_entries using gin (
    to_tsvector('pg_catalog.simple', left(coalesce(
        nullif(payload #>> '{request,messages,0,content}', ''), payload ->> 'text', ''
    ), 2000))
) where kind = 'question' and payload #>> '{request,mode}' = 'chat';

create index if not exists wm_ai_memory_answer_turn_idx
    on public.wm_ai_conversation_entries (user_id, conversation_id, turn_id, occurred_at_ms desc, id desc)
    where kind = 'answer';

create index if not exists wm_ai_memory_answer_search_idx on public.wm_ai_conversation_entries using gin (
    to_tsvector('pg_catalog.simple', left(coalesce(payload ->> 'text', ''), 2000))
) where kind = 'answer' and payload ->> 'status' = 'done';

create or replace function public.wm_ai_memory_context_v2(p_conversation_id uuid, p_include_current boolean, p_terms text[])
returns jsonb
language sql stable security invoker set search_path = ''
as $$
    with search_query as (
        select to_tsquery('pg_catalog.simple', string_agg(lower(term) || ':*', ' | ')) as value
        from unnest(p_terms) with ordinality as input(term, position)
        where position <= 6 and term ~ '^[a-zA-Z0-9가-힣]{2,32}$'
    ), questions as not materialized (
        select entry.user_id, entry.conversation_id, entry.id, entry.occurred_at_ms,
            left(coalesce(nullif(entry.payload #>> '{request,messages,0,content}', ''),
                entry.payload ->> 'text', ''), 2000) as user_text,
            entry.payload ->> 'wasClarification' as was_clarification
        from public.wm_ai_conversation_entries as entry
        join public.wm_ai_conversations as room on room.user_id = entry.user_id and room.id = entry.conversation_id
        where entry.user_id = (select auth.uid()) and room.mode = 'chat' and entry.kind = 'question'
            and entry.payload #>> '{request,mode}' = 'chat' and entry.occurred_at_ms <= 253402300799999
    ), current_candidates as (
        select q.*, true as in_current_room, 0::real as relevance
        from questions as q
        where p_include_current and q.conversation_id = p_conversation_id
        order by q.occurred_at_ms desc, q.id desc
        limit 12
    ), question_hits as (
        select q.*, false as in_current_room, ts_rank(document.value, s.value) as relevance
        from questions as q cross join search_query as s
        cross join lateral (select to_tsvector('pg_catalog.simple', q.user_text) as value) as document
        where q.conversation_id <> p_conversation_id and document.value @@ s.value
        order by relevance desc, q.occurred_at_ms desc, q.id desc
        limit 24
    ), answer_hits as (
        select q.*, false as in_current_room, ts_rank(document.value, s.value) as relevance
        from public.wm_ai_conversation_entries as entry
        join questions as q on q.user_id = entry.user_id and q.conversation_id = entry.conversation_id and q.id = entry.turn_id
        cross join search_query as s
        cross join lateral (
            select to_tsvector('pg_catalog.simple', left(coalesce(entry.payload ->> 'text', ''), 2000)) as value
        ) as document
        where q.conversation_id <> p_conversation_id and entry.kind = 'answer' and entry.payload ->> 'status' = 'done'
            and document.value @@ s.value
        order by relevance desc, q.occurred_at_ms desc, q.id desc
        limit 24
    ), related_candidates as (
        select chosen.* from (
            select distinct on (id) hit.* from (
                select * from question_hits union all select * from answer_hits
            ) as hit
            order by id, relevance desc
        ) as chosen
        order by relevance desc, occurred_at_ms desc, id desc
        limit 24
    ), evaluated as (
        select candidate.*, answer.payload as reply,
            answer.payload is not null and candidate.was_clarification is distinct from 'true'
            and btrim(candidate.user_text) <> ''
            and coalesce(answer.payload -> 'analysis', 'null'::jsonb) = 'null'::jsonb
            and coalesce(answer.payload #> '{chat,repair_result}', 'null'::jsonb) = 'null'::jsonb
            and coalesce(answer.payload #> '{chat,tools,nearby}', 'null'::jsonb) = 'null'::jsonb
            and coalesce(answer.payload #>> '{chat,done_reason}', 'stop') not in (
                'context_required', 'user_context', 'location_context', 'observed_safety'
            ) as eligible
        from (select * from current_candidates union all select * from related_candidates) as candidate
        left join lateral (
            select entry.payload
            from public.wm_ai_conversation_entries as entry
            where entry.user_id = candidate.user_id and entry.conversation_id = candidate.conversation_id
                and entry.turn_id = candidate.id and entry.kind = 'answer'
                and entry.payload ->> 'status' = 'done' and btrim(entry.payload ->> 'text') <> ''
                and coalesce(entry.payload #>> '{chat,completion_status}', 'complete') = 'complete'
                and coalesce(entry.payload #>> '{chat,done_reason}', 'stop') not in ('length', 'max_tokens', 'repetition')
            order by entry.occurred_at_ms desc, entry.id desc
            limit 1
        ) as answer on true
    ), selected as (
        (select * from evaluated where in_current_room and eligible order by occurred_at_ms desc, id desc limit 6)
        union all
        (select * from evaluated where not in_current_room and eligible order by relevance desc, occurred_at_ms desc, id desc limit 12)
    ), excerpts as (
        select item.user_id, item.conversation_id, item.user_text,
            left(item.reply ->> 'text', 2000) as assistant_text,
            to_timestamp(item.occurred_at_ms / 1000.0) as created_at, coalesce(products.titles, '[]'::jsonb) as product_titles
        from selected as item
        cross join lateral (
            select jsonb_agg(picked.title) as titles from (
                select left(product.value ->> 'title', 160) as title
                from jsonb_array_elements(case
                    when jsonb_typeof(item.reply #> '{chat,products}') = 'array' then item.reply #> '{chat,products}'
                    else '[]'::jsonb end) with ordinality as product(value, position)
                where product.position <= 10 and jsonb_typeof(product.value -> 'title') = 'string'
                    and coalesce(product.value ->> 'link_type', 'product_page') = 'product_page'
                order by product.position
                limit 3
            ) as picked
        ) as products
    )
    select jsonb_build_object(
        'version', 2,
        'has_history', exists(select 1 from questions),
        'same_room_candidates', count(*) filter (where in_current_room),
        'related_candidates', count(*) filter (where not in_current_room),
        'without_completed_answer', count(*) filter (where reply is null),
        'excluded_by_policy', count(*) filter (where reply is not null and not eligible),
        'turns', coalesce((select jsonb_agg(to_jsonb(excerpt)) from excerpts as excerpt), '[]'::jsonb)
    )
    from evaluated;
$$;

revoke all on function public.wm_ai_memory_context_v2(uuid, boolean, text[]) from public, anon, authenticated;
grant execute on function public.wm_ai_memory_context_v2(uuid, boolean, text[]) to authenticated;

-- Preserve the previous return shape for Core versions already deployed.
create or replace function public.wm_ai_memory_context(p_conversation_id uuid, p_include_current boolean, p_terms text[])
returns table (user_id uuid, conversation_id uuid, user_text text, assistant_text text, created_at timestamptz)
language sql stable security invoker set search_path = ''
as $$
    select * from jsonb_to_recordset(public.wm_ai_memory_context_v2(p_conversation_id, p_include_current, p_terms) -> 'turns')
        as turn(user_id uuid, conversation_id uuid, user_text text, assistant_text text, created_at timestamptz);
$$;

revoke all on function public.wm_ai_memory_context(uuid, boolean, text[]) from public, anon, authenticated;
grant execute on function public.wm_ai_memory_context(uuid, boolean, text[]) to authenticated;

commit;
