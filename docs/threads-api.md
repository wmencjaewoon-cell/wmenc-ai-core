# WM AI Threads 관리 API

모든 경로는 `/api/v1/web/threads` 기준이다. Render Web은 기존 동일 출처 프록시를 통해 호출한다. 요청에는 `Authorization: Bearer <Supabase access token>`과 JSON 본문이 있을 때 `Content-Type: application/json`을 보낸다. Meta 토큰, 앱 시크릿, DB 접속 정보, 회사 계정 ID를 브라우저에서 지정하지 않는다.

Core는 기존 Web 인증 및 사용자별 요청 제한을 통과한 계정에 한해 서버에 연결된 Threads 계정의 멤버십을 확인한다. Web 전체 계정 허용, Market 관리자, 기존 테스트 계정은 Threads 관리자 권한을 부여하지 않는다. 조회 없이 메뉴를 노출하지 말고 로그인 후 `GET /me`의 200 응답과 역할로 표시한다. 인증 응답은 저장하거나 CDN에서 캐시하지 않는다.

## 계약

- 역할은 viewer, reviewer, admin, owner 순으로 상위 역할이 하위 기능을 포함한다. 소유자는 SQL로만 지정한다.
- 내부 식별자는 UUID 문자열이다. Meta 식별자와 account_id는 숫자로만 구성된 문자열이다. JavaScript Number로 변환하지 않는다.
- 시각은 ISO 8601 오프셋 포함 문자열, 일일 한도는 Asia/Seoul 자정 기준이다. 삭제는 성공 시 `{"deleted":true}`를 반환한다.
- 응답 예시는 가상 데이터다. 목록에 반환되는 본문, 작성자, 모델 생성 문장은 일반 텍스트로 표시하고 HTML로 실행하지 않는다. 링크는 검증된 Threads HTTPS 주소만 열고 외부 탭에는 noopener와 noreferrer를 적용한다.
- 기본 성공은 HTTP 200이다. 201은 생성, 202는 대기열 접수다. 이 API는 JSON으로 처리한다. 기존 채팅 스트리밍과 별개다.
- Web은 대기 중인 작업을 5~15초 간격으로 조회한다. 429에는 Retry-After를 우선하고 탭이 숨겨지면 조회를 중지한다.

## 계정 및 멤버

| 메서드와 경로 | 최소 역할 | 요청 및 결과 |
|---|---|---|
| GET /me | viewer | `{"role":"owner","account_id":"42"}` |
| GET /account | viewer | Account |
| POST /account/verify | owner | 기존 Windows 토큰 파일 연결 또는 검증, Account |
| POST /account/connect | owner | `{"authorization_url":"https://threads.com/oauth/authorize?..."}` |
| GET /oauth/callback?state=…&code=… | 일회용 state | Meta 브라우저 복귀 전용, text/plain |
| POST /account/complete | owner | OAuth 시작자와 현재 관리자를 비교한 뒤 서버에서 토큰 교환, Account |
| POST /account/refresh | owner | 유효한 장기 토큰 갱신, Account |
| POST /account/disconnect | owner | 자동화 중지 및 대기 작업 취소, Account |
| GET /members | owner | `[{"user_id":"00000000-0000-4000-8000-000000000001","role":"owner"}]` |
| POST /members | owner | user_id UUID와 role, 201 |
| PATCH /members/{user_id} | owner | `{"role":"reviewer"}`, 새 멤버 정보 |
| DELETE /members/{user_id} | owner | owner 외 멤버 제거 |

기존 토큰이 있으면 verify부터 실행한다. OAuth는 관리자가 connect로 받은 URL을 새 탭에서 열고 승인 후 원래 탭으로 돌아와 complete를 실행한다. 복귀 경로만 JWT가 필요 없다. 5분 이내에 같은 관리자가 완료해야 한다. 재시작, 두 번째 연결 시작, 만료 시 처음부터 다시 진행한다. 프록시와 분석 도구에서 OAuth 쿼리 기록을 금지한다. disconnect는 서버 내부 연결을 끊으며 원본 파일 삭제와 Meta 앱 권한 철회는 별도 운영 절차다.

Account 예시

```json
{
  "id":"42","username":"example","connection_status":"connected",
  "scopes":["threads_basic","threads_keyword_search"],
  "expires_at":"2027-01-15T00:00:00+00:00","verified_at":"2026-12-22T00:00:00+00:00",
  "last_error":null,"created_at":"2026-12-22T00:00:00+00:00","runtime_role":"wm_threads_runtime"
}
```

connection_status는 disconnected, connected, expiring, expired, permission_missing 중 하나다. username, expires_at, verified_at, last_error는 null일 수 있다. 마지막 검증 시점 기준으로 표시하고 만료 시각도 확인한다. 권한 목록과 실사용 승인 범위는 별도로 점검한다.

## 검색과 자동화

| 메서드와 경로 | 최소 역할 | 요청 및 결과 |
|---|---|---|
| GET /keywords | viewer | Keyword 배열 |
| POST /keywords | admin | `{"keyword":"주방 리모델링"}`, 201 Keyword |
| PATCH /keywords/{id} | admin | keyword 또는 enabled(boolean), Keyword |
| DELETE /keywords/{id} | admin | 이후 순환 검색에서 제외 |
| POST /search | admin | `{"keyword":"인테리어"}`, 202 JobAccepted |
| GET /settings | viewer | Settings |
| PATCH /settings | admin | 아래 편집 가능한 필드 중 하나 이상, Settings |
| GET /automation/status | viewer | Settings 및 상태, 서버 스위치 |
| POST /automation/start | admin | 연결과 활성 키워드 확인 후 시작, 상태 |
| POST /automation/stop | admin | 예약 자동 작업 중지, 상태 |
| POST /automation/run | admin | 다음 활성 키워드 한 번 수동 실행, 202 JobAccepted |

Keyword는 id, account_id, keyword(1~80자), enabled, created_at, last_searched_at(시각 또는 null)이다. 주기마다 마지막 검색이 가장 오래된 활성 키워드 하나를 처리한다. 이미 접수된 키워드 작업은 이름 변경으로 취소되지 않는다. 수동 검색과 수동 분석은 완전자동 모드에서도 자동으로 게시하지 않는다.

Settings 수정 예시와 초기값

```json
{
  "mode":"semi_auto",
  "search_interval_minutes":60,
  "search_limit":10,
  "max_analyses_per_run":3,
  "daily_analysis_limit":30,
  "daily_publish_limit":3
}
```

| 필드 | 허용 값 |
|---|---|
| mode | semi_auto 또는 auto |
| search_interval_minutes | 정수 15~1440 |
| search_limit | 정수 1~50 |
| max_analyses_per_run | 정수 1~20 |
| daily_analysis_limit | 정수 0~500 |
| daily_publish_limit | 정수 0~100 |

읽기 전용 필드는 account_id, automation_enabled(boolean), generation(정수), active_prompt_id(UUID 또는 null), next_run_at(시각 또는 null), paused_reason(코드 또는 null)이다. 상태 API에는 status(stopped, running, paused, error), worker_enabled, publish_enabled, auto_publish_enabled(boolean), last_error(코드 또는 null)도 있다.

모드 전환 또는 프롬프트 활성화 시 기존 예약 작업을 무효화하고 일시 정지한다. 설정을 확인한 뒤 다시 start한다. stop은 수동 작업을 취소하지 않는다. 이미 Meta로 전송한 요청은 취소할 수 없다. 분석 한도는 초안 재생성, 프롬프트 미리보기와 실패한 분석 시도도 포함한다. 게시 한도는 Meta로 전송하기 직전에 차감하며 응답 유실 때도 유지한다.

## 분석과 검토

| 메서드와 경로 | 최소 역할 | 요청 및 결과 |
|---|---|---|
| POST /posts/{id}/analyze | reviewer | 미분석 게시글만 허용, 202 JobAccepted |
| PATCH /drafts/{id} | reviewer | `{"body":"우명건축입니다. 주방 동선을 먼저 살펴보세요."}`, 신규 Draft |
| POST /drafts/{id}/regenerate | reviewer | 기존 승인 취소 후 AI 재분석, 202 JobAccepted |
| POST /drafts/{id}/approve | reviewer | 검증 후 승인, Draft |
| POST /drafts/{id}/reject | reviewer | 거절, Draft |
| POST /drafts/{id}/publish | admin | 승인된 최신 버전만 접수, 202 JobAccepted |
| POST /jobs/{id}/retry | admin | 실패한 검색·분석 작업만 별도 접수, 202 JobAccepted |
| POST /jobs/{id}/reconcile | admin | 불명확한 게시 결과를 조회, `{"status":"published"}` 또는 error, expired |
| POST /prompts | admin | instructions(1~600자), tone(1~100자), 201 Prompt |
| POST /prompts/{id}/activate | admin | 선택한 추가 지침 적용, Settings |
| POST /prompts/test | admin | instructions, tone, text(1~1600자)로 미리보기 |

JobAccepted 예시

```json
{"job_id":"00000000-0000-4000-8000-000000000001","status":"queued","job_type":"analyze"}
```

미리보기 요청과 응답 예시

```json
{"instructions":"확인된 조건만 간단히 설명","tone":"정중한 존댓말","text":"주방 리모델링 업체 추천 부탁드립니다."}
```

```json
{
  "analysis":{
    "summary":"주방 리모델링 업체 추천 요청",
    "facts":["주방"],"missing_info":["공사 범위"],
    "decision":"candidate","reason":"업체 추천을 직접 요청함",
    "comment":"우명건축입니다. 주방 수납과 이동 동선을 먼저 정리해 보세요."
  },
  "elapsed_ms":4200,"published":false
}
```

review는 빈 초안이라도 검토함에 포함된다. skip은 초안을 생성하지 않는다. 승인과 게시는 독립 작업이다. 수정하면 revision이 증가하고 id도 바뀌므로 이후에는 응답의 새 id를 사용한다. 이전 승인 상태는 이어지지 않는다. 게시 실패나 재생성 이후에는 최신 초안을 다시 조회한다. uncertain은 게시 버튼과 재시도를 모두 비활성화한다.

## 이력 및 통계

viewer 이상이 GET으로 조회한다. 목록은 `?limit=20&offset=0`이며 limit은 1~100, offset은 0~100000이다. 반환 예시는 `{"items":[],"next_offset":null}`이다. 다음 페이지가 있으면 next_offset은 정수다. 공통 id는 UUID, account_id는 문자열, created_at은 시각이다. 분석과 초안은 post_id로 연결한다.

| 목록 | 주요 필드 및 타입 |
|---|---|
| /posts | remote_id, author, body 문자열, permalink 및 posted_at nullable, keywords 문자열 배열, retention_until 시각 |
| /analyses | post_id, decision(candidate, review, skip), summary, reason, model, prompt_version 문자열, facts와 missing_info 문자열 배열, input_tokens와 output_tokens 및 elapsed_ms 정수 또는 null |
| /drafts | post_id, analysis_id, revision 정수, body 문자열, status(unreviewed, approved, rejected, superseded, queued, published, uncertain), approved_by 및 approved_at nullable |
| /publications | id는 게시 작업 ID, post_id, draft_id, status(reserved, creating, publishing, published, failed, uncertain), container_id, reply_id, permalink, error_code, published_at nullable |
| /jobs | kind(search, analyze, regenerate, publish), status(queued, running, completed, failed, cancelled, uncertain), attempts 정수, due_at 시각, post_id, draft_id, keyword, actor, generation, error_code, finished_at nullable |
| /runs | keyword 문자열, found, inserted, queued 정수 |
| /prompts | instructions, tone 문자열, created_by UUID |
| /logs | event 문자열, actor와 target UUID 또는 null, code 문자열 또는 null |

posts, analyses, drafts, publications, jobs는 GET /{목록}/{id}로 단건 조회도 가능하다. 게시 성공 후에도 Meta가 제공하지 않은 링크나 ID는 null이다. 삭제 기한이 지난 원문과 댓글은 빈 문자열로 표시될 수 있다.

GET /dashboard는 한국 시간 오늘, GET /statistics?days=7은 오늘 포함 1~365일이다. 두 응답 모두 account와 settings를 포함한다. review_pending, pending, uncertain은 현재 누적 잔량이다. searched는 필터를 통과한 검색 결과 수, discovered는 신규 등록 수다.

```json
{
  "days":1,
  "statistics":{"searched":12,"discovered":8,"analyzed":3,"candidates":1,"published":0,"failed":0,"review_pending":2,"uncertain":0,"pending":0},
  "usage_today":{"analyses":3,"publications":0},
  "account":{"id":"42","connection_status":"connected"},
  "settings":{"mode":"semi_auto","automation_enabled":true}
}
```

위 예시의 account와 settings는 일부 필드만 표시했다. 통계는 Core의 작업 이력 기준이다.

## 오류 처리

```json
{"error":{"code":"threads_access_denied","message":"Threads 관리 권한이 없습니다."}}
```

| HTTP | 대표 코드와 조치 |
|---|---|
| 400 | threads_oauth_invalid, 계정 승인 다시 시작 |
| 401 | auth_required, invalid_token 등 기존 Web 로그인 처리 |
| 403 | threads_access_denied, threads_publish_disabled, threads_account_mismatch, 관련 메뉴·동작 차단 |
| 404 | threads_disabled, threads_not_found, web_test_disabled |
| 409 | threads_conflict, threads_revision_conflict, threads_approval_required, threads_already_analyzed, threads_publish_uncertain, threads_no_keywords, threads_disconnected, threads_retry_forbidden |
| 422 | threads_policy_rejected, threads_reference, 요청 검증 실패 시 기존 detail 배열 |
| 429 | web_rate_limited, web_user_busy, chat_busy, threads_daily_limit, threads_queue_full |
| 502 | threads_invalid_response, threads_analysis_invalid |
| 503 | threads_worker_disabled, threads_db_unavailable, threads_db_scope, threads_token_invalid, threads_token_expired, threads_permission_missing, threads_rate_limited, threads_unavailable |
| 504 | threads_timeout |

202 이후의 실패는 작업의 error_code로 확인한다. 게시 요청을 프록시나 클라이언트에서 자동 재전송하지 않는다. 네트워크가 끊기면 먼저 /jobs와 /publications를 확인한다.
