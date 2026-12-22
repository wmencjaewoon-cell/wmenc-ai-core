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

Windows에서는 Core를 `python -m app --port 8100`으로 실행합니다. Mac의 Vite 개발 프록시는 `WM_AI_CORE_DEV_TARGET`에 지정한 공개 Core HTTPS 또는 개발 루프백에 `/api/v1/web/*`를 전달합니다. 정식 Web은 별도 호스팅에서 같은 출처의 `/api/v1/web/*`를 승인된 공개 Core API `https://ai-web-api.wmenc.co.kr`의 같은 경로로 연결합니다. 프록시는 요청 메서드·본문과 `Authorization`을 전달하고 NDJSON 스트리밍과 `Cache-Control: no-store`를 보존합니다. Windows의 동일 호스트 터널이 Core 루프백을 원본으로 쓰는 구성에서는 터널 원본의 `Host`를 `127.0.0.1`로 확인합니다. [운영 경로 점검](windows-operations.md#4-https와-web-배포-점검)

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
| `POST /api/v1/web/chat` | 기존 `messages`, `stream`, 검색 모드, 위치 필드 및 선택적인 `conversation_id`, `repair_context_token` | JSON 또는 NDJSON. 최종 응답에 `answer`, `display_answer`와 구조화된 결과 포함 |
| `POST /api/v1/web/as/analyze` | `description`, 선택적인 `categories`, `symptoms`, `include_images`, `clarification_answer` | `WebAnalysisResult` |
| `POST /api/v1/web/as/analyze-media` | `multipart/form-data`의 `payload` JSON 문자열과 반복 `files` | 같은 `WebAnalysisResult`. 사진 최대 5장·각 10MB, 동영상 1개·30MB·60초 |
| `GET /api/v1/web/search/web?query=…` | 공개 웹 검색어 | 웹 결과, 검색 상태, 실패한 검색 엔진 |
| `GET /api/v1/web/search/images?query=…&limit=5` | 공개 이미지 검색어 | 원본과 이미지 URL이 있는 검색 후보 |
| `GET /api/v1/web/search/products?query=…&limit=5` | 공개 공구 또는 부품 이름 | 기존 온라인 구매 후보 |
| `POST /api/v1/web/search/nearby` | `query`, 선택적인 `scope`, `home_id`, `location`, `radius_m` | 일반 채팅용 카카오 주변 판매점과 수리업체 결과 |
| `GET /api/v1/web/user/context` | 현재 로그인한 사용자의 토큰 | 본인 프로필, 대표동네와 반경 |
| `POST /api/v1/web/as/nearby` | 완료된 **기존 Market 분석**의 `analysis_id`와 연관된 `home_id` | `nearby-as-places`의 `internal`, `external`, `warning` |

채팅의 단독 날짜·시간 질문은 Core의 `WM_AI_TIMEZONE`에 맞춰 답합니다. 기본값은 `Asia/Seoul`입니다. JSON과 NDJSON의 `done`에 `done_reason: "system_time"`이 오면 기존 `answer`를 표시하면 됩니다. 날짜, 요일, 남은 일수의 응답 형식과 Windows 검증 명령은 [Core 실행 문서](../README.md#날짜와-시간)에 있습니다.

뉴스나 오늘 날씨의 대체 검색에서 시점을 확인하지 못하면 `done_reason: "freshness_unverified"`와 확인 가능한 범위를 설명하는 `answer`가 옵니다. 직접 날씨 조회와 공사 일정 안내의 상태는 `tools.weather.status`에서 확인합니다. `completion_status`는 응답 전송 완료 상태이며 제공자별 조회 결과는 각 도구의 상태 필드에서 읽습니다.

### 채팅 도구 결과

JSON과 NDJSON `done`의 `answer`에는 전체 Markdown이 있습니다. `delta`의 `content`를 순서대로 합치면 같은 값입니다. 이 값은 기존 클라이언트, 복사, 모델 대화 이력에 사용합니다. 카드가 있는 화면에서는 최종 본문을 `display_answer`로 교체하고 구조화된 카드를 그립니다. 빈 문자열은 카드만 표시하는 정상 값입니다. `display_answer`가 `null`이거나 생략된 이전 버전에는 기존 표시 로직을 사용합니다.

```ts
const markdown = result.display_answer ?? legacyMarkdown(result.answer)
```

한 답변에 뉴스와 날씨, 수리와 주변 업체처럼 여러 결과가 들어올 수 있습니다. 값이 있는 카드를 모두 그립니다. `answer`의 Markdown을 파싱해 뉴스 요약이나 기온을 다시 구성할 필요는 없습니다.

| 필드 | 내용 |
| --- | --- |
| `tools.news.articles[]` | `title`, `summary`, `publisher`, 원문 `url`, `source_id`, `publication_date`, `published_at`, `edition_date`, `event_date`, `category`, `evidence_basis` |
| `tools.news.status` | `requested_date`는 요청 날짜 자료, `latest_available`은 당일 자료 대신 확보한 최근 자료, `recent`는 여러 날짜를 포함하는 검색 자료, `unavailable`은 검증된 결과 없음 |
| `tools.news.category`, `requested_count` | 요청 분야와 목표 건수. 실제 건수는 `articles.length` |
| `tools.news.requested_start_date`, `requested_end_date` | 질문에 지정한 범위 또는 기본 최근 기간 |
| `tools.news.searched_start_date`, `searched_end_date`, `period_expanded` | 실제 검증에 적용한 기간과 범위 확장 여부 |
| `tools.news.results_limited`, `notice` | 확인된 자료가 적은지 여부와 사용자 안내 |
| `tools.weather` | 기상청 관측, 요청한 날짜 범위, 단기·중기 일별 예보, 출처·발표 시각 및 호출별 오류 |
| `tools.nearby` | 검색 위치 유형, 선택·실행 반경, 실제 검색어, 결과 상태, 공개 업체 정보 |
| `tools.calculations[]` | `operation`, `status`, 계산 설명 `answer`, 결과 `values`, 선택적인 `error_code` |
| `tools.runs[]` | 실제 실행한 도구 이름, 상태, 밀리초 단위 소요 시간 |
| `tools.section_order[]` | 수리와 구매처를 함께 요청한 경우 카드 표시 순서. `repair`, `nearby` 사용 |
| `products`, `product_groups`, `product_search_status` | 기존 온라인 구매 후보, 공구·부품 연결과 검색 상태 |
| `product_attempts[]`, `merchant_search_links[]` | 실행한 검색어·판매처·결과 집계와 별도로 제공하는 공식 판매처 검색 페이지 |
| `tools.followup` | 후속 요청의 `action`, 해결 상태 `status`, 선택적으로 확인된 `subject` |
| `repair_result.procedure_status` | `reviewed`는 검토 가이드, `validated`는 검증된 생성 안내, `validation_failed`는 안전한 절차 검증 실패 |
| `repair_result.applicability`, `validation_failure_codes` | 가이드 사용 조건과 실패한 서버 검증의 코드 |
| `repair_result.cause_certainty`, `risk_level`, `difficulty` | 원인 후보의 확실성, 위험도, 작업 난이도를 별도로 표시 |
| `repair_result.service_search`, `parts[].purchase_condition` | 전문가 업체를 찾을 때 사용할 업종어와 별도 부품 구매 조건 |

뉴스의 `published_at`에 실제 발행 시각이 있으면 발행 시각을 표시합니다. `publication_date`는 발행 날짜, `edition_date`는 판본 날짜, `event_date`는 자료가 명시한 사건이나 행사 날짜입니다. `latest_available` 카드에는 각 자료의 실제 날짜를 함께 표시합니다. `evidence_basis`는 `public_article` 공개 본문 발췌, `publisher_metadata` 발행처 공개 요약, `publisher_feed` 공식 RSS 요약, `search_excerpt` 검색 발췌입니다. `source_id`는 `sources[].id`와 일치합니다.

일부 엔진이 실패해도 충분한 기사가 있으면 뉴스의 `search_status`는 `success`입니다. 일부 조회 오류가 있고 검증한 기사가 부족하거나 없으면 `partial`, 오류 없이 확인한 기사가 없으면 `no_results`입니다. 모든 검색 요청이 실패하면 `timeout`, `unavailable`, `error` 중 해당 상태가 옵니다. 자료 부족 안내는 `tools.news.notice` 또는 `display_answer`에서 한 번 표시합니다. 충분한 기사를 확보한 경우 엔진 상세 상태는 권한이 있는 `diagnostics.engine_failures`에 포함됩니다.

`tools.weather.status`가 `partial`이면 확인된 필드를 표시합니다. `unconfigured`는 설정 필요, `location_required`는 위치 확인 필요, `unavailable`은 조회 실패로 표시합니다. `done_reason: "weather_search_summary"`에서는 `sources`의 기상청 검색 발췌와 실제 자료 종류를 표시합니다. `tools.nearby.errors`에 `auth_required`가 오면 등록한 집을 기준으로 검색하려면 로그인해야 한다고 안내합니다.

검토 가이드의 사진은 `images[].origin="reviewed_guide"`로 전달됩니다. 사진 카드 표시는 `images` 배열을 기준으로 하며 `image_search_used`는 SearXNG 이미지 검색 결과에 해당합니다. `repair_result.repair_steps[].image_ids`를 같은 응답의 `images[].id`로 연결합니다. 같은 제조사 원문은 `repair_result.sources`의 링크를 한 번 표시합니다.

텍스트 진단에 `repair_result.clarification`이 오면 현재 질문과 최대 6개 선택지를 표시합니다. 선택 시 전체 이전 사용자 메시지를 순서대로 보존하고 선택 문구를 새 사용자 메시지로 추가합니다. 새 요청의 `clarification_answer`에는 현재 카드의 `id`를 `question_id`로, 방금 선택한 `options[].id`를 `option_id`로 전송합니다. 유형과 조건을 차례로 묻는 경우 매 응답의 새 카드로 이 흐름을 반복합니다. 오래된 카드의 토큰은 이어진 대화의 새 카드에서 사용할 수 없습니다. `photo_requested`에는 전문 A/S 사진 분석으로 이어지는 선택을 제공할 수 있습니다.

조명 증상에서 `cause_certainty: "possible"`은 원인 후보가 있다는 뜻입니다. `risk_level`과 `difficulty`가 `unknown`이면 미확인으로 표시합니다. 확인된 전원 차단·안전한 접근·제조사 허용·위험 징후 없음에 해당하는 교체형 광원에는 `procedure_status: "reviewed"`와 적용 조건이 옵니다. 위험 대응은 `done_reason: "observed_safety"`와 첫 안전 안내로 먼저 도착할 수 있습니다. 안전 문구와 작업 중단 조건은 한 번씩 표시합니다.

### 현재 대화의 후속 요청

메시지의 최근 사용자 요청을 기준으로 상품, 검토 수리 대상, 공개 날씨 지역과 자재 계산 입력을 찾습니다. `tools.followup.status: "clarification_required"`와 `done_reason: "context_required"`가 오면 필요한 대상을 묻는 `answer`를 표시합니다. 사용자가 명시한 새 주제는 새 요청으로 처리합니다. 전등 사진 후속 요청에는 검토 가이드의 같은 `repair_steps[].step_id`를 사용할 수 있습니다.

안전 확인을 마친 검토 조명 가이드를 이어 쓰려면 처음 추가 질문을 요청할 때부터 대화방에서 일관된 UUID를 `conversation_id`로 전달합니다. 가이드 응답의 `repair_context_token`은 다음 요청에 전체 이전 사용자 메시지와 함께 보냅니다. 새 토큰이 오면 그 토큰으로 교체하고, 응답에서 생략되거나 `null`이면 현재 토큰을 제거합니다. 선택지와 검토 가이드 토큰을 인증 계정, 대화 UUID와 이전 사용자 메시지에 묶습니다. 가이드 토큰 발급 후 30분이 지나거나 Core가 재시작되거나 위험 징후가 보고되면 새로 안전을 확인합니다. UI에서는 현재 대화의 메모리에서만 보관합니다. 기존 요청 형식에서도 안전 조건을 다시 확인하면 보류했던 사진 요청을 이어갑니다.

```ts
const request = {
  messages: [...history, { role: 'user', content: '사진도 보여줘' }],
  conversation_id: conversationId,
  repair_context_token: lastResult.repair_context_token ?? undefined,
  stream: true,
}
```

이미지 검색 검증 집계는 `image_search_checks[]`의 `query`, `result_count`, `linked_count`, `status`에 있습니다. `content_verification: "reviewed"`는 내용을 확인한 제조사 예시이며 `"not_checked"`는 단계에 맞는 출처·제목·설명 메타데이터를 확인했다는 뜻입니다. 각 사진을 해당 `repair_steps[].image_ids`로 연결합니다. 제조사 예시 이미지는 사용 중인 설비의 모델이나 규격 판정에 사용하지 않습니다.

### 계정별 대화 기억

두 클라이언트는 인증된 `POST /api/v1/web/chat`을 공통으로 사용할 수 있습니다. Core의 기존 인증된 `POST /api/v1/chat` 요청에도 같은 기억 규칙이 적용됩니다. 방에서 일관된 `conversation_id`를 사용하고, 이전 `user`·`assistant`의 메시지를 `messages`에 순서대로 전달합니다. 마지막 메시지는 현재 사용자 질문입니다. 일반 모델 답변에는 최신 질문을 보존하고 이전 메시지를 모델 컨텍스트와 추정 토큰 한도에 맞춰 최근 대화부터 전달합니다. 수리 조건과 기존 후속 검색에 필요한 메시지 배열은 기존 검증 경로에 전달합니다.

`memory`의 기본값은 `auto`입니다. 서버 기능이 활성화된 경우 확인된 계정 UUID로 Web의 `wm_ai_conversations`와 `wm_ai_conversation_entries`에 동기화된 완료 대화를 조회합니다. 이전 메시지가 없는 같은 방 요청은 저장된 최근 대화를 사용할 수 있습니다. 다른 방은 질문과 의미 있는 검색어가 겹치는 기록만 최대 세 건을 참고합니다. 현재 요청의 메시지가 우선합니다. `memory: "off"`는 그 요청에서 Core의 기억 조회를 생략합니다. 현재 방의 `messages`와 Web의 기록 동기화는 기존 흐름으로 동작합니다.

일반 대화에서 서버 기억은 모델 답변의 참고 텍스트로 사용합니다. 전문 A/S, 수리 안전 판정, 집 소유권, 현재 날씨·날짜 조회는 기존 도구 경로에서 처리합니다. 본인의 표시 이름, 대표동네, 검색 반경을 명시적으로 요청하면 기존 사용자 컨텍스트에서 확인합니다.

이전 상품 검색 조건을 물으면 Core가 사용자 본인의 요청에서 해당 조건을 확인합니다. 판매처가 달라도 같은 상품의 길이가 일치하면 길이를 답합니다. 값이 충돌하면 추가 단서를 요청합니다. 회상 중에는 외부 검색을 실행하지 않습니다. 명시적인 재검색 요청은 확인된 조건을 사용합니다.

상품 회상 진단은 `WM_AI_WEB_TEST_USER_IDS`에 등록한 계정의 JSON 응답 또는 NDJSON 마지막 `done`의 `diagnostics.memory`에서 확인합니다. 서버 터미널과 `--log-dir`로 지정한 폴더의 `core.log`에서는 `product_memory`를 찾습니다. 질문, 답변, 사용자 ID는 기록하지 않습니다.

- `enabled`는 실행 중인 Core의 장기 기억 설정입니다. `status`는 요청 이력 사용(`request_history`), 현재 방(`current_room`), 다른 방(`related_rooms`), 충돌(`ambiguous`), 조회 실패(`rpc_failed`) 등 처리 결과를 나타냅니다.
- `rpc`는 `not_called`, `v2`, `legacy` 중 하나입니다. 기존 `supabase-chat-memory.sql`의 v2 함수가 없을 때만 이전 함수로 조회합니다. 이때 DB 필터 적용 전 건수는 `null`입니다.
- `same_room_candidates`와 `related_candidates`는 DB에서 평가한 건수, `returned`는 반환된 행 수, `product_candidates`는 요청 이력과 저장 기록에서 찾은 상품 후보 수입니다. `excluded`는 단계별 제외 사유와 건수, `error`는 조회 오류 코드입니다.

Web은 기존 브라우저 기록을 가져오고 새 기록을 같은 Supabase 저장소에 동기화합니다. 기억 조회에는 동기화된 과거 기록도 포함됩니다. 모바일은 같은 계정 세션으로 공통 채팅 API를 호출하고, 모바일에서 생성한 기록의 교차 기기 동기화는 Web과 동일한 방·질문·답변 행 계약을 사용합니다. 같은 방을 이어갈 때는 같은 UUID를 보냅니다. [설정과 검증 절차](../README.md#서버-대화-기억)

### 온라인 판매처 후속 검색

`product_search: "auto"`는 상품이나 자재·공구와 함께 찾아 달라는 요청 또는 제품 추천을 받으면 상품 검색을 실행합니다. `구매처`라는 표현 없이 품목과 규격을 전달할 수 있습니다. 일반 상품 정보·설명서·사진 요청은 요청에 맞는 검색 경로를 사용합니다. 교체 방법과 부품을 함께 요청하면 안전 검증을 거친 수리 결과에 관련 상품을 연결합니다.

`쿠팡에서 찾아줘`, `1.5m짜리로 찾아줘`, `더 저렴한 제품은?` 같은 요청은 `messages`에 들어 있는 같은 대화의 최근 사용자 질문에서 품목과 조건을 이어받습니다. 조건만 바꾸는 요청에서는 지정한 판매처, 규격 또는 가격 조건을 바꿉니다. `tools.followup`은 참조 해결 여부를 표시합니다. 이전 품목을 확인할 수 없으면 `done_reason: "context_required"`와 확인 질문을 보냅니다. 판매처나 규격 변경을 위해 새 요청 필드를 추가할 필요 없이 기존 `messages`와 `conversation_id`를 사용합니다.

`products[].merchant_id`는 판매처 식별자입니다. `product_queries`와 `product_attempts[]`는 실제 요청한 검색어와 단계별 결과를 제공합니다. `product_price_order: true`일 때는 검색에서 확인한 가격만 비교에 사용하며 배송비와 옵션별 가격은 판매 페이지에서 확인해야 합니다. `2만 원 이하` 같은 명시적 상한·하한 요청에서는 확인된 표시 가격이 범위에 맞는 상세 후보를 반환합니다. `product_search: "off"`는 채팅의 상품 조회를 생략합니다. 별도로 요청된 웹·이미지 검색 옵션은 기존 필드를 사용합니다.

`product_page`는 상품 카드입니다. `product_url`은 검색 추적 항목을 정리하고 상품·옵션 식별자를 보존한 상세 주소입니다. `listing_number`는 주소에서 확인한 판매처 상품 번호이며 문자를 포함할 수 있습니다. 상세 화면에서 권한 오류, 링크 없음 또는 판매 종료를 확인한 카드는 상품명과 기존 이미지·가격 출처를 담고 `product_url`을 `null`로 반환할 수 있습니다. 가격 비교 결과와 판매처 검색 결과는 기존의 `comparison_page`와 `search_page` 유형을 사용합니다.

상품의 `retrieved_at`은 검색에서 본 시각입니다. `verification_status: "search_result_only"`는 검색에서 확인한 제목, URL과 선택적 메타데이터를 뜻합니다. `"sale_page_verified"`에는 판매 페이지에서 확인한 `metadata_source_url`과 `metadata_checked_at`이 함께 옵니다. `price_basis`의 `search_snippet`은 해당 상세 결과의 가격 표기, `provider_metadata`는 판매 페이지의 공개 가격 메타데이터입니다. 여러 금액이 충돌하거나 다른 옵션의 판매 정보가 가리켜지면 해당 근거의 가격을 생략합니다. `image_url`, `price`, `brand` 또는 `material`이 `null`이면 미확인입니다. 재질과 규격은 원본 제품명이나 공개 상품 메타데이터의 표기입니다.

`product_attempts[]`에는 검색에 사용한 `engines`와 엔진별 원본 건수 `engine_hits`, 상품 필터 적용 전 `indexed_detail_pages`와 적용 후 `detail_pages`, 사유별 `exclusions` 및 `elapsed_ms`가 제공됩니다. 여러 엔진이 같은 URL을 반환하면 해당 결과는 각 엔진의 건수에 포함됩니다. 공개 상세 페이지를 추가로 확인한 경우에는 `product_metadata_checks`에 상태별 건수가 옵니다. 직접 상품 검색에서는 같은 값이 `attempts`, `metadata_checks`, `cached`와 함께 제공됩니다.

#### 상품 구매 링크 상태

| `link_status` | 표시 방법 |
| --- | --- |
| `verified` | Core에서 동일 상품의 상세 페이지를 확인했습니다. `product_url`을 상세 보기로 표시합니다. |
| `search_result_only` | 판매처 상세 주소를 검색 색인에서 찾았습니다. 공식 상품 검색 링크가 있으면 함께 표시합니다. |
| `access_restricted` | Core 서버에서 robots.txt, HTTP 접근 거부·호출 제한 또는 권한 안내 화면을 확인했습니다. 공식 상품 검색을 우선 표시합니다. |
| `removed_or_discontinued` | 판매처의 HTTP 410 또는 판매 종료·상품 삭제 안내가 확인됐습니다. 공식 상품 검색으로 연결합니다. |
| `unverified` | 시간 초과, HTTP 404, 리다이렉트 또는 상품 식별 정보 부족으로 확인이 끝나지 않았습니다. 공식 상품 검색을 우선 표시합니다. |
| `official_search` | 판매처 공식 상품 검색 페이지입니다. `merchant_search_links[]`로 전달됩니다. |

`link_evidence.scope`는 `core_server`입니다. `http_status`는 상세 요청에서 직접 받은 상태이며 `robots_http_status`는 robots.txt 응답에 해당합니다. `reason`의 `host_backoff`는 호스트의 앞선 거부를 따라 추가 호출을 건너뛴 경우입니다. `page_access_denied`와 `http_status=200`이 함께 오면 권한 안내 화면이 HTTP 200으로 응답한 경우입니다. `page_identity_unconfirmed`는 해당 상세 URL의 상품 또는 선택 옵션을 페이지에서 확인하지 못한 경우입니다. `checked_at`은 Core 관측 시각입니다. 구매 안내에는 Core의 조회가 제한된 판매처의 이름이 포함됩니다. 브라우저에서 공식 검색 또는 상세 링크가 열리는지는 판매처와 접속 환경의 정책에 따릅니다.

카드의 `fallback_search_url`에는 해당 상품명으로 검색하는 공식 판매처 주소가 옵니다. 카드 안에서 판매처명과 함께 표시하고 `product_url`이 있을 때만 상세 보기 동작을 제공하면 됩니다. `source_url`은 검색 근거이며 상세 보기에는 `product_url`을 사용합니다. `merchant_search_links[]`에도 기존 화면과 호환되는 공식 검색 링크가 있으며, `product_id`가 카드의 `id`와 일치할 때 `product_title`을 링크 이름에 표시할 수 있습니다. 상품 카드 아래에 같은 링크를 보여주는 화면은 URL로 중복을 제거합니다. 링크 상태와 가격·이미지 출처는 독립 필드로 표시합니다.

#### 상품 이미지

상품 카드에는 기존 `image_url`을 사용합니다. 이미지가 있는 경우 `image_evidence.source_url`은 근거 페이지이며, `match_basis`는 판매 페이지 메타데이터(`product_page_metadata`), 상품 검색 색인(`indexed_listing`), 동일 상품 상세 URL(`same_product_url`), 동일 판매처 상품 번호(`same_listing_id`), 제조사와 모델 일치(`official_brand_model`)를 구분합니다. Core가 HTTPS 응답을 받아 이미지 파일까지 확인한 경우 `image_evidence.checked_at`을 채웁니다. `null`이면 판매 페이지 또는 검색 색인에서 주소만 확인한 상태입니다.

| `image_status` | 이미지 근거 |
| --- | --- |
| `merchant_official` | 판매처 상품 페이지의 공개 이미지 |
| `manufacturer_official` | 제조사 상품 페이지의 공개 이미지 또는 제조사·모델·규격을 대조한 이미지 |
| `matched_search` | 검색 결과에서 동일 상품으로 확인한 이미지 |
| `reference` | 참고 전용 예약 값. 참고 이미지는 상품 카드의 `image_url`과 분리합니다. |
| `unverified` | 이미지 미확인. `image_url`은 `null`입니다. |

상품 이미지 보완은 기존 SearXNG 이미지 검색이 활성화된 환경에서 동작합니다. 상품명과 확인된 브랜드·재질·규격을 검색어로 쓰고 상품 번호와 옵션은 후보를 대조할 때 사용합니다. 인스턴스의 설정에서 활성화된 이미지 엔진을 사용하고, 설정을 확인할 수 없을 때는 인스턴스의 기본 이미지 카테고리로 요청합니다. 같은 판매처의 공식 상세 주소 형식이 서로 다르더라도 상품 번호를 비교합니다. 보완 사진은 동일 상품 근거를 갖추고 공개 이미지 파일을 정상적으로 디코딩한 경우에만 `image_url`에 연결합니다.

`PRODUCT_IMAGE_SEARCH_ENABLED`로 제어하고 `PRODUCT_IMAGE_MAX_QUERIES`로 상품 검색어당 최대 횟수를 설정합니다. 기본값은 5회이며 상품 하나에는 최대 한 번 요청합니다. 기존 이미지가 있거나 채팅에서 `image_search: "off"`를 지정하면 보완을 건너뜁니다. 검색과 이미지 파일 확인은 기존 상품 검색 시간 예산 안에서 진행합니다.

직접 상품 API의 `image_checks`와 채팅의 `product_image_checks`에는 요청을 시작한 횟수(`queries`), 채운 상품 수(`filled`), 캐시 사용(`cached`), 동일 상품 근거 부족(`no_product_match`), 제한과 조회 오류, 보완 소요 시간(`elapsed_ms`)이 포함될 수 있습니다. 여러 상품 검색어를 동시에 실행하면 `elapsed_ms`는 각 보완의 합계입니다. 전체 상품 응답이 캐시된 경우 집계는 최초 조회를 나타냅니다.

### 단기·중기 날씨 표시

`tools.weather.daily_forecasts[]`를 `date` 순으로 표시합니다. `requested_start_date`와 `requested_end_date`는 한국 표준시로 해석한 요청 범위입니다. `requested_forecast_at`은 구체적인 시각을 물었을 때만 전달됩니다. `missing_dates`는 요청 범위 중 예보를 확보하지 못한 날짜입니다. 공개 API의 최대 조회 범위 바깥까지 요청하면 `issues`의 `kma_date_out_of_range`도 확인합니다.

| 필드 | 표시 방법 |
| --- | --- |
| `location_source` | `selected_region` 지정 지역, `current` 동의한 현재 위치, `home` 본인 집, `representative_region` 대표동네, `work_site` 선택한 작업 현장. 결과 카드에는 `area`의 공개 지역명 또는 위치 유형만 사용합니다. |
| `observation` | 실제 관측 `observed_at`, `temperature_c`, `humidity_percent`, `wind_speed_mps`, `precipitation`, `precipitation_mm_1h`와 `source`. 예보 시각과 별도로 표시합니다. |
| `daily_forecasts[].date`, `weekday` | 날짜와 한국어 요일입니다. |
| `daily_forecasts[].minimum_c`, `maximum_c` | 날짜별 최저·최고 예보. 각 값의 발표 시각, 기온 지점 및 출처는 `minimum_source`, `maximum_source`에 있습니다. |
| `daily_forecasts[].precipitation_probability_percent` | 단위는 %. `precipitation_probability_basis`가 `day`이면 하루 값, `period_max`이면 오전·오후 중 최고값, `hourly_max`이면 반환된 시간대 중 최고값입니다. |
| `daily_forecasts[].hourly[]` | 초단기·단기의 실제 예보 시각 `valid_at`, 기온, 하늘상태, 강수 형태·확률, 선택적 강수량 또는 강도와 `source`. 단기 마지막 연장일은 3시간 간격입니다. |
| `daily_forecasts[].periods[]` | 중기의 `am`·`pm` 또는 `day` 단위 날씨와 강수 확률. `period_source`의 광역구역과 발표 시각을 함께 표시합니다. |
| `daily_forecasts[].hourly_periods[]` | 반환된 단기 시간대에서 구성한 오전·오후 요약. 원본 `hourly`에서 정확한 시각과 출처를 확인합니다. |
| `outlook` | 중기 전망의 지역 문구와 공식 출처. 날짜별 관측·예보 카드와 함께 표시할 수 있습니다. |
| `issues[]` | `code`, `endpoint`, 선택적인 `category`, `http_status`, `provider_code`. 예를 들어 `kma_credentials`의 `20`은 `access_denied`, `30`은 `invalid_key`입니다. `kma_quota`, `kma_no_data`, `kma_timeout`, `kma_unavailable`도 구분할 수 있습니다. |

`source`에는 `service`, `issued_at` (KST 오프셋 포함), `url`, 선택적인 `area`가 있습니다. 기온 지점과 강수 구역이 다를 수 있으므로 해당 출처의 지역명을 그대로 사용합니다. 시간대가 없는 중기예보는 오전·오후 또는 하루 카드로 표시합니다. 누락값은 `null`이며 0°C와 0%는 실제 값입니다. `kma_hour_unavailable`에서는 대체로 표시된 데이터의 실제 시간대를 기준으로 안내합니다.

기존 `forecast_date`, `forecasts`, `minimum_c`, `maximum_c`, `forecast_issued_at`, `temperature_range_issued_at`, `source_url`, `errors`도 유지합니다. 기존 카드에는 요청 첫날의 호환 필드가 표시됩니다. 날짜 범위 전체를 카드로 표시하려면 `daily_forecasts`가 들어온 경우 해당 배열을 사용하고, 이전 Core에는 기존 필드를 사용합니다. 인증 키는 서버의 `KMA_SERVICE_KEY` 설정에서 관리합니다.

지연으로 이전 발표분을 보여줄 때는 `kma_previous_issuance`와 각 값의 실제 `source.issued_at`을 사용합니다. 공개 REST의 현행 18시 발표는 발표일 기준 5~10일 후 필드를 제공하므로 중기 일별 배열에서 그 범위 밖의 값을 확장하지 않습니다. [기상청 중기 활용가이드](https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_000000007776938&fileDetailSn=1)

### 채팅 진단 표시

`diagnostics`는 Supabase 인증을 완료한 계정이 `WM_AI_WEB_TEST_USER_IDS`에 포함된 경우 JSON과 NDJSON `done`에 나타납니다. 전체 사용자 모드에서도 상세 진단은 같은 UUID 목록으로 제어합니다. `elapsed_ms`는 Core 처리 시간, `model_calls`와 `model_elapsed_ms`는 실제 Ollama 호출 수와 소요 시간입니다. `input_tokens`와 `output_tokens`는 Ollama가 수치를 반환한 호출의 합계입니다. `num_ctx`, `num_predict`는 마지막 호출의 한도, `model_done_reason`은 Ollama가 반환한 종료 사유입니다. 모델 미호출이나 중간 취소로 수치를 얻지 못하면 해당 값은 `null`입니다.

`tools`는 도구별 상태와 시간, `news_articles`는 반환 기사 수, `engine_failures`는 엔진별 분류와 확인 가능한 HTTP 상태, `weather_issues`와 `weather_cache`는 기상청 오류와 캐시 통계입니다. `completion_status`와 `done_reason`은 Core의 채팅 공통 필드입니다. 인증과 사용량 제한 등 HTTP 오류 및 NDJSON `error`는 기존 형식을 사용합니다.

### 계산과 미완료 응답 표시

단독 계산은 JSON 또는 NDJSON의 `done`으로 `done_reason: "calculation"`을 반환합니다. 복합 질문에서는 `answer`와 `tools.calculations`가 함께 전달됩니다. 카드의 계산값은 `values`에서 읽습니다. 소수 결과는 자릿수를 보존하는 문자열이고 일수와 자재 개수는 정수입니다. `invalid`, `limit_exceeded`에서는 오류 설명을 표시합니다.

`material_quantity`의 `total`, `coverage_per_piece`, `coverage_unit`은 시공량과 자재 기준량입니다. 박스 계산에서는 `piece_quantity`, `piece_unit`, `pieces_per_box`, `box_quantity`를 함께 사용할 수 있습니다. 상자나 자재 자체의 요청 결과는 `quantity`와 `unit`을 기준으로 표시합니다. 페인트는 `coats`와 선택적인 `required_litres`, `can_litres`를 제공합니다.

`completion_status: "incomplete"`에는 기존 `answer`와 중단 안내가 포함됩니다. `done_reason`은 반복 중단이면 `repetition`, 모델 출력 한도이면 `length`입니다. `done`은 NDJSON의 종료 이벤트이므로 화면에서 정상 완료 여부를 정할 때 `completion_status`를 사용합니다. 미완료 본문은 `부분 응답`으로 표시하고 다음 질문의 대화 이력을 조립할 때 제외합니다. 이전 서버의 응답에서 `completion_status`를 받지 못하면 기존 종료 처리를 적용할 수 있습니다.

### 일반 채팅의 주변 검색

사용자가 선택한 집이 있으면 `home_id`를 전달합니다. `우리 집` 요청에서 집을 선택하지 않았다면 Core가 본인 소유의 기본 집을 조회합니다. 질문에 명시한 지역이 가장 우선하며, `내 주변` 요청은 사용자가 동의한 `current` 좌표를 사용합니다. 현재 위치가 없으면 지역 또는 위치를 다시 선택하도록 안내합니다.

반경은 명시적인 채팅 `nearby_radius_m` 또는 검색 요청 `radius_m`, 선택 위치의 `location.radius_m`, 접근 가능한 본인 계정의 저장 반경, 서버 기본값 순으로 사용합니다. 값은 미터입니다. `radius_source`는 각각 `request`, `location`, `account`, `default`입니다. 설정값은 `requested_radius_m`, 카카오에 보낸 값은 `radius_m`입니다. 카카오 한도는 20,000m이며, 한도를 적용했으면 두 값이 달라집니다. [카카오 로컬 키워드 검색](https://developers.kakao.com/docs/ko/local/dev-guide)

업체 카드만 갱신할 때는 인증된 `POST /api/v1/web/search/nearby`를 사용할 수 있습니다. `scope`는 `home`, `current`, `area` 중 하나이며 질문에서 기준을 선택할 수 있으면 생략할 수 있습니다.

```json
{
  "query": "샤워기 호스 판매점",
  "scope": "area",
  "location": {"source": "selected_region", "address": "부산 기장읍"},
  "radius_m": 3000
}
```

응답 `places[]`에 `name`, `category`, `distance_m`, `address`, `phone`, `latitude`, `longitude`, `place_url`이 들어갑니다. `distance_m`은 직선거리입니다. `store_type`은 검색 상품에 맞춰 분류된 판매점 종류이고 `category`와 `category_group_code`는 카카오 정보입니다. 상품 구매처에는 `product_availability: "unverified"`가 있습니다. Core가 여러 업종을 고르게 배치하므로 화면은 응답 배열 순서를 유지합니다. `phone`과 `place_url`은 제공된 공개 정보가 있을 때 표시합니다. `location_required`, `unconfigured`, `no_results`, `partial`, `unavailable`로 위치, 서버 설정, 후보 수, 일부 호출 실패, 제공자 연결 상태를 확인할 수 있습니다.

`kind`는 `product_store` 구매 가능성이 있는 판매점, `retail` 업종 검색, `repair_service` 수리업체입니다. 구매 여부와 재고 확인 안내는 `notice`에 있습니다. `radius_expansion_suggested`를 받으면 사용자가 반경을 다시 선택할 수 있게 안내합니다. 기존 요청의 반경은 검색어를 추가하는 동안에도 유지됩니다.

상품 구매처의 `trade_basis`는 검토한 업종표를 사용하면 `catalog`, 새 품목의 업종을 모델이 분류하면 `model_classified`입니다. 반환하는 모든 업체는 카카오 결과입니다. 주변 구매처만 요청하면 `products`가 비어 있고, 온라인과 오프라인을 함께 요청하면 `products`와 `tools.nearby`를 각각 표시합니다. 상품 카드의 `price`가 `null`이면 판매처에서 확인하도록 표시합니다. 수리 부품의 `purchase_condition`이 있으면 호스에 패킹이 포함됐는지처럼 해당 조건을 부품명과 함께 표시합니다.

Core는 집의 좌표를 본인 JWT와 RLS가 적용된 `user_homes` 조회에서 가져옵니다. 결과에는 공개 업체의 주소와 좌표가 들어갑니다. `/api/v1/web/as/nearby`는 완료된 본인 분석과 그 분석의 집을 검증하는 기존 Market 경로를 사용합니다.

### 전문 분석 응답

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
