# WM AI Core

우명건축의 AI API입니다. FastAPI는 `127.0.0.1:8100`에서 실행되고, Windows Ollama로 대화와 전문 A/S 분석을 처리합니다. 웹·이미지·온라인 상품 검색은 SearXNG를 사용합니다.

## 실행 방법

Python 3.11 이상이 필요합니다. 프로젝트 루트에서 다음 명령을 실행하세요.

### macOS

프로젝트 루트에 패키지를 설치한 `.venv`와 `.env`가 이미 있으면 현재 터미널에서 다음 한 줄로 실행하세요.

```
.venv/bin/python -m app
```

처음 설치할 때는 아래 명령을 순서대로 실행하세요.

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
.venv/bin/python -m app
```

### Windows PowerShell

Windows 운영 배포, 자동 실행, HTTPS·Supabase 점검과 복구 명령은 [Windows 운영 가이드](docs/windows-operations.md)를 참고합니다.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m app --port 8100
```

FastAPI와 Ollama, SearXNG를 같은 Windows 컴퓨터에서 실행할 때는 `.env`의 `OLLAMA_BASE_URL`을 `http://127.0.0.1:11434`, `SEARXNG_BASE_URL`을 `http://127.0.0.1:8888`로 설정할 수 있습니다. 영상 분석을 실행하는 Core 호스트의 `PATH`에는 `ffmpeg`와 `ffprobe`가 필요합니다. API 명세와 테스트 화면은 [로컬 Swagger UI](http://127.0.0.1:8100/docs)에서 확인하세요.

기존 A/S 서버와 함께 실행할 때는 환경변수 비교와 HTTPS·콜백 사전 점검이 포함된 [Windows A/S 전환 절차](docs/windows-as-cutover.md)를 사용하세요.

## 환경 설정

프로세스 환경변수를 `.env`보다 우선 적용합니다. `.env`를 수정한 뒤 API 서버를 재시작하세요.

| 설정 | `.env.example` 값 | 설명 |
| --- | --- | --- |
| `WM_AI_TIMEZONE` | `Asia/Seoul` | 응답과 최신 검색의 날짜 기준에 사용할 IANA 시간대 |
| `OLLAMA_BASE_URL` | `http://192.168.0.198:11434` | Ollama 기본 주소. 설정을 생략하면 `http://127.0.0.1:11434`를 사용합니다. |
| `OLLAMA_MODEL` | `qwen3-vl:8b-instruct` | 대화 모델 이름. 모델을 바꾸려면 Ollama에 설치된 대화 모델 태그를 지정합니다. |
| `OLLAMA_CONNECT_TIMEOUT_SECONDS` | `5` | Ollama 연결 제한 시간(초) |
| `OLLAMA_METADATA_TIMEOUT_SECONDS` | `5` | Ollama 상태 및 모델 목록 조회 제한 시간(초) |
| `OLLAMA_CHAT_TIMEOUT_SECONDS` | `180` | 모델 로딩과 생성을 포함한 대화 제한 시간(초) |
| `WM_AI_MAX_CONCURRENT_CHATS` | `1` | FastAPI 프로세스당 대화·A/S를 합친 동시 생성 수 |
| `WM_AI_CHAT_MAX_TOKENS` | `2048` | 일반 채팅의 출력 토큰 상한. 질문 유형에 따라 더 짧은 한도 적용 |
| `WM_AI_CHAT_LONG_MAX_TOKENS` | `3072` | 코드·표·상세 설명 요청의 출력 토큰 상한 |
| `WM_AI_CHAT_REPEAT_PENALTY` | `1.12` | 일반 채팅의 Ollama 반복 억제 설정 |
| `OLLAMA_NUM_CTX` | `4096` | 공통 Ollama 컨텍스트 기준값(토큰) |
| `SEARXNG_BASE_URL` | `http://192.168.0.198:8888` | SearXNG 기본 주소. 설정이 없으면 웹·이미지 검색을 비활성화합니다. |
| `SEARXNG_LANGUAGE` | `ko-KR` | SearXNG 검색 언어 |
| `SEARXNG_TIMEOUT` | `20` | SearXNG 검색 제한 시간(초) |
| `SEARXNG_MAX_RESULTS` | `5` | 일반 검색 API와 채팅의 최대 출처 수. 뉴스 기본 목표는 최소 7건, 최대 10건 |
| `WEB_SEARCH_ENABLED` | `true` | 검색 API 및 채팅의 웹 검색 활성화 |
| `WM_AI_CONSTRUCTION_NEWS_OFFICIAL_FALLBACK` | `true` | 건축 관련 검색의 확인된 기사가 부족할 때 국토교통부 공개 자료 조회 |
| `KMA_SERVICE_KEY` | 빈 값 | 공공데이터포털 기상청 단기·중기예보 조회서비스의 일반 인증키 |
| `KAKAO_REST_API_KEY` | 빈 값 | 카카오 로컬 키워드 검색과 공개 지역 좌표 조회에 사용할 서버 키 |
| `WM_AI_PROVIDER_TIMEOUT_SECONDS` | `5` | 기상청·카카오의 개별 요청 제한 시간(초). 외부 뉴스 페이지는 최대 4초 |
| `WM_AI_NEARBY_RADIUS_M` | `3000` | 채팅 주변 검색의 기본 반경(미터) |
| `IMAGE_SEARCH_ENABLED` | `true` | 검색 API 및 채팅의 이미지 검색 활성화 |
| `IMAGE_SEARCH_MAX_RESULTS` | `5` | 이미지 검색어 하나당 기본 반환 개수 |
| `IMAGE_SEARCH_MAX_TOTAL` | `10` | 채팅 응답당 전체 이미지 상한과 직접 검색의 `limit` 상한 |
| `IMAGE_SEARCH_MAX_QUERIES` | `3` | 채팅 요청당 이미지 검색어 수 상한 |
| `IMAGE_SEARCH_TIMEOUT` | `15` | 이미지 검색어 하나당 대기 및 검색 제한 시간(초) |
| `SUPABASE_ENABLED` | `false` | 선택 사항인 Supabase 사용자 인증과 본인 컨텍스트 조회 |
| `SUPABASE_URL` | 빈 값 | 인테리어마켓의 Supabase 프로젝트 기본 HTTPS 주소 |
| `SUPABASE_PUBLISHABLE_KEY` | 빈 값 | 프로젝트 공개 키. 설정된 경우 우선 사용합니다. |
| `SUPABASE_ANON_KEY` | 빈 값 | publishable key가 비어 있을 때 사용하는 기존 `anon` 키 |
| `SUPABASE_TIMEOUT` | `10` | Auth 및 각 Data API 요청의 제한 시간(초) |
| `AI_BACKEND_SECRET` | 빈 값 | 인테리어마켓 `AS_AI_BACKEND_SECRET`과 일치하는 서버 간 비밀값 |
| `AS_AI_CALLBACK_URL` | 빈 값 | 같은 Supabase 프로젝트의 `/functions/v1/complete-as-ai-analysis` HTTPS 주소 |
| `AS_AI_CALLBACK_SECRET` | 빈 값 | 완료 Edge Function에서 사용하는 콜백 비밀값 |
| `AS_AI_MAX_PENDING_JOBS` | `2` | 다운로드, 대기, 생성과 콜백을 포함한 동시 비동기 작업 수 |

RTX 5060 Ti 8GB 환경은 Core 프로세스 1개, 동시 생성 1건을 기준으로 합니다. 생성 슬롯이 사용 중이면 일반 채팅은 기존처럼 `429`를 반환하고, 이미 접수된 마켓 분석은 제한된 시간 동안 슬롯을 기다립니다. 시각 입력이 2~4개면 최소 8,192토큰, 5~6개면 12,288토큰, 7~8개면 16,384토큰을 사용합니다. 생성 제한은 Core 프로세스 안에서 공유합니다. 기존 워커를 같은 Ollama에 연결한 상태에서 병행 검증할 때는 동시에 부하를 보내는 일을 피하세요. [Ollama 컨텍스트 길이 문서](https://docs.ollama.com/context-length)

## API 테스트

### 서버 상태와 설치된 모델 확인

```bash
curl -sS http://127.0.0.1:8100/health
curl -sS http://127.0.0.1:8100/api/v1/models
```

`/health`는 FastAPI의 응답 상태와 Ollama 연결 상태를 함께 반환합니다. 정상 연결 시 `ollama.version`이 포함됩니다. `/api/v1/models`는 `default_model`과 Ollama가 반환한 설치 목록 `models`를 제공합니다. 각 모델의 `size` 단위는 바이트입니다. [Ollama 모델 목록 API](https://docs.ollama.com/api/tags)

### Supabase 인증과 본인 컨텍스트

`SUPABASE_ENABLED=true`와 앱과 같은 프로젝트 주소, 공개 키를 설정하면 `GET /api/v1/user/context`를 사용할 수 있습니다. 이 API는 `Authorization: Bearer <access_token>`으로 현재 앱 세션을 받아 Supabase Auth의 사용자 조회로 검증합니다. 프로젝트 발급자와 만료 시각도 확인합니다. Data API 조회에는 동일한 토큰과 공개 키를 사용하며, 고정된 컬럼과 인증된 사용자 ID를 적용합니다. 각 요청은 자체 Supabase 클라이언트를 사용합니다. [Supabase 사용자 검증](https://supabase.com/docs/reference/python/auth-getuser) · [Supabase 키와 데이터 접근 권한](https://supabase.com/docs/guides/getting-started/api-keys)

응답은 `user_id`, `display_name`, `role`, `user_type`, `store_verified`, `company_access`, `representative_region`, `radius_m`입니다. `role`은 마켓의 `user` 또는 `admin`이며 승인 가게 여부는 `store_verified`에 들어갑니다. 우명건축 사내 권한은 별도 확인 대상이며 현 단계 값은 `unverified`입니다. 대표동네는 `active_region_id`로 찾아보고, 본인의 일치하는 행이 없으면 가장 먼저 등록한 지역을 사용합니다. 지역명은 행정구역까지만 반환하며 저장된 반경은 미터로 변환합니다. 저장 정보가 없으면 해당 필드는 `null`입니다.

일반 `/api/v1/chat`은 토큰 없이 사용할 수 있습니다. 토큰을 보내면 매 요청에서 인증을 검증하며 일반 대화는 별도의 프로필·위치 조회를 생략합니다. “내가 등록한 대표동네가 어디야?”처럼 본인 정보가 필요한 질문에는 서버가 허용된 정보만 읽어 답변합니다. JSON과 NDJSON의 `done_reason=user_context`는 이 읽기 경로를 나타냅니다. 요청 본문의 `user_id`나 `role` 지정과 사용자 컨텍스트의 조회 파라미터는 오류로 처리합니다.

위치가 필요한 요청의 `location`은 `source`와 함께 `address` 또는 `latitude`·`longitude` 쌍을 받습니다. `radius_m`은 선택 사항입니다. 서로 다른 `source`의 후보를 배열로 최대 세 개까지 보낼 수 있습니다. 서버는 질문에 명시한 지역, `selected_region`, `work_site`, `consent: true`인 `current`, 저장된 대표동네 순으로 선택합니다. 질문에 명시한 지역이 우선할 때도 `selected_region`에 지정한 검색 반경은 사용합니다. 이번 요청으로 사용할 위치를 받으면 저장된 대표동네 조회를 생략합니다. 행정구역을 확인할 수 없는 주소에 좌표가 없으면 지역을 다시 묻습니다. 좌표는 위도 −90~90, 경도 −180~180, 반경은 정수 1~30,000m입니다.

주변 판매점 질문에서 위치와 반경을 확인하거나 지역 선택을 요청하며 `done_reason`은 `location_context`입니다. 인증 없이 전달한 위치는 공개 지역 기준 확인에 사용할 수 있습니다. 본인 프로필과 저장된 위치에 접근하려면 인증이 필요합니다. 구조화된 상세 주소·좌표·인증 정보는 모델이나 외부 검색에 전달되지 않습니다.

```bash
curl -sS -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"근처에서 샤워기 호스 살 수 있는 곳 알려줘."}],"location":{"source":"selected_region","address":"서울특별시 마포구 합정동","radius_m":2400}}' \
  http://127.0.0.1:8100/api/v1/chat
```

| HTTP | 사용자 인증·조회 오류 |
| --- | --- |
| `400` | 사용자 컨텍스트에 지원하지 않는 조회 파라미터 전달 |
| `401` | `auth_required`, `invalid_access_token`, `expired_access_token`, `token_project_mismatch` |
| `403` | 사용자 범위·계정 상태 또는 사내 권한 거부 |
| `422` | 잘못된 좌표, 반경, 위치 출처 또는 지원하지 않는 요청 필드 |
| `502` | Data API 조회 오류 또는 응답 형식 불일치 |
| `503` / `504` | Supabase 설정 누락·비활성화·연결 실패 또는 시간 초과 |

개발 실행 명령은 요청 URL을 기록하는 액세스 로그를 끕니다. 사용자별 응답은 `Cache-Control: no-store`를 사용합니다.

#### 두 실계정의 인증·접근 권한 검증

서로 다른 승인된 기존 일반 고객 계정 두 개를 준비합니다. 두 계정 모두 기존에 저장한 대표동네와 검색 반경 설정 행이 있으면 위치와 설정의 양방향 격리를 확인할 수 있습니다. 대표동네 미등록 응답의 실측은 승인된 기존 계정 중 해당 데이터가 없는 경우에 가능합니다.

Mac 터미널에서 실행합니다. 스크립트는 `../market/interior-market/.env`에서 프로젝트 주소와 공개 키를 읽고, 임시 `127.0.0.1` 포트에서 현재 FastAPI를 시작합니다. `.env` 값을 바꾸거나 포트 8100 서버를 실행할 필요가 없습니다. 인테리어마켓 체크아웃이 다른 경로에 있으면 `--market-env` 뒤에 해당 `.env` 경로를 전달합니다.

```bash
cd ~/Desktop/wm-ai-core
.venv/bin/python -m scripts.verify_supabase_accounts
```

1. A와 B가 각각 `1`과 `2` 중 자신의 로그인 방식을 선택합니다. 터미널 입력은 화면에 표시되지 않습니다.
2. 이메일 계정은 `1`을 선택하고 해당 계정의 기존 이메일과 비밀번호를 입력합니다. 스크립트는 앱과 동일하게 두 값의 앞뒤 공백을 제거한 뒤 Supabase 이메일 로그인 API를 호출합니다. [Supabase 이메일 로그인](https://supabase.com/docs/reference/javascript/auth-signinwithpassword)
3. 카카오·네이버·Apple 또는 MFA 계정은 기존 앱 세션의 `session.access_token`을 사용합니다. `2`를 선택한 뒤 숨김 프롬프트에 입력합니다. 구체적인 인계 절차는 아래에 있습니다.

인증 정보는 숨김 프롬프트에서만 입력합니다. `reports/supabase-account-check.local.json`에는 A/B, 검사 상태, HTTP 상태, 정해진 오류 코드와 안내, 데이터 유무를 기록합니다. 종료 코드 `0`은 통과, `1`은 실패, `2`는 계정·테스트 데이터 부족 또는 연결 문제로 결론을 내릴 수 없는 경우입니다. 두 계정 모두 동네를 등록했다면 미등록 사례는 `not_applicable`로 기록합니다.

프로필은 자신의 `GET /api/v1/user/context`를 비교하고, 비공개 RLS는 `user_regions`와 `user_region_settings`의 Data API에서 확인합니다. 각 계정의 데이터가 본인에게 보이는지 먼저 확인한 뒤 상대 계정과 교차 검사합니다. `HEAD`와 `Prefer: count=exact`를 사용해 행의 내용 없이 존재 여부를 검사합니다. 타인에게 공개하기로 한 프로필 열은 이 비공개 위치·설정 검증 범위에서 제외합니다. 계정 조회와 RLS 검사에 앱 공개 키와 일반 고객의 Bearer 세션을 사용합니다. [Supabase RLS](https://supabase.com/docs/guides/database/postgres/row-level-security) · [PostgREST 행 수 조회](https://docs.postgrest.org/en/stable/references/api/pagination_count.html)

##### 계정 하나의 로그인 오류 확인

```bash
cd ~/Desktop/wm-ai-core
.venv/bin/python -m scripts.verify_supabase_accounts --auth-only
```

이 모드는 A 계정의 Auth 응답만 확인합니다. 터미널과 `reports/supabase-auth-check.local.json`에 HTTP 상태, 허용된 Supabase Auth 코드, 고정된 한국어 안내가 표시됩니다. `invalid_credentials`는 입력 정보 불일치와 비밀번호가 설정되지 않은 소셜 계정 모두에서 발생할 수 있습니다. `email_not_confirmed`는 이메일 미확인, `email_provider_disabled`는 이메일 로그인 비활성 상태를 뜻합니다. 오류 응답 본문과 서버 메시지는 메모리에서만 처리합니다. [Supabase Auth 오류 코드](https://supabase.com/docs/guides/auth/debugging/error-codes)

##### 카카오·네이버·Apple의 기존 로그인 세션 사용

1. 기존에 연결된 카카오·네이버 계정은 인테리어마켓의 공식 로그인으로, Apple 계정은 iOS 앱의 Apple 로그인으로 세션을 준비합니다. 승인된 기존 테스트 계정을 사용합니다. 인테리어마켓의 일반 배포 UI에는 세션 인계 메뉴가 확인되지 않았습니다.
2. 승인된 개발 세션에서 앱의 Supabase 클라이언트가 읽은 `session.access_token`을 인계합니다. 예를 들어 현재 로그인된 앱의 Chrome DevTools나 `copy()`를 지원하는 React Native DevTools에서 `contexts/AuthContext.tsx`의 `setSession(nextSession)`에 브레이크포인트를 걸고 앱을 다시 열면 기존 세션을 읽는 시점에 멈출 수 있습니다. 세션 값이 화면에 펼쳐지지 않도록 스코프 패널을 접고 Console에서 아래 한 줄로 액세스 토큰만 로컬 클립보드에 복사합니다. 클립보드 기록이나 동기화가 켜져 있으면 끈 상태에서 진행합니다. [Supabase 세션 조회](https://supabase.com/docs/reference/javascript/auth-getsession) · [Chrome DevTools copy](https://developer.chrome.com/docs/devtools/console/utilities/#copy) · [React Native DevTools](https://reactnative.dev/docs/react-native-devtools)

   ```js
   void (nextSession?.access_token && copy(nextSession.access_token))
   ```

3. 검증기에서 `2`를 선택하고 숨김 프롬프트에 바로 붙여넣습니다. 붙여넣은 뒤 macOS에서 `pbcopy </dev/null`로 클립보드를 비웁니다. 검증기는 구성된 프로젝트의 Supabase Auth에서 해당 액세스 토큰을 검증합니다. Apple 배포본만 있고 승인된 개발 세션이나 세션 인계 수단을 사용할 수 없다면 이 계정의 토큰 검증은 보류합니다.

### SearXNG 웹 검색

```
curl -sS --get http://127.0.0.1:8100/api/v1/search/web \
  --data-urlencode 'query=Python pathlib 공식 문서'
```

검색 API는 설정된 SearXNG의 `/search`에 `q`, `format=json`, `language=ko-KR`, `categories=general`, `safesearch=2`를 전송합니다. SearXNG 설정에서 JSON 형식이 허용돼 있어야 합니다. 응답의 `results`에 `id`, `title`, `content`, `url`, `engine`, `score`, `publishedDate`, `thumbnail`이 포함됩니다. 결과는 관련성 점수로 정렬하고, 공식 문서와 제조사 도메인을 우대하며, 같은 URL은 한 번만 반환합니다. [SearXNG 검색 API](https://docs.searxng.org/dev/search_api.html)

`status`는 정상 결과가 있으면 `success`, 외부 검색 엔진 일부가 실패했지만 결과가 있으면 `partial`, 정상 검색에서 결과가 비어 있으면 `no_results`입니다. `failed_engines`에 실패한 엔진 이름을 담습니다. 오류가 발생했고 유효한 출처가 하나도 없으면 `502`, SearXNG 연결 실패 시 `503`, 검색 타임아웃 시 `504`를 반환합니다. 개인정보, 내부 URL, 검색 엔진 선택 연산자 등이 감지된 검색어에는 `400`을 반환합니다.

### SearXNG 이미지 검색

```
curl -sS --get http://127.0.0.1:8100/api/v1/search/images \
  --data-urlencode 'query=샤워기 호스 고무 패킹' \
  --data-urlencode 'limit=5'
```

SearXNG의 `/search`에 `categories=images`, `q`, `format=json`, `language=ko-KR`, `safesearch=2`를 전송합니다. `limit`은 생략하면 기본 5개이고, 최대 10개에서 `IMAGE_SEARCH_MAX_TOTAL`을 적용합니다. 제목·설명·출처 경로에서 검색 대상과 부위가 맞는 결과를 우선합니다. 관련성 기준을 충족한 이미지만 URL 중복을 제거해 반환하므로 결과 수는 상한보다 적을 수 있습니다. [SearXNG 검색 API](https://docs.searxng.org/dev/search_api.html) · [이미지 응답 필드](https://docs.searxng.org/dev/result_types/main/image.html)

`image_url`에는 검색 응답의 이미지 주소, `thumbnail_url`에는 미리보기 주소, `source_url`에는 원본 게시물 주소가 들어갑니다. 분리할 수 없는 게시물 주소와 누락된 미리보기·크기는 `null`입니다. `relevance_basis: "search_metadata"`는 메타데이터를 평가했다는 뜻입니다. `content_verification`과 `asset_availability`의 `"not_checked"`는 이미지 파일의 실제 내용과 표시 가능 여부를 확인해야 함을 나타냅니다. `usage_rights: "verification_required"`는 이용 권한 확인이 필요하다는 뜻입니다.

이미지 URL과 결과 메타데이터는 서버 메모리에 검색어당 5분, 최대 128개 검색어까지 보관합니다. `cached: true`는 저장된 결과를 재사용했다는 뜻입니다. 동시에 들어온 같은 검색어는 하나의 진행 중인 요청을 공유합니다. 이미지 엔진 검색은 최대 2건을 병렬 실행하며, 채팅의 웹 검색과도 동시에 진행합니다.

### 일반 대화

```bash
curl -sS http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"한국어로 짧게 인사해 주세요."}]}'
```

기본값 `stream: false`에서는 `model`, `message`, `done_reason`과 검색 정보가 들어 있는 JSON을 한 번 반환합니다. `answer`는 기존 `message.content`와 같은 답변 텍스트입니다. `message`를 클라이언트가 보관하면 다음 요청의 대화 이력에 넣을 수 있습니다.

### 날짜와 시간

Core는 채팅 요청마다 서버 시계를 읽습니다. `WM_AI_TIMEZONE`에 설정한 시간대로 날짜와 시각을 계산하며, Ollama를 호출할 때는 요일과 UTC 오프셋을 포함한 ISO 8601 시각을 시스템 메시지에 전달합니다. 시간대를 지정하지 않으면 한국 시간인 `Asia/Seoul`을 사용합니다.

오늘·어제·내일의 날짜, 현재 시각, 특정 날짜의 요일, 이번 달, 올해, 남은 일수만 묻는 문장은 `done_reason: "system_time"`으로 답합니다. JSON과 NDJSON 모두 기존 형식으로 응답합니다. 남은 일수는 오늘에서 목표일까지의 달력 날짜 차이이며, 연도를 생략한 목표일은 설정한 시간대의 올해를 기준으로 해석합니다. 여러 주제를 묻는 문장에는 일반 채팅 흐름을 적용합니다.

```bash
curl -sS -N http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"messages":[{"role":"user","content":"오늘이 몇년 몇월 몇일이야?"}]}'
```

Windows에서는 `requirements.txt`에 포함된 `tzdata`를 설치하면 `zoneinfo`가 IANA 시간대를 읽을 수 있습니다. 다음 PowerShell 명령으로 한국어 날짜·요일과 시간대 데이터 경로를 확인할 수 있습니다. [Python zoneinfo 문서](https://docs.python.org/3/library/zoneinfo.html#data-sources)

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_system_context.py
```

### 계산 도구와 응답 중단

날짜·기간, 사칙연산, 퍼센트와 증감률, 부가가치세, 단위 변환, 자재 수량은 Core에서 계산합니다. `올해 며칠 남았어?`는 연말까지 오늘 제외 일수와 포함 일수를 함께 제공합니다. `내년까지 며칠 남았어?`는 새해 첫날까지의 날짜 차이와 새해 첫날 전까지의 일수를 구분합니다. 월 단위 이동에서 대상 월에 같은 일이 없으면 그달의 마지막 날을 사용합니다.

사칙연산과 단위 환산은 유리수로 계산합니다. 표시값은 사칙연산·금액에 최대 소수 12자리, 단위 환산에 최대 6자리, 달력 경과율에 최대 2자리로 반올림합니다. 자재 개수는 입력한 여유분을 적용한 뒤 올림합니다. 부가가치세 계산의 기본값은 일반 세율 10%이며 입력 금액을 공급가액으로 보는지 세금 포함가로 보는지 답변에 표시합니다. [국세청 일반과세 방식](https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7804&mi=2483)

타일은 시공 면적과 자재 치수를 따로 읽습니다. `600x600mm`, `600각`, `가로 4m 세로 5m` 형식을 사용할 수 있습니다. 10평에 600각 타일을 쓰면 92장, 여유분 10%를 적용하면 102장입니다. 한 박스당 개수가 있으면 박스 수도 계산합니다. 페인트의 면적 계산에는 도포율과 도장 횟수를 사용합니다.

단독 계산은 `done_reason: "calculation"`을 반환합니다. 복합 질문은 계산 결과를 `tools.calculations`에 담고 모델의 시스템 컨텍스트에도 전달합니다. 잘못된 수식, 0으로 나누기, 계산 한도 초과는 해당 계산의 `status`와 `error_code`에 표시합니다. 한 요청에서 계산 항목은 최대 4개입니다.

```bash
curl -sS -N http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"messages":[{"role":"user","content":"올해 몇일 남았어"}]}'
```

일반 채팅은 JSON과 NDJSON 모두 Ollama 생성 도중 반복 표현을 검사합니다. 최근 문장 10개 사이에서 같은 문장이 세 번째 나오거나 긴 문장 안에서 같은 구절이 세 차례 이어지면 생성을 중단합니다. 표, 코드 블록과 들여쓴 코드는 해당 반복 검사에서 제외합니다. 반복 또는 출력 한도에 도달한 응답은 `completion_status: "incomplete"`이며, NDJSON의 `done`에 `repetition` 또는 `length`와 중단 안내가 들어갑니다. 전문 A/S는 기존 구조화 생성 및 검증 경로를 사용합니다. [Ollama 생성 옵션](https://docs.ollama.com/modelfile)

### 검색 기반 대화

```
curl -sS http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"web_search":"on","messages":[{"role":"user","content":"Python pathlib Path.read_text의 반환값을 공식 문서에서 검색해 주세요."}]}'
```

| `web_search` | 동작 |
| --- | --- |
| `auto` | 기본값. 일반 대화와 일반 지식은 바로 답변합니다. 최신·공식 정보나 수리 자료가 필요하면 검색합니다. 사진 요청은 이미지 검색을 우선합니다. 일부 제품 질문의 검색 여부가 모호할 때만 Ollama로 짧게 분류합니다. |
| `on` | 공개 검색어 검사를 통과하면 웹 검색을 요청합니다. |
| `off` | 웹 검색을 생략합니다. 최신 정보의 확인이 필요한 질문에는 검색 근거가 없음을 표시합니다. |

일반 웹 검색은 질문당 최대 한 번, 일반 뉴스는 두 번, 인테리어 뉴스는 세 번까지 실행합니다. 최신 사용자 메시지에서 160자 이내의 공개 검색어를 구성하고 주소·연락처·자격 증명·내부 문서 등 인식 가능한 개인정보 및 기밀 패턴을 검사합니다. `web_search: "off"`는 이 웹 검색을 생략합니다. 검색 결과의 출처 URL은 응답 데이터로 사용합니다.

`search_used`가 `true`이면 공개 자료가 답변에 사용됐습니다. 일반 검색 기반 대화는 Ollama가 사용한 요약을 선택하고, 뉴스와 검증된 기상청 검색 요약은 Core가 직접 표시합니다. 발췌 번호의 링크는 같은 ID의 `sources[].url`에서 가져옵니다.

수리 질문은 관찰한 증상, 가능한 원인, 위험도와 작업 난이도를 구분합니다. 전등이 켜지지 않으면 영향 범위, 조명 유형, 안전 조건을 필요한 순서대로 확인합니다. 제조사가 사용자 교체를 허용한 광원에서 위험 징후가 없고 전원 차단과 안전한 접근을 확인한 경우 검토된 교체 가이드를 제공합니다. 탄 냄새·스파크·과열·물기·파손이 보고되면 모델 호출을 기다리지 않고 안전 안내를 보냅니다. WM AI는 우명건축의 AI로 자신을 소개하며, 회사의 서비스·가격·실적·상품은 확인된 자료가 필요합니다.

| `search_status` | 의미 |
| --- | --- |
| `skipped`, `disabled` | 검색이 생략됐거나 비활성화됨 |
| `blocked`, `no_query` | 보호 규칙에 걸렸거나 사용 가능한 검색어가 없음 |
| `success`, `partial` | 검색 결과가 반환됨. `partial`은 일부 외부 검색 엔진 실패를 포함함 |
| `no_results` | 사용할 수 있는 검색 근거가 없음 |
| `unavailable`, `timeout`, `error` | 연결 실패, 시간 초과, 검색 응답 또는 의도 판단 오류 |

검색 근거가 부족하면 일반 대화와 안전 점검 안내를 제공하며, API는 `search_status`에 검색 상태를 기록합니다. 공식 자료·가격·규격처럼 확인이 필요한 요청은 검색 근거가 없음을 답변에 밝힙니다. `search_query`는 SearXNG에 보낸 공개 검색어이며, 검색 요청을 만들지 않은 경우 `null`입니다.

오늘 뉴스, 최신 건축·공사·입찰 정보, 현행 정책·법령, 최신 제품 가격은 요청 시점의 날짜를 기준으로 검색합니다. 뉴스는 제목, 요약, 발행일, 발행처와 원문을 최대 10건 제공합니다. 오늘 뉴스는 당일 발행 자료를 우선하고, 최근 뉴스는 최근 7일을 사용합니다. 전문 분야에서 확인한 자료가 적어 최근 30일까지 넓히면 검색한 날짜 범위를 표시합니다. 사용자가 기간을 명시하면 그 범위를 적용합니다.

발행일 검증은 Core에서 수행합니다. 일반 뉴스에서 확인된 기사 5건 이상을 확보했거나 사용자가 요청한 건수를 충족하면 일부 엔진 오류는 허용된 테스트 계정의 `diagnostics`에서 확인할 수 있습니다. 건축 관련 자료가 부족하면 국토교통부 RSS와 보도자료 목록을, 일반·경제 등 분야에서 자료가 부족하면 정책브리핑 공개 목록을 확인합니다. 기사 본문 발췌는 공공누리 제1유형 표시를 확인한 공식 자료에 사용합니다. 언론사 페이지는 허용된 메타데이터를 확인하고, 기업 서비스에 제한이 있는 RSS는 수집 대상에서 제외합니다. [국토교통부 RSS](https://www.molit.go.kr/USR/p_etc_rsssvc/m_123/ers.jsp) · [정책브리핑 저작권 정책](https://www.korea.kr/guide/copyRight.do) · [SBS RSS 이용 안내](https://news.sbs.co.kr/news/rss.do) · [연합뉴스 RSS 이용 안내](https://www.yna.co.kr/rss/index)

현재 정보에 필요한 근거가 없으면 `done_reason: "freshness_unverified"`와 확인하지 못한 이유를 반환합니다. 검색 결과 중 날짜 기준을 충족하는 출처가 없으면 `search_status`는 `no_results`입니다. 검색이 꺼져 있거나 요청이 실패하면 `search_status`에서 그 상태를 확인할 수 있습니다.

### 기상청 날씨와 주변 업체

공공데이터포털에서 **기상청 단기예보 조회서비스**와 **기상청 중기예보 조회서비스** 활용 승인을 각각 받습니다. 같은 계정의 일반 인증키(Decoding)를 Core 서버 `.env`의 기존 `KMA_SERVICE_KEY`에 설정한 후 Core를 재시작합니다. 중기예보만 승인된 환경에서는 범위 내 중기 자료를 제공하고 단기예보 접근 오류를 별도로 표시합니다. [단기예보 조회서비스](https://www.data.go.kr/data/15084084/openapi.do) · [중기예보 조회서비스](https://www.data.go.kr/data/15059468/openapi.do)

현재 관측과 시간대별 예보는 단기예보 서비스를 이용합니다. 글피는 단기예보, 그글피는 최신 단기 발표분의 범위와 중기 자료를 확인합니다. 다음 주는 월요일부터 일요일까지이며, `향후 10일간`에는 기본적으로 오늘을 포함합니다. 날짜가 겹치면 단기예보를 우선하고 중기의 오전·오후 및 일 단위 값은 해당 단위로 표시합니다. 제공 범위 밖의 날짜나 특정 시간의 빈 자료는 답변에 표시합니다. 당일의 공개 기상청 검색 요약은 직접 조회 실패 시 대체 근거로 사용할 수 있습니다.

중기 공식 조회서비스의 2026년 11월 27일 활용가이드에 따라, 11월 26일 18시부터 18시 발표분을 사용합니다. 공개 API의 18시 발표분은 발표일로부터 5~10일 후 자료입니다. 단기는 02·05·08·11·14시 발표의 글피와 17·20·23시 발표의 그글피까지 조회하며, 마지막 연장일의 간격은 3시간입니다. [중기예보 공식 활용가이드](https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_000000007776938&fileDetailSn=1) · [단기예보 공식 활용가이드](https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_000000007732424&fileDetailSn=1) · [상세 중기예보 시행 공지](https://www.kma.go.kr/kma/ext/noti.jsp?bid=noti&mode=view&num=72)

지역 변환에는 기상청의 행정구역 격자표와 중기기온 구역코드를 사용합니다. 질문에 지역을 쓰면 우선 사용하고, 동의한 현재 위치·본인 집·대표동네·선택한 현장을 조회 조건에 맞춰 적용합니다. 시 전체에서 사용할 대표 격자를 선택한 경우 해당 지점을 표시합니다. 중기 기온 지점과 광역 강수 예보의 구역은 각각 출처에 표시합니다. 동일 격자·구역·발표분은 메모리에 캐시하고 동시 요청을 공유합니다. 발표가 지연되면 확인 가능한 이전 자료와 실제 발표 시각을 반환합니다.

날씨 기반 공사 일정은 확인한 예보의 강수 확률을 사용해 후보일을 제시합니다. 예보를 가져오지 못하면 일반적인 작업 전 확인 사항을 안내합니다. 기상청 연결과 한도 상태는 `tools.weather.status`와 `issues[]`에서 확인할 수 있습니다.

Windows에서 실제 서비스 접근을 확인할 때는 아래 검증기를 실행합니다. 기존 `KMA_SERVICE_KEY`를 읽으며 결과에 키가 들어가지 않습니다. 임시 검증은 `--prompt-key`를 붙여 터미널에서 숨김 입력할 수 있습니다.

```powershell
.\.venv\Scripts\python.exe -m scripts.verify_kma_weather
```

Mac에서는 `.venv/bin/python -m scripts.verify_kma_weather`를 사용합니다. 검증기는 부산의 현재, 내일·모레·글피, 중기, 10일 예보와 재조회 결과를 출력합니다. HTTP 오류, 제공자 오류 코드 및 예보 데이터 확인 범위는 [날씨 검증 보고서](reports/kma-weather-validation-2026-12-11.md)에 정리했습니다.

운영자가 Market에서 사용 중인 카카오 앱의 REST API 키를 `KAKAO_REST_API_KEY`에 설정합니다. 주변 검색은 소유한 집, 선택한 지역, 동의한 현재 위치를 기준으로 카카오 로컬을 호출합니다. 반경은 명시한 요청값, 선택 위치값, 계정 저장값, 서버 기본값 순으로 읽으며 카카오 한도는 20km입니다. `radius_source`와 `requested_radius_m`으로 실제 표시 반경을 확인할 수 있습니다. 상품별로 관련 업종을 조회하고 업종별 대표 후보를 먼저 배치합니다. 새 품목은 허용 목록의 판매 업종을 모델로 분류할 수 있습니다. 업체 연락처와 지도 링크는 카카오가 제공한 공개 정보이며, 지점의 판매 여부와 재고는 별도 확인이 필요합니다. [카카오 로컬 API](https://developers.kakao.com/docs/ko/local/dev-guide) · [실제 검증 보고서](reports/purchase-lighting-validation-2026-12-15.md)

카드를 그리는 클라이언트는 최종 응답의 `display_answer`를 사용해 중복 본문을 줄일 수 있습니다. `answer`와 NDJSON `delta`는 전체 Markdown을 유지합니다. 상세 채팅 `diagnostics`는 인증한 UUID가 `WM_AI_WEB_TEST_USER_IDS`에 포함된 경우 제공됩니다. [웹 API 계약](docs/web-ai-api.md#채팅-도구-결과) · [채팅 품질 실제 검증](reports/chat-quality-validation-2026-12-11.md)

### 채팅의 이미지 카드

```
curl -sS -N http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"web_search":"on","image_search":"auto","messages":[{"role":"user","content":"샤워기 호스 교체 방법을 자세히 알려줘."}]}'
```

`image_search`는 기본값 `auto`, 명시적 요청 `on`, 생략 `off`를 지원합니다. `auto`는 수리 과정, 부품·공구 모양, 인테리어 참고 자료와 같이 시각 자료가 도움이 되는 요청을 검색합니다. 공구 외형 설명에는 웹 검색을 함께 사용해 명칭과 구조를 확인할 수 있습니다. 두 검색은 별도로 제어하며, 같은 공개 검색어 및 개인정보 검사를 적용합니다.

`image_search_used`, `image_search_status`, `image_queries`, `images`, `image_groups`는 일반 JSON 응답과 NDJSON의 `done` 이벤트에서 받습니다. 분류별 카드에는 `type`, `title`, `image_ids`, `related_step_id`, `reference_only`가 들어갑니다. `image_ids`는 `images[].id`와 연결됩니다. `reference_only: true`와 `related_step_id: null`은 실제 수리 단계와의 대응을 확인하기 전의 참고 이미지임을 표시합니다. `origin: "search_result"`로 사용자가 제공하는 사진과 검색 결과를 구분합니다.

이미지 검색 시간 초과, 빈 결과, 일부 엔진 실패는 `image_search_status`에 표시합니다. 이미지 검색 실패 시에도 일반 대화나 사용 가능한 웹 근거로 답변합니다.

### 이전 대화 이어가기

`messages`에 이전 발화를 오래된 순서부터 담고, 마지막에 현재 `user` 메시지를 넣습니다. 각 발화의 역할은 `user` 또는 `assistant`입니다. 서버는 이 배열 앞에 WM AI 시스템 프롬프트를 추가합니다. [Ollama 대화 API](https://docs.ollama.com/api/chat)

```bash
curl -sS http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"web_search":"off","messages":[
    {"role":"user","content":"프로젝트 코드는 WMAI-417입니다."},
    {"role":"assistant","content":"프로젝트 코드를 확인했습니다."},
    {"role":"user","content":"앞서 알려 준 프로젝트 코드를 그대로 적어 주세요."}
  ]}'
```

#### 서버 대화 기억

`WM_AI_CHAT_MEMORY_ENABLED`는 기본 `false`입니다. Web과 인테리어마켓이 동일한 Supabase 프로젝트에 연결되는지 확인합니다. 승인된 테스트 프로젝트에 `wmenc-ai-web`의 `supabase/migrations/20261221000000_wm_ai_conversation_history.sql`을 적용한 뒤 [Core 기억 조회 SQL](docs/supabase-chat-memory.sql)을 적용합니다. 이 SQL은 기존 두 테이블에 조회 인덱스와 RLS를 따르는 조회 함수를 추가합니다. Core는 `SUPABASE_ENABLED=true`, 같은 프로젝트의 공개 키 및 요청 사용자의 세션으로 조회합니다. 테스트 프로젝트에서 계정 격리와 실제 로그인 연동을 검증한 뒤 운영에서 활성화합니다. [Supabase RLS](https://supabase.com/docs/guides/database/postgres/row-level-security)

| 환경변수 | 기본값 | 용도 |
| --- | --- | --- |
| `WM_AI_CHAT_HISTORY_MAX_TOKENS` | `1000` | 일반 모델 응답에 보내는 이전 메시지의 추정 토큰 상한 |
| `WM_AI_CHAT_MEMORY_ENABLED` | `false` | 인증된 일반 채팅에서 동기화된 대화 기록 조회 |
| `WM_AI_CHAT_MEMORY_MAX_TOKENS` | `420` | 다른 대화방 참고 기록에 할당할 추정 토큰 상한 |
| `WM_AI_CHAT_MEMORY_TIMEOUT_SECONDS` | `1.5` | 기억 조회 요청의 제한 시간(초) |

Core는 현재 질문과 시스템·검색 근거를 위해 컨텍스트를 확보한 뒤 이전 메시지를 선별합니다. 한국어와 코드가 섞인 입력도 다루도록 UTF-8 바이트를 기준으로 토큰 사용량을 추정합니다. 다른 방의 기억은 SQL에서 일치하는 후보를 최대 12건으로 제한하고 Core에서 최대 3건을 선별합니다. 같은 방의 서버 이력은 이전 메시지를 받지 않은 경우 최대 6턴을 조회합니다. 조회마다 추가 모델 호출은 발생하지 않습니다.

Web의 동기화가 기록을 저장하며 Core는 조회만 수행합니다. 질문에 연결된 가장 최근 완료 일반 답변을 선택해 각 발화를 2,000자로 제한합니다. 인증 문자열, 연락처, 상세 주소 또는 URL이 검색 개인정보 필터에 걸린 기록은 모델 참고에서 제외합니다. 전문 분석, 미완료 답변, 도구 결과와 수리 상태는 기존 경로에서 처리합니다. Core 재시작 뒤에도 동기화된 이력을 조회합니다. 기억 조회가 실패하면 해당 요청의 채팅은 전달받은 메시지로 계속 진행합니다.

`./.venv/bin/python -m unittest discover -s tests -p 'test_chat_memory.py'`로 회귀 검사를 실행합니다. PostgreSQL RLS와 저장소 재오픈을 별도 시험하려면 임시 개발 디렉터리에 `@electric-sql/pglite`를 설치하고 `node tests/check_chat_memory_rls.mjs <임시-디렉터리>`를 실행합니다. [기억 요청 계약](docs/web-ai-api.md#계정별-대화-기억)

### 텍스트 A/S 분석

`POST /api/v1/chat`의 증상·수리 질문은 `repair_result`를 반환합니다. 일반 대화, 정보·이미지 요청에서는 `repair_result`가 `null`입니다. `answer`, `message.content`, 검색 상태, 출처와 이미지 필드는 기존 형식을 사용합니다.

```bash
curl -sS http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"변기에서 물이 새요."}],"stream":false}'
```

| `recommended_action` | 결과 |
| --- | --- |
| `self_repair` | 작업 전 확인 조건, 공구, 부품, 단계별 설명·주의사항·완료 확인 방법과 작업 중단 조건 |
| `needs_more_info` | 보고된 관찰, 가능한 원인, 판단에 필요한 질문과 선택지 |
| `complex` | 위험도, 안전하게 살펴볼 범위, 전문가 점검 사항 및 확인 가능한 작업 개요 |

`observations`에는 사용자가 설명한 증상이 들어갑니다. `possible_causes[].status`는 `possible`이고, `unverified`로 확인이 필요한 항목을 표시합니다. 검증 가능한 비용과 시간 데이터가 없는 현재 배포에서는 `estimated_cost`와 `estimated_time`이 `null`입니다. `analysis_status`의 `limited`는 검증 범위가 제한되거나 작업이 전문가 경로로 전환됐음을, `unavailable`은 모델 결과를 확인할 수 없어 서버의 안전 안내만 적용했음을 뜻합니다.

`tools`와 `parts`는 `name`과 `image_ids`를 가진 객체입니다. `repair_steps`는 `step_id`, `phase`, `title`, `description`, `precautions`, `completion_check`, `image_ids`, `source_ids`를 제공합니다. 참조 ID는 같은 응답의 외부 검색 결과와 연결됩니다. 이미지 관련성은 검색 메타데이터로 판단하며 발췌한 공개 자료는 사용자 제품에 대한 제조사 확인과 구분합니다. 전기·가스·구조 등 위험 징후에는 서버 안전 규칙을 우선 적용합니다. [한국가스안전공사 누출 시 응급조치](https://kgs.or.kr/kgs/abad/view.do) · [ESFI 전기 안전 지침](https://www.esfi.org/electrical-safety-dos/)

샤워기 호스 등 사용자 교체형 급수 부품은 서버가 급수 차단과 작업 후 누수 확인을 수리 단계 앞뒤에 배치합니다. Ollama가 생성한 분리·조립 단계는 부품과 조치가 사용자의 요청에 맞고 안전 조건을 통과할 때만 그 사이에 들어갑니다.

추가 질문의 선택지를 보내려면 이전 사용자 메시지를 그대로 유지하고 새 사용자 메시지를 추가합니다. `clarification_answer.question_id`에는 현재 `clarification.id`를, `clarification_answer.option_id`에는 선택한 `clarification.options[].id`를 넣습니다. 서버가 후속 질문을 반환하면 새 카드의 ID로 같은 요청 방식을 반복합니다. Core가 재시작됐거나 다른 대화의 ID를 보낸 경우 `422 invalid_clarification_answer`가 반환되므로 질문을 다시 받아야 합니다. `photo_requested`는 전문 A/S 사진 입력으로 확인할 수 있는 항목을 표시합니다.

같은 방에서 사진·공구·구매처를 이어 묻는 경우 최근 상품과 검토 가이드의 대상을 사용합니다. 조명 안전 확인이 있는 가이드는 이전 사용자 메시지, 같은 `conversation_id`와 응답의 `repair_context_token`을 보내 이어갈 수 있습니다. 새 위험 징후가 보고되면 안전 대응이 우선합니다. 공개 지역의 다음 날 날씨나 자재 여유분 재계산도 기존 지역과 입력을 이어서 사용합니다. [웹 API 계약](docs/web-ai-api.md#현재-대화의-후속-요청)

```json
{
  "messages": [
    {"role": "user", "content": "변기에서 물이 새요."},
    {"role": "user", "content": "선택했어요."}
  ],
  "clarification_answer": {
    "question_id": "응답의 clarification.id",
    "option_id": "선택한 옵션의 id"
  }
}
```

### 인테리어마켓 전문 A/S 분석

`analyze-as-issue`가 `POST /analyze-supabase/start`에 `X-WMENC-AI-SECRET`을 보내면 Core가 `202`와 `{ "accepted": true, "analysis_id": "…", "status": "processing" }`를 반환합니다. 접수 후 서명 파일을 받고 A/S를 분석합니다. 같은 `analysis_id`, `user_id`, `lease_id`로 반복 접수되면 진행 중인 작업이나 기존 콜백 결과를 재사용합니다.

별도 AI 웹은 `/api/v1/web`에서 Supabase 인증과 계정별 요청 한도를 적용합니다. 계정 접근 범위는 허용 목록과 프로젝트 전체 중에서 설정할 수 있습니다. [웹 API·인증·React 연동](docs/web-ai-api.md)

요청은 기존 `description`, `categories`, `symptoms`, `clarification_answer`와 `media` 형식을 받습니다. 파일은 설정한 Supabase 프로젝트의 비공개 `as-analysis-media` 버킷에 있는 해당 사용자·분석 경로에서 받습니다. 사진 5장과 영상 1개까지 받을 수 있으며 사진 10MB, 영상 30MB·60초 제한을 적용합니다. 실제 영상 길이를 검사하고 대표 프레임을 시간순으로 사용합니다. 사진과 영상 프레임을 합쳐 모델 입력은 최대 8개입니다. [Ollama 이미지 입력](https://docs.ollama.com/capabilities/vision)

마켓 경로는 한 번 진단한 뒤 추가 질문, 즉시 안전 안내, 상세 안내 중 필요한 응답을 만듭니다. 상세 안내는 앞선 진단을 사용하며 검증 실패 시 한 번 보완합니다. 작업 조건을 확인하지 못한 시각 분석은 검증된 판단 범위와 전문가 안내를 반환합니다. 채팅의 텍스트 A/S는 기존 `repair_result`를 유지하고 같은 모델 실행 슬롯으로 필요한 구조화 응답을 생성합니다. 마켓이 보내는 `model`은 수용하며 실제 모델은 Core의 `OLLAMA_MODEL` 설정에서 선택합니다.

콜백에는 같은 `analysis_id`, `user_id`, `lease_id`와 `status`, `raw_result`·`model` 또는 `error_message`를 넣습니다. 수신 Edge Function이 소유자, 현재 lease, 최종 안전 정책을 검사한 후 저장합니다. 만료 전에 전송될 수 있도록 분석 전체 제한은 480초이며 콜백은 최대 3회 시도합니다. 실행 중인 작업과 재전송 상태는 프로세스 메모리에 유지됩니다.

상세 안내는 최대 두 번 검증합니다. 상세 안내가 검증을 통과하지 못하거나 1차 진단 후 모델에 응답 문제가 생기면, 진단과 원인 후보를 보존해 전문가 점검 결과로 완료합니다. 안전 조건이 확인된 경우 이미 관찰한 증상을 기록하는 점검을 표시합니다. 텍스트 후속 질문에 `unknown`을 고르면 셀프수리 범위를 확정하지 않습니다.

`python -m app --port 8100` 터미널의 `A/S` 로그를 `analysis_id`로 연결해 접수부터 콜백까지 확인할 수 있습니다. `model_done`은 입력·출력 토큰 수, `num_ctx`, `num_predict`, `done_reason`과 소요 시간을 기록합니다. `validation_rejected`에서 거절 코드와 해당 단계 번호 또는 스키마 필드를 봅니다. `callback_done`의 `analysis_status`와 `delivery`는 분석 상태와 Edge의 수신 여부를 각각 나타냅니다. 로그에는 구조화된 상태와 타이밍만 남깁니다. [추가 질문 재현 및 로그 코드](reports/as-followup-validation-2026-12-10.md)

주변 업체 검색은 마켓 앱의 기존 `nearby-as-places` 호출을 사용합니다. Edge Function이 본인 분석과 분석에 연결된 `user_homes`의 소유권을 확인한 뒤, 최종 허용된 `purchase_search`·`service_search`를 기존 Kakao 검색으로 전달합니다. 주소·좌표와 Kakao 키는 Supabase 함수에서 처리합니다.

| 이전 용도 | Core 경로 |
| --- | --- |
| 마켓 비동기 접수와 콜백 | `POST /analyze-supabase/start` |
| 비공개 파일을 읽는 서버 간 동기 분석 | `POST /analyze-supabase` |
| 로컬 폼·사진 테스트 | `POST /analyze-text`, `POST /analyze-image`, `POST /analyze` |
| 상태와 모델 확인 | `GET /health`, `GET /api/v1/models` |

```bash
curl -sS http://127.0.0.1:8100/analyze-text \
  --form 'description=서랍 손잡이가 흔들려요.'
```

#### 서버 전환과 복구

기존 워커를 운영한 채로 Core를 별도 루프백 포트에 띄웁니다. 전환 전에 신규 HTTPS 접수 경로와 콜백을 점검하고 기존 `AS_AI_BACKEND_URL`을 확보합니다. 장애 시 같은 값을 기존 HTTPS 주소로 되돌립니다. [Windows 실행·전환·복구 절차](docs/windows-as-cutover.md)

운영자 확인 결과 2026년 12월 9일 기준 실제 운영 DB의 결과 제약과 완료 RPC는 v1·v2·v3을 허용합니다. 완료된 분석은 각각 7건, 49건, 62건입니다. 작업 유효시간은 10분이고, 현재 일일 한도는 개발 테스트용 100회입니다. [Market 소스와 실제 운영 값 비교](docs/windows-as-cutover.md#7-github-sql과-운영-db의-차이)

### 공구와 부품의 온라인 구매 검색

`GET /api/v1/search/products`는 `query`와 선택적인 `limit`을 받습니다. 기본 한도는 5개이며 설정 범위 안에서 최대 10개를 요청할 수 있습니다. 지원하는 공구·부품 명칭과 공개 브랜드·규격만 검색어로 선별합니다. 인식하지 못한 상품 범위는 직접 호출에서 `400 invalid_product_query`를 반환합니다.

```bash
curl -sS -G http://127.0.0.1:8100/api/v1/search/products \
  --data-urlencode 'query=몽키스패너' --data-urlencode 'limit=5'

curl -sS -N http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"샤워기 호스 교체 방법과 필요한 부품 알려줘."}],"stream":true,"product_search":"auto","web_search":"off","image_search":"off"}'
```

`product_search=auto`는 명시적인 온라인 구매 요청과 검증된 저위험 셀프 수리에 적용합니다. `on`은 지원 범위 내 검색을 요청하고 `off`는 상품 검색을 생략합니다. 주변 판매점만 요청한 경우 카카오 결과를 사용하고 온라인 후보를 만들지 않습니다. 온라인·오프라인을 함께 요청하면 두 결과를 각각 제공합니다. 수리 부품의 `purchase_condition`은 패킹이 호스에 포함된 경우처럼 별도 구매가 필요한 조건입니다. `needs_more_info`, `complex` 또는 위험 징후가 있는 수리에서는 구매 후보를 제한하고 필요한 관찰과 안전 안내를 우선합니다.

`products`의 `link_type`은 `product_page`, `search_page`, `comparison_page`입니다. 서버는 검색 인덱스가 돌려준 URL과 제목을 사용합니다. `product_url`은 상품 상세로 분류한 링크에만 있으며 `source_url`은 모든 후보의 실제 검색 결과 주소입니다. `search_result_only`는 검색 인덱스에서 얻은 후보입니다. 현재 공급자는 판매 페이지를 별도로 요청하지 않으며, `sale_page_verified`는 직접 검증 가능한 공급자용 상태입니다. `price_basis=search_snippet`은 검색 요약에 표시된 가격이며 판매가와 재고는 판매처에서 확인해야 합니다. 확인할 값이 없으면 `price`, `currency`, `availability`, `specifications` 등에 `null`을 반환합니다. 규격이 검색 제목에서 일치해도 실제 부품과의 호환성은 `unverified`입니다.

JSON 응답과 NDJSON의 `done`에 `product_search_used`, `product_search_status`, `product_queries`, `products`, `product_groups`가 들어갑니다. 각 `product_group.item_id`는 해당 응답의 `repair_result.tools[]` 또는 `parts[]`의 `id`와 연결됩니다. 복수 상품은 `product_ids`로 연결하고, 확인해야 할 치수와 연결 구조는 `compatibility_note`를 사용합니다. 순수 구매 요청은 검색 결과로 서버가 본문을 구성하며 `done_reason`은 `product_search`입니다. A/S는 검증된 답변을 먼저 보낼 수 있고, 상품 메타데이터는 `done`에 담깁니다.

국내 상품은 SearXNG 일반 카테고리의 인덱스를 씁니다. 한 응답에서 기본 최대 상품 3개와 후보 10개를 처리합니다. 주 상품에서 상세 링크나 확인된 판매처가 부족하면 정해진 국내 판매처 중 최대 두 곳을 추가 검색합니다. 판매처를 지정한 후속 질문에는 해당 판매처를 적용하고, 길이 등 새 조건만 바꿉니다. 검색에 사용한 경로와 결과는 `product_attempts`, 상세 링크를 찾지 못했을 때의 공식 검색 페이지는 `merchant_search_links`에서 확인합니다. 표시된 가격은 배송비와 선택 옵션에 따라 달라질 수 있습니다. 요청 예산은 기본 15초입니다. [SearXNG 검색 API](https://docs.searxng.org/dev/search_api.html) · [실제 연속 대화 검증](reports/product-followup-validation-2026-12-16.md)

### 실시간 스트리밍

```bash
curl -sS -N http://127.0.0.1:8100/api/v1/chat \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"web_search":"on","messages":[{"role":"user","content":"Python pathlib Path와 PurePath의 차이를 공식 문서에서 찾아 설명해 주세요."}]}'
```

`stream: true`이면 응답 형식은 `application/x-ndjson`입니다. 일반 대화에서는 검색을 마친 뒤 Ollama 스트림의 문장이나 줄 단위 텍스트를 점검해 전달합니다. A/S는 Ollama JSON 전체를 스키마와 안전 규칙으로 검증한 뒤 `delta`와 `done.repair_result`를 보냅니다. 확인된 위험에 대한 서버 안전 안내는 먼저 보낼 수 있습니다. 마지막 `done`은 검색 상태와 완성된 답변을 담습니다. Ollama의 첫 토큰 시간과 클라이언트의 첫 답변 텍스트 시간은 다를 수 있습니다. [Ollama 구조화 출력](https://docs.ollama.com/capabilities/structured-outputs)

수신 데이터를 줄바꿈까지 모아 각 줄을 JSON으로 해석하고, `delta`의 `content`를 순서대로 이어 붙입니다. `done`의 `answer`는 같은 텍스트를 반환하며, `sources`, `images`, `image_groups`에서 출처와 참고 이미지를 받을 수 있습니다. `error`로 종료되거나 종료 이벤트 없이 연결이 끊기면 미완료로 처리하세요.

```jsonl
{"type":"delta","content":"PurePath는 파일을 열지 않고 경로를 조합하고 분석할 때 씁니다."}
{"type":"delta","content":"\n\n### 웹 검색 요약에서 확인한 내용\n\n- [1] Pure paths provide computational operations.\n"}
{"type":"done","model":"qwen3-vl:8b-instruct","done_reason":"stop","answer":"PurePath는 파일을 열지 않고 경로를 조합하고 분석할 때 씁니다.\n\n### 웹 검색 요약에서 확인한 내용\n\n- [1] Pure paths provide computational operations.\n","search_used":true,"search_status":"success","search_query":"Python pathlib 공식 문서","sources":[{"id":1,"title":"pathlib","content":"Pure paths provide computational operations.","url":"https://docs.python.org/3/library/pathlib.html","engine":"google","score":2.0,"publishedDate":null,"thumbnail":null}],"image_search_used":false,"image_search_status":"skipped","image_queries":[],"images":[],"image_groups":[],"repair_result":null}
```

### 오류 확인

| HTTP 상태 | 상황 |
| --- | --- |
| `404` | Ollama가 설정된 대화 모델을 찾지 못함 |
| `422` | 비어 있는 메시지, 지원하지 않는 역할, 대화와 일치하지 않는 추가 질문 선택지 |
| `429` | 동시 실행 한도에 도달함. 생성 중인 요청이 끝난 뒤 재시도합니다. |
| `502` | Ollama 오류, 검증할 수 없는 `repair_analysis_invalid` 또는 출력 상한으로 잘린 `repair_analysis_truncated` |
| `503` | Ollama에 연결할 수 없거나 일시적으로 사용할 수 없음. `/health`에서는 `status: degraded`를 반환합니다. |
| `504` | Ollama 연결 또는 응답 대기 시간이 초과됨 |

필수값과 형식 검증에서 생긴 `422`는 상세를 `detail`에 담습니다. 추가 질문 선택지 확인, 대화 생성, 모델 조회의 처리 오류는 `{"error":{"code":"...","message":"..."}}` 형식을 사용합니다. 스트리밍이 시작된 뒤에는 HTTP `200` 응답의 마지막 줄에 `{"type":"error","error":{"code":"...","message":"..."}}`를 전달합니다. 상태 확인의 오류 상세는 `ollama.error`에 담깁니다. [Ollama 오류 문서](https://docs.ollama.com/api/errors)

동시 실행 제한을 확인하려면 한 터미널에서 긴 스트리밍 답변을 요청하고, 생성이 진행되는 동안 다른 터미널에서 일반 대화를 호출하세요. 기본 설정에서는 두 번째 요청에 `429`가 반환됩니다. 같은 시점에 `/health`와 `/api/v1/models`를 조회할 수 있습니다.

### 단위 테스트

```
.venv/bin/python -m unittest discover -s tests -v
```

모의 SearXNG와 Ollama로 검색·채팅 호환성, 선택지와 대화 이력 검증, 위험 수리 차단, 잘린 A/S 응답 처리를 검사합니다. 스트리밍 테스트는 일반 채팅의 조기 전송, A/S 검증 전 출력 차단, 최종 답변과 `delta` 결합 결과의 일치를 확인합니다.

마켓 `1b7ddbd`의 완료·주변 검색 Edge Function도 로컬에서 실행할 수 있습니다. Node.js 22.13 이상과 지정된 커밋이 있는 로컬 마켓 작업본을 사용합니다. 검사는 모의 DB·Kakao와 합성 입력을 사용합니다.

```bash
node --disable-warning=ExperimentalWarning tests/check_market_edge_contract.mjs ../market/interior-market
```

### 실제 연동 테스트

로컬 8100 서버를 실행한 상태에서 다음 명령을 실행하면 Swagger, SearXNG 검색, 일반 대화, 검색 기반 답변과 스트리밍을 확인합니다.

```
.venv/bin/python tests/run_live_search.py -v
.venv/bin/python tests/run_live_images.py --report /tmp/wm-ai-live-images.json
```

이미지 연동 테스트는 지정된 질문과 모드의 실제 답변·출처·이미지 URL·오류를 기록합니다. 스트리밍에서는 첫 NDJSON 이벤트까지 걸린 시간과 `delta`에서 처음 텍스트가 도착한 시간을 각각 측정합니다. 두 값이 같으면 첫 이벤트가 곧 답변 텍스트입니다.

## 코드 위치

| 파일 | 역할 |
| --- | --- |
| `app/__main__.py` | 루프백 주소와 포트 8100을 사용하는 실행 진입점 |
| `app/main.py` | FastAPI 앱, Ollama·SearXNG 클라이언트 수명 주기, 공통 오류 응답 |
| `app/api.py` | 상태, 모델 목록, 대화 및 웹·이미지 검색 API, 스트리밍 이벤트 |
| `app/as_analysis/` | 마켓 A/S 요청과 콜백, 두 단계 분석, 채팅 수리 분석, 미디어·안전 검증 |
| `app/ollama.py` | Ollama 통신, 타임아웃, 대화 동시 실행 제한 |
| `app/searxng.py` | SearXNG 검색 요청, 이미지 캐시 및 업스트림 오류 처리 |
| `app/chat_intent.py` | 질문과 대화 이력을 바탕으로 한 응답·검색 판단 |
| `app/system_context.py`, `app/date_time.py` | 요청 시각 조회와 날짜·시간 직접 응답 |
| `app/fresh_search.py` | 최신 정보용 검색 기간과 출처 날짜 확인 |
| `app/search_query.py`, `app/web_search.py` | 검색어와 의도 검사, 채팅에 사용할 근거 구성 |
| `app/image_search.py`, `app/image_results.py` | 이미지 검색어·그룹 구성, 엔진 필드 정규화 |
| `app/search_results.py` | 공개 URL 검증과 검색 결과 정규화에 사용할 공통 함수 |
| `app/grounded_answer.py`, `app/work_guidance.py` | 답변의 근거·수치 점검과 위험 작업 정책 |
| `app/config.py`, `app/schemas.py`, `app/prompts.py` | 환경 설정, API 데이터 형식, 기본 시스템 프롬프트 |
# wmenc-ai-core

## Threads 관리

Windows Core의 기존 8100 포트와 Ollama를 사용합니다. 초기 모드는 반자동이며 기능, 작업 실행, 실제 게시, 자동 게시 스위치는 모두 꺼져 있습니다. 기존 로그인에 Threads 계정별 관리자 권한을 추가로 검사합니다.

- [Web 관리 API와 예시](docs/threads-api.md)
- [Windows 설정, 검증, 중지 및 복구](docs/threads-operations.md)
- [관리자가 검토한 뒤 별도로 실행할 전용 SQL](docs/supabase-threads.sql)
