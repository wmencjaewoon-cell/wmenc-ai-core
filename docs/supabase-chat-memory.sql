-- Apply after the Web conversation-history migration in an approved test project.
begin;

create index if not exists wm_ai_memory_question_search_idx on public.wm_ai_conversation_entries using gin (
    to_tsvector('pg_catalog.simple', left(coalesce(
        nullif(payload #>> '{request,messages,0,content}', ''), payload ->> 'text', ''
    ), 2000))
) where kind = 'question' and payload #>> '{request,mode}' = 'chat';

create index if not exists wm_ai_memory_answer_turn_idx
    on public.wm_ai_conversation_entries (user_id, conversation_id, turn_id, occurred_at_ms desc, id desc)
    where kind = 'answer';

create or replace function public.wm_ai_memory_context(p_conversation_id uuid, p_include_current boolean, p_terms text[])
returns table (user_id uuid, conversation_id uuid, user_text text, assistant_text text, created_at timestamptz)
language sql stable security invoker set search_path = ''
as $$
    with search_query as (
        select to_tsquery('pg_catalog.simple', string_agg(lower(term) || ':*', ' | ')) as value
        from unnest(p_terms) with ordinality as input(term, position)
        where position <= 6 and term ~ '^[a-zA-Z0-9가-힣]{2,32}$'
    ), turns as not materialized (
        select question.user_id, question.conversation_id, question.id, question.occurred_at_ms,
            left(coalesce(nullif(question.payload #>> '{request,messages,0,content}', ''), question.payload ->> 'text', ''), 2000)
                as user_text,
            left(answer.payload ->> 'text', 2000) as assistant_text
        from public.wm_ai_conversation_entries as question
        join public.wm_ai_conversations as room on room.user_id = question.user_id and room.id = question.conversation_id
        join lateral (
            select entry.payload
            from public.wm_ai_conversation_entries as entry
            where entry.user_id = question.user_id and entry.conversation_id = question.conversation_id
                and entry.turn_id = question.turn_id and entry.kind = 'answer'
                and entry.payload ->> 'status' = 'done'
                and btrim(entry.payload ->> 'text') <> ''
                and coalesce(entry.payload #>> '{chat,completion_status}', 'complete') = 'complete'
                and coalesce(entry.payload #>> '{chat,done_reason}', 'stop') not in ('length', 'max_tokens', 'repetition')
            order by entry.occurred_at_ms desc, entry.id desc
            limit 1
        ) as answer on true
        where question.user_id = (select auth.uid()) and room.mode = 'chat'
            and question.kind = 'question' and question.payload #>> '{request,mode}' = 'chat'
            and question.payload ->> 'wasClarification' is distinct from 'true'
            and question.occurred_at_ms <= 253402300799999
            and coalesce(answer.payload #>> '{chat,done_reason}', 'stop') in ('stop', 'complete')
            and coalesce(answer.payload #>> '{chat,search_status}', 'skipped') = 'skipped'
            and coalesce(answer.payload #>> '{chat,image_search_status}', 'skipped') = 'skipped'
            and coalesce(answer.payload #>> '{chat,product_search_status}', 'skipped') = 'skipped'
            and coalesce(answer.payload -> 'analysis', 'null'::jsonb) = 'null'::jsonb
            and coalesce(answer.payload #> '{chat,repair_result}', 'null'::jsonb) = 'null'::jsonb
            and coalesce(answer.payload #> '{chat,tools,nearby}', 'null'::jsonb) = 'null'::jsonb
            and coalesce(answer.payload #> '{chat,tools,weather}', 'null'::jsonb) = 'null'::jsonb
    ), current_room as (
        select m.* from turns as m
        where p_include_current and m.conversation_id = p_conversation_id and btrim(m.user_text) <> ''
        order by m.occurred_at_ms desc, m.id desc
        limit 6
    ), related_rooms as (
        select m.* from turns as m cross join search_query as q
        where m.conversation_id <> p_conversation_id and to_tsvector('pg_catalog.simple', m.user_text) @@ q.value
        order by ts_rank(to_tsvector('pg_catalog.simple', m.user_text), q.value) desc, m.occurred_at_ms desc, m.id desc
        limit 12
    )
    select recalled.user_id, recalled.conversation_id, recalled.user_text, recalled.assistant_text,
        to_timestamp(recalled.occurred_at_ms / 1000.0) as created_at
    from (select * from current_room union all select * from related_rooms) as recalled;
$$;

revoke all on function public.wm_ai_memory_context(uuid, boolean, text[]) from public, anon, authenticated;
grant execute on function public.wm_ai_memory_context(uuid, boolean, text[]) to authenticated;

commit;
