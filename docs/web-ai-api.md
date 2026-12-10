# WM AI 웹 테스트 API

## 실행 흐름

| 경로 | 분석 방식 | 결과 |
| --- | --- | --- |
| `/api/v1/chat`, `/api/v1/web/chat` | 일반 대화와 검색, 대화형 A/S의 `repair_result` | JSON 또는 NDJSON |
| `/analyze-supabase/start` | Market의 두 단계 전문 분석, 서명된 첨부 조회, lease와 Edge 콜백 | HTTP 202 접수 후 Market의 완료 Edge에서 안전 정책과 저장 적용 |
| `/api/v1/web/as/analyze`, `/api/v1/web/as/analyze-media` | Market과 같은 Core 진단·상세 검증기, 요청으로 전달한 첨부 | HTTP 200의 테스트 결과, 단계별 이미지, 관리자 진단 정보 |

웹 전문 분석의 `test_id`는 요청 추적에 쓰입니다. 결과는 호출자에게 반환되며 운영 분석 테이블과 Storage에 추가되는 항목은 없습니다. 운영 앱에 표시되는 결과는 Edge 안전 정책을 추가로 거칩니다. 웹에서 그 전 단계인 공통 Core 결과를 비교할 수 있습니다.

## 활성화와 인증

Windows의 Core `.env`에서 접근 모드와 사용량을 설정한 뒤 Core를 재시작합니다. `WM_AI_WEB_TEST_ENABLED`는 웹 API 전체의 활성화 설정이며 기본값은 `false`입니다.

```dotenv
SUPABASE_ENABLED=true
SUPABASE_URL=https://<프로젝트>.supabase.co
SUPABASE_PUBLISHABLE_KEY=<프로젝트 공개 키>
WM_AI_WEB_TEST_ENABLED=true
WM_AI_WEB_ALLOW_ALL_USERS=false
WM_AI_WEB_TEST_USER_IDS=<승인된 UUID>,<승인된 UUID>
```

- `WM_AI_WEB_ALLOW_ALL_USERS=false`는 기존 UUID 허용 목록을 적용합니다. 이 모드에서 목록이 비어 있으면 모든 계정의 접근을 거부합니다.
- `WM_AI_WEB_ALLOW_ALL_USERS=true`는 같은 Supabase 프로젝트에서 인증을 완료한 모든 로그인 계정에 웹 API를 허용합니다. 이 모드에서 UUID 허용 목록은 비워도 됩니다.

브라우저는 기존 Supabase 로그인에서 받은 **access token**을 `Authorization: Bearer <access_token>`으로 보냅니다. 두 모드 모두 Core가 토큰의 프로젝트·형식·만료를 확인하고, 설정한 Supabase Auth의 `/auth/v1/user`에서 인증을 확인합니다. 본인 데이터와 주변 검색에는 같은 사용자 토큰을 사용하며 기존 소유권 확인과 RLS가 적용됩니다. 브라우저의 Supabase 클라이언트에는 프로젝트 공개 키를 사용합니다. [Supabase 사용자 확인](https://supabase.com/docs/reference/javascript/auth-getuser), [Supabase JWT](https://supabase.com/docs/guides/auth/jwts)

Windows에서는 `python -m app --port 8100`으로 실행합니다. 웹 서버의 동일 출처 프록시는 승인받은 배포에서 `/api/v1/web/*`만 `http://127.0.0.1:8100`으로 전달하고 원본 `Host`를 `127.0.0.1`로 설정합니다. React 개발 서버도 같은 경로를 로컬 Core로 프록시할 수 있습니다. 기존 Market HTTPS 경로에는 기존 서버 간 헤더를 사용합니다. Mac에서 React를 개발할 때는 Mac에서 실행한 Core를 프록시 대상으로 사용할 수 있습니다.

## 계정별 요청 제한

| 환경변수 | 기본값 | 적용 방식 |
| --- | --- | --- |
| `WM_AI_WEB_MAX_CONCURRENT_REQUESTS_PER_USER` | `2` | 한 계정에서 동시에 처리할 웹 요청 수 |
| `WM_AI_WEB_RATE_LIMIT_REQUESTS` | `30` | 한 계정이 최근 제한 시간 동안 처리 허가를 받을 수 있는 웹 요청 수 |
| `WM_AI_WEB_RATE_LIMIT_WINDOW_SECONDS` | `60` | 요청 횟수를 계산하는 이동 구간의 길이(초) |

웹 경로 전체에서 인증된 사용자 UUID별로 한도를 적용합니다. NDJSON 스트리밍은 응답이 종료되거나 연결이 끊길 때까지 동시 요청 한 자리를 사용합니다. 사용량은 처리 허가를 받을 때 요청당 한 번 기록합니다. 전문 A/S에서 여러 번 모델을 호출해도 한 웹 요청으로 집계됩니다. 계정별 제한 단계에서 거절된 요청은 횟수에 추가되지 않습니다.

- 동시 요청 한도에 도달하면 HTTP 429와 `error.code=web_user_busy`를 반환합니다. 진행 중인 요청이 끝난 뒤 다시 호출할 수 있습니다.
- 요청 횟수 한도에 도달하면 HTTP 429와 `error.code=web_rate_limited`, 재시도까지 남은 초를 담은 `Retry-After` 헤더를 반환합니다.
- 전체 모델 실행 한도는 기존 `WM_AI_MAX_CONCURRENT_CHATS`가 적용되며 기본값은 `1`입니다. 이 한도에 도달한 모델 요청은 기존 `chat_busy` 오류를 받습니다.

계정별 한도는 Core 프로세스의 메모리에 저장되며 재시작할 때 초기화됩니다. 기본 실행 명령은 단일 워커를 사용합니다. 여러 프로세스로 확장할 때 전체 서버에 동일한 계정별 한도를 적용하려면 공용 사용량 저장소가 필요합니다.

## 엔드포인트

아래 경로에는 모두 Supabase Bearer 인증이 필요합니다. Swagger는 Core의 `/docs`에서 확인합니다.

| 메서드 및 경로 | 입력 | 출력 |
| --- | --- | --- |
| `POST /api/v1/web/chat` | 기존 `messages`, `stream`, 검색 모드와 선택적인 `location` | JSON의 `answer` 등 기존 채팅 형식. `stream: true`이면 NDJSON `delta`, `done` 또는 `error` |
| `POST /api/v1/web/as/analyze` | `description`, 선택적인 `categories`, `symptoms`, `include_images`, `clarification_answer` | `WebAnalysisResult` |
| `POST /api/v1/web/as/analyze-media` | `multipart/form-data`의 `payload` JSON 문자열과 반복 `files` | 같은 `WebAnalysisResult`. 사진 최대 5장·각 10MB, 동영상 1개·30MB·60초 |
| `GET /api/v1/web/search/web?query=…` | 공개 웹 검색어 | 웹 결과, 검색 상태, 실패한 검색 엔진 |
| `GET /api/v1/web/search/images?query=…&limit=5` | 공개 이미지 검색어 | 원본과 이미지 URL이 있는 검색 후보 |
| `GET /api/v1/web/search/products?query=…&limit=5` | 공개 공구 또는 부품 이름 | 기존 온라인 구매 후보 |
| `GET /api/v1/web/user/context` | 현재 로그인한 사용자의 토큰 | 본인 프로필, 대표동네와 반경 |
| `POST /api/v1/web/as/nearby` | 완료된 **기존 Market 분석**의 `analysis_id`와 연관된 `home_id` | `nearby-as-places`의 `internal`, `external`, `warning` |

채팅의 단독 날짜·시간 질문은 Core의 `WM_AI_TIMEZONE`에 맞춰 답합니다. 기본값은 `Asia/Seoul`입니다. JSON과 NDJSON의 `done`에 `done_reason: "system_time"`이 오면 기존 `answer`를 표시하면 됩니다. 날짜, 요일, 남은 일수의 응답 형식과 Windows 검증 명령은 [Core 실행 문서](../README.md#날짜와-시간)에 있습니다.

뉴스, 날씨 등 최신 정보의 시점을 확인하지 못하면 `done_reason: "freshness_unverified"`와 확인 가능한 범위를 설명하는 `answer`가 옵니다. 화면에서 검색 상태를 표시할 때는 기존 `search_status`, `search_used`, `sources`를 사용합니다.

전문 분석의 `status`는 `completed`, `needs_more_info`, `limited`, `emergency`, `failed`입니다. 상세 검증 소진은 HTTP 200 `limited`에 진단, 원인 후보와 안전한 대응을 담습니다. 지원 가능한 조치가 부족하면 `recommended_action`을 `expert_required`로 돌리되 `diagnostics.difficulty`의 진단 추정치와 `diagnostics.manual_status=unavailable`을 별도로 표시합니다. 모델 호출 자체가 실패하면 HTTP 오류와 함께 `status=failed`, `error` 및 수집한 진단 정보가 옵니다. 인증·입력 검증 오류는 Core의 공통 오류 형식을 사용합니다.

`WebAnalysisResult`에는 `report` 외에 `steps`, `tools`, `parts`, `images`, `searches`, `elapsed_seconds`, `diagnostics`가 있습니다. `steps[].step_id`는 한 테스트 응답에서 고유합니다. 단계·공구·부품의 `image_ids`는 최상위 `images[].id`를 참조합니다. 이미지의 `related_step_ids`에는 연결된 단계가 들어갑니다. `diagnostics`는 사용 모델, 모델·서버의 진단 유형, 추정 난이도, 상세 안내 상태, 호출별 입력·출력 토큰과 시간, 검증 실패 코드를 제공합니다. `searches`는 실제로 호출한 공개 이미지 검색어, 확인한 후보 수와 채택한 수를 제공합니다. 운영 분석 원문·사용자 ID·인증 헤더는 진단 필드에 포함하지 않습니다.

추가 질문의 `clarification.id`와 선택한 `clarification.options[].id`를 다음 요청의 `question_id`와 `option_id`로 보냅니다. 설명·선택 분류와 첨부는 처음 요청과 동일하게 보냅니다. 선택은 작성자와 같은 입력에 묶여 있으며 Core가 재시작되면 질문을 다시 받아야 합니다.

## 단계 이미지와 검토 가이드

`AS_REVIEWED_GUIDES_FILE`은 Core 운영자가 승인한 로컬 JSON 파일입니다. 최상위 `guides` 배열에 `id`, `status: "published"`, `reviewed_at`, `source`, `target_id`, `operation`, `applicability`, `manual`, `images`를 둡니다. `source`는 `manufacturer`, `reviewed_guide`, `internal` 중 하나입니다. `applicability`는 작업 가능 조건에 해당하며 사용자 설명 또는 확인 답변에서 명시적으로 확인 가능한 구체적인 관찰 문구를 사용합니다. `manual`은 준비·작업·확인, 중단 조건과 검증 대상을 포함하는 구조화 상세 안내입니다. 카탈로그가 비어 있으면 일반 절차를 실행합니다. [지원되는 대상 ID](../app/as_analysis/targets.py), [가이드 데이터 형식](../app/as_analysis/reviewed_guides.py)

가이드 파일의 전체 필드와 제한값은 Core 가상환경에서 아래 명령으로 확인합니다.

```powershell
.\.venv\Scripts\python.exe -c "import json; from app.as_analysis.reviewed_guides import ReviewedGuides; print(json.dumps(ReviewedGuides.model_json_schema(), ensure_ascii=False, indent=2))"
```

`images`는 이미지와 원본의 공개 HTTPS 주소, `description`, `kind`, `phase`를 받습니다. `kind`는 `tool`, `part`, `target`, `repair_step`, `before_after`입니다. 같은 단계 유형이 여러 번 나오면 `step_number`로 가이드의 해당 순번을 지정합니다. `tool`·`part`는 검증된 목록의 정확한 `item` 이름을 함께 지정합니다. 선택된 가이드의 승인 이미지는 `reviewed`로 표시됩니다.

검색으로 보완한 이미지는 `metadata_matched`로 표시됩니다. 공개 검색 결과의 제목과 설명이 검증 대상 또는 공구·부품에 맞으면 연결합니다. 절차 참고 이미지는 `AS_IMAGE_TRUSTED_DOMAINS`에 등록한 출처이며 승인 대상·작업·단계 문구가 일치할 때만 연결합니다. 전후 비교 이미지는 검토 가이드에서 가져옵니다. 일치하는 공개 이미지가 없거나 위험·불확실 판정이면 이미지가 없는 단계를 반환합니다. 브라우저에서 `metadata_matched`는 검색 설명으로 관련성을 판단한 참고 이미지로 표시합니다.

## 주변 검색의 기존 계약

Market `1b7ddbd`의 `nearby-as-places`는 현재 사용자의 완료 분석, 그 분석에 연결된 본인 `user_homes`, 최종 A/S 안전 판정을 확인합니다. `purchase_search`의 실제 물품·판매 업종과 `service_search`의 수리 업종을 나눠 검색하고 기존 Kakao 설정을 사용합니다. Core의 웹 경로는 같은 사용자 JWT로 이 함수를 호출하고 기존 분석 ID와 집 ID만 전달합니다. 테스트 ID는 `report.service_search`와 `report.purchase_search`의 미리보기에 사용합니다.

기존 Market 분석으로 주변 검색을 할 경우 현재 Edge 계약을 사용할 수 있습니다. 저장하지 않은 웹 테스트에서 지도 결과까지 검증하려면 별도 테스트 Edge 경로에서 본인 집 소유권과 Core에서 검증한 검색 계획을 확인하는 계약이 필요합니다. Market 앱에 단계 이미지를 표시하려면 앱 결과 타입과 운영 저장 스키마 확장이 필요합니다.

## React에서 호출하는 예

아래 코드는 웹 접근 권한이 있는 사용자의 `supabase` 세션을 사용합니다. 웹 프록시를 적용하면 동일한 상대 경로를 개발과 운영에 사용할 수 있습니다.

```ts
async function core(path: string, init: RequestInit = {}) {
  const { data: { session } } = await supabase.auth.getSession()
  if (!session) throw new Error('로그인이 필요합니다.')
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${session.access_token}`)
  return fetch(`/api/v1/web${path}`, { ...init, headers })
}

const symptoms = { description: '서랍 손잡이의 고정 나사가 풀렸어요.', include_images: true }
const first = await core('/as/analyze', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(symptoms),
})
const result = await first.json()

// 사용자가 고른 버튼의 id를 사용합니다.
async function sendSelection(questionId: string, optionId: string, files: File[] = []) {
  const payload = { ...symptoms, clarification_answer: { question_id: questionId, option_id: optionId } }
  if (files.length) {
    const form = new FormData()
    form.append('payload', JSON.stringify(payload))
    files.forEach(file => form.append('files', file))
    return core('/as/analyze-media', { method: 'POST', body: form })
  }
  return core('/as/analyze', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  })
}

// 사진 또는 영상을 처음 보낼 때도 payload와 files를 사용합니다.
async function analyzeFiles(files: File[]) {
  const form = new FormData()
  form.append('payload', JSON.stringify(symptoms))
  files.forEach(file => form.append('files', file))
  return core('/as/analyze-media', { method: 'POST', body: form })
}

async function streamChat(content: string, onEvent: (event: unknown) => void) {
  const response = await core('/chat', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ stream: true, messages: [{ role: 'user', content }] }),
  })
  if (!response.ok || !response.body) throw new Error(`채팅 요청 실패 (${response.status})`)
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      pending += value
      const lines = pending.split('\n')
      pending = lines.pop() ?? ''
      for (const line of lines) if (line.trim()) onEvent(JSON.parse(line))
    }
    if (pending.trim()) onEvent(JSON.parse(pending))
  } finally {
    reader.releaseLock()
  }
}
```

파일 전송에는 브라우저가 `Content-Type` 경계값을 설정하도록 둡니다. 전문 분석 요청은 진단과 상세 검증을 마친 뒤 JSON을 반환하므로 테스트 웹 프록시의 응답 제한을 테스트 모델과 영상 크기에 맞춥니다. [FastAPI 파일 양식 요청](https://fastapi.tiangolo.com/tutorial/request-forms-and-files/)
