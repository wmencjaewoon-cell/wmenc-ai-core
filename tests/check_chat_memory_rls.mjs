import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const dependencyDir = process.argv[2]
if (!dependencyDir) throw new Error('Pass the temporary directory containing @electric-sql/pglite.')
const require = createRequire(join(resolve(dependencyDir), 'package.json'))
const { PGlite } = require('@electric-sql/pglite')
const historyMigration = await readFile(process.argv[3] ?? new URL(
  '../../wmenc-ai-web/supabase/migrations/20261221000000_wm_ai_conversation_history.sql', import.meta.url), 'utf8')
const migration = await readFile(new URL('../docs/supabase-chat-memory.sql', import.meta.url), 'utf8')
const dataDir = await mkdtemp(join(tmpdir(), 'wm-ai-memory-rls-'))
const userA = '00000000-0000-4000-8000-000000000001'
const userB = '00000000-0000-4000-8000-000000000002'
const roomA = '00000000-0000-4000-8000-000000000101'
const roomB = '00000000-0000-4000-8000-000000000102'
const terms = ['욕실', '타일']
let db = new PGlite(dataDir)

async function user(id) {
  await db.exec('set role authenticated')
  await db.query("select set_config('request.jwt.claim.sub', $1, false)", [id])
}

async function save(question, answer, room = roomA, reason = 'stop') {
  const turnId = randomUUID()
  const time = Date.now()
  await db.query('insert into wm_ai_conversations (id, mode, title, created_at_ms) values ($1,$2,$3,$4) on conflict do nothing',
    [room, 'chat', '시험 방', time])
  await db.query(`insert into wm_ai_conversation_entries (id, conversation_id, turn_id, kind, occurred_at_ms, payload)
      values ($1,$2,$1,'question',$3,$4),($5,$2,$1,'answer',$6,$7),($8,$2,$1,'answer',$9,$10)`, [
    turnId, room, time, { text: question, request: { mode: 'chat', messages: [{ role: 'user', content: question }] } },
    randomUUID(), time + 1, { text: answer, status: 'done', chat: { completion_status: 'complete', done_reason: reason } },
    randomUUID(), time + 2, { text: '중단된 재시도 답변', status: 'incomplete' },
  ])
  return {turnId, time}
}

async function recall(room, includeCurrent, keywords = terms) {
  return (await db.query('select * from wm_ai_memory_context($1::uuid, $2, $3::text[])', [room, includeCurrent, keywords])).rows
}

try {
  await db.exec(`create role authenticated; create role anon; create schema auth;
      create table auth.users (id uuid primary key);
      create function auth.uid() returns uuid language sql stable as $$
          select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid
      $$;
      grant usage on schema auth to authenticated;`)
  await db.query('insert into auth.users (id) values ($1), ($2)', [userA, userB])
  await db.exec(historyMigration)
  await db.exec(migration)

  await user(userA)
  await save('욕실 타일은 무광 청록색입니다.', '청록색을 기록했습니다.')
  await save('책장에는 오크를 사용합니다.', '오크를 기록했습니다.')
  const superseded = await save('욕실 타일의 과거 추천입니다.', '이전 추천은 붉은색입니다.')
  await db.query(`insert into wm_ai_conversation_entries (id, conversation_id, turn_id, kind, occurred_at_ms, payload)
      values ($1,$2,$3,'answer',$4,$5)`, [randomUUID(), roomA, superseded.turnId, superseded.time + 3,
    { text: '지금 검색한 새 답변입니다.', status: 'done', chat: { done_reason: 'stop', search_status: 'success' } },
  ])
  await user(userB)
  await save('욕실 타일은 자주색입니다.', '자주색을 기록했습니다.')
  assert.deepEqual((await recall(roomB, false)).map(row => row.user_id), [userB])
  assert.equal((await recall(roomA, false)).length, 0)
  assert.equal((await db.query('select id from wm_ai_conversation_entries where user_id = $1', [userA])).rows.length, 0)
  await assert.rejects(db.query('delete from wm_ai_conversation_entries where user_id = $1', [userA]), /permission denied/)
  await assert.rejects(db.query(
    'insert into wm_ai_conversations (user_id,id,mode,title,created_at_ms) values ($1,$2,$3,$4,$5)',
    [userA, randomUUID(), 'chat', '다른 사용자', Date.now()],
  ), /row-level security/)
  await db.exec('reset role; set role anon')
  await assert.rejects(recall(roomA, true), /permission denied/)
  await db.close()
  db = new PGlite(dataDir)

  await user(userA)
  const same = await recall(roomA, true)
  const related = await recall(roomB, false)
  assert.equal(same.length, 3)
  assert.equal(related.length, 2)
  assert.ok([...same, ...related].every(row => row.user_id === userA))
  assert.deepEqual(related.map(row => row.assistant_text).sort(), ['지금 검색한 새 답변입니다.', '청록색을 기록했습니다.'])
  assert.ok(same.every(row => !/중단된|붉은색/.test(row.assistant_text)))
  const product = '쿠팡에서 샤워기 호스 2m 찾아줘'
  await save(product, '상품 링크 https://example.com/product', roomA, 'product_search')
  const keywords = ['호스', '찾아', '구매']
  assert.deepEqual((await recall(roomB, true, keywords)).map(row => row.user_text), [product])
  const counts = async () => (await db.query(
    'select wm_ai_memory_context_v2($1::uuid, true, $2::text[]) as result', [roomB, keywords],
  )).rows[0].result
  await save('찾아본 호스 길이는?', '추가 질문', roomA, 'context_required')
  await save('호스 구매', '중단됨', roomA, 'length')
  const report = await counts()
  assert.equal(report.version, 2)
  assert.equal(report.related_candidates, 3)
  assert.equal(report.without_completed_answer, 1)
  assert.equal(report.excluded_by_policy, 1)
  assert.deepEqual(report.turns.map(row => row.user_text), [product])
  await user(userB)
  assert.deepEqual(await recall(roomB, true, keywords), [])
  assert.equal((await counts()).related_candidates, 0)
  assert.deepEqual((await counts()).turns, [])
  assert.equal((await db.query("select to_regclass('public.wm_ai_chat_turns') as separate_storage")).rows[0].separate_storage, null)
  console.log('PostgreSQL RLS, same-room history, related-room search and data recovery passed.')
} finally {
  await db.close()
  await rm(dataDir, { recursive: true, force: true })
}
