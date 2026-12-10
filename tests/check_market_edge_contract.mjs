// Run the pinned Edge Function handlers locally with a fixture database and Kakao transport.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { stripTypeScriptTypes } from 'node:module'
import { resolve } from 'node:path'

const market = resolve(process.argv[2] || '../market/interior-market')
const source = name => execFileSync('git', ['-C', market, 'show', `1b7ddbd:supabase/functions/${name}`], { encoding: 'utf8' })
const sharedCode = stripTypeScriptTypes(source('_shared/asAnalysis.ts'), { mode: 'transform' })
const shared = await import(`data:text/javascript;base64,${Buffer.from(sharedCode).toString('base64')}`)
const python = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python'
const { raw, referral } = JSON.parse(execFileSync(python, ['-c', `
import json, sys
sys.path.insert(0, 'tests')
from app.as_analysis.report import process_diagnosis, complete_diagnosis_report, build_repair_referral_report
from test_market_analysis_pipeline import DESCRIPTION, diagnosis, self_manual
initial = process_diagnosis(json.dumps(diagnosis(preconditions=[
    '서랍 안쪽의 손잡이 고정 나사에 안전하게 접근할 수 있는지 확인하세요.'
]), ensure_ascii=False), DESCRIPTION, False)
print(json.dumps({
    'raw': complete_diagnosis_report(initial, json.dumps(self_manual(), ensure_ascii=False), DESCRIPTION, False),
    'referral': build_repair_referral_report(initial, []),
}))
`], { encoding: 'utf8' }))

const analysis = '03966876-2958-4de0-a2d8-baca32f4beb5'
const owner = 'f78483b0-eb65-4a2e-9d07-dea93d39d754'
const otherUser = 'e9a67c4f-b6dc-4b84-914e-660221fb0561'
const home = 'c86077f8-094d-4c42-8493-d52f16863b1d'
const otherHome = 'ad77fe69-d29e-4a11-b822-849e4ed0f86c'
const lease = 'dccb9895-b185-45a0-b8d2-5b10ed822ff2'
const input = { home_id: home, description: '서랍 손잡이가 흔들려요.', categories: [], symptoms: [],
  safety_answer: 'none', hazards: [], consent_version: shared.AS_CONSENT_VERSION, media: [] }
let row = { id: analysis, user_id: owner, lease_id: lease, status: 'processing', input_payload: input }
const rpcCalls = []
const kakaoQueries = []
let sqlAcceptsV3 = true

function tableQuery(table) {
  const filters = new Map()
  const hits = () => {
    const records = { as_ai_analyses: [row], user_homes: [{ id: home, user_id: owner, latitude: 37.5, longitude: 127.0 }],
      as_repair_guides: [], profiles: [] }[table]
    assert.ok(records, table)
    return records.filter(record => [...filters].every(([name, value]) => record[name] === value))
  }
  const query = {
    select() { return query },
    eq(name, value) { filters.set(name, value); return query },
    not() { return query },
    limit() { return query },
    maybeSingle() { return Promise.resolve({ data: hits()[0] ?? null, error: null }) },
    then(resolve) { return Promise.resolve({ data: hits(), error: null }).then(resolve) },
  }
  return query
}

function createFixtureClient(_url, key, options) {
  if (key === 'public-fixture') {
    const id = options.global.headers.Authorization === 'Bearer owner-fixture' ? owner : otherUser
    return { auth: { getUser: async () => ({ data: { user: { id } }, error: null }) } }
  }
  assert.equal(key, 'database-fixture')
  return { from: tableQuery, async rpc(name, params) {
    rpcCalls.push({ name, params })
    assert.equal(params.p_id, analysis)
    assert.equal(params.p_user_id, owner)
    assert.equal(params.p_lease, lease)
    if (name === 'fail_as_ai_analysis') {
      row = { ...row, status: 'failed' }
      return { data: row, error: null }
    }
    assert.equal(name, 'complete_as_ai_analysis')
    if (!sqlAcceptsV3 && params.p_result.schema_version === 3) {
      return { data: null, error: { message: 'INVALID_ANALYSIS_RESULT', code: 'P0001' } }
    }
    row = { ...row, status: 'completed', result: params.p_result }
    return { data: row, error: null }
  } }
}

async function fakeKakao(endpoint, request) {
  const url = new URL(endpoint)
  assert.equal(request.headers.Authorization, 'KakaoAK kakao-fixture')
  assert.equal(url.origin, 'https://dapi.kakao.com')
  assert.equal(url.searchParams.get('x'), '127')
  assert.equal(url.searchParams.get('y'), '37.5')
  kakaoQueries.push(url.searchParams.get('query'))
  return Response.json({ documents: [] })
}

function handler(filename) {
  let registered
  const values = { SUPABASE_URL: 'https://fixture.test', SUPABASE_ANON_KEY: 'public-fixture',
    SUPABASE_SERVICE_ROLE_KEY: 'database-fixture', AS_AI_CALLBACK_SECRET: 'callback-fixture',
    KAKAO_REST_API_KEY: 'kakao-fixture' }
  const deno = { serve: callback => { registered = callback }, env: { get: key => values[key] } }
  const script = source(filename).replace(/^import [^\n]*;\n/gm, '')
  const run = new Function('Deno', 'createClient', 'fetch', 'applyAsSafetyPolicy', 'parseAnalysisInput',
    stripTypeScriptTypes(script, { mode: 'transform' }))
  run(deno, createFixtureClient, fakeKakao, shared.applyAsSafetyPolicy, shared.parseAnalysisInput)
  return registered
}

const complete = handler('complete-as-ai-analysis/index.ts')
const nearby = handler('nearby-as-places/index.ts')
const completion = { analysis_id: analysis, user_id: owner, lease_id: lease, status: 'completed',
  model: 'qwen3-vl:8b-instruct', raw_result: raw }
const request = (body, headers) => new Request('https://fixture-local.test/', {
  method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body),
})
const callbackHeaders = { 'X-WMENC-AI-SECRET': 'callback-fixture' }
const session = { Authorization: 'Bearer owner-fixture' }

assert.equal((await complete(request(completion, {}))).status, 401)
assert.equal((await complete(request({ ...completion, lease_id: otherHome }, callbackHeaders))).status, 409)
assert.equal(rpcCalls.length, 0)
const completed = await complete(request(completion, callbackHeaders))
assert.equal(completed.status, 200)
assert.equal((await completed.json()).completed, true)
assert.equal(row.result.schema_version, 3)
assert.equal(row.result.recommended_action, 'self_repair')
assert.deepEqual(row.result.purchase_search, raw.purchase_search)
assert.deepEqual(row.result.service_search, raw.service_search)
assert.equal((await (await complete(request(completion, callbackHeaders))).json()).duplicate, true)
assert.equal((await nearby(request({ analysis_id: analysis, home_id: otherHome }, session))).status, 403)
assert.equal((await nearby(request({ analysis_id: analysis, home_id: home }, { Authorization: 'Bearer other-fixture' }))).status, 404)
assert.deepEqual(kakaoQueries, [])
assert.equal((await nearby(request({ analysis_id: analysis, home_id: home }, session))).status, 200)
assert.deepEqual(new Set(kakaoQueries), new Set([...raw.purchase_search.flatMap(item => item.store_types), ...raw.service_search]))

row = { ...row, status: 'processing' }
const referred = await complete(request({ ...completion, raw_result: referral }, callbackHeaders))
assert.equal(referred.status, 200)
assert.equal((await referred.json()).completed, true)
assert.equal(row.result.schema_version, 3)
assert.equal(row.result.recommended_action, 'expert_required')
assert.deepEqual(row.result.possible_causes, referral.possible_causes)
assert.deepEqual(row.result.safe_checks, referral.safe_checks)
assert.deepEqual(row.result.repair_steps, [])
assert.deepEqual(row.result.purchase_search, [])

// The checked-in older RPC rejects the v3 output. Exercise how the Edge handler reports that outcome.
const sql = execFileSync('git', ['-C', market, 'show',
  '1b7ddbd:supabase/migrations/20261102000000_as_ai_async_processing.sql'], { encoding: 'utf8' })
assert.match(sql, /schema_version[^\n]+not in \('1', '2'\)/)
row = { ...row, status: 'processing' }
sqlAcceptsV3 = false
const mismatch = await complete(request(completion, callbackHeaders))
assert.equal(mismatch.status, 409)
assert.equal((await mismatch.json()).database_error, 'INVALID_ANALYSIS_RESULT')

const failed = await complete(request({ ...completion, status: 'failed', error_message: '첨부 실패' }, callbackHeaders))
assert.equal(failed.status, 200)
assert.equal((await failed.json()).failed, true)
assert.equal(row.status, 'failed')
console.log('Market v3 callback and nearby search fixture checks passed')
