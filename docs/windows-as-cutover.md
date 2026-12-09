# Windows AI Core 실행과 A/S 전환

2026년 12월 9일 KST

## 1. Windows에 배포 파일 풀기

`wmenc-ai-core-windows-2026-12-09.zip`과 같은 이름의 `.sha256` 파일을 Windows의 `Downloads` 폴더에 옮깁니다. 배포본에는 로컬 통합 코드가 포함돼 있습니다. 기존 A/S 서버 폴더와 별개의 새 폴더를 사용합니다.

```powershell
$zip = Join-Path $env:USERPROFILE 'Downloads\wmenc-ai-core-windows-2026-12-09.zip'
$coreDir = Join-Path $env:USERPROFILE 'wmenc-ai-core\2026-12-09'
$expected = ((Get-Content -LiteralPath "$zip.sha256" -Raw).Trim() -split '\s+')[0]
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash
if ($actual -ne $expected) { throw '배포 파일의 SHA-256이 일치하지 않습니다.' }
if (Test-Path -LiteralPath $coreDir) { throw '새 배포 폴더를 지정하세요.' }
Expand-Archive -LiteralPath $zip -DestinationPath $coreDir
Set-Location -LiteralPath $coreDir

Get-NetTCPConnection -State Listen -LocalPort 8000,8100,11434,8888 -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort, OwningProcess
py -0p
Get-Command ffmpeg,ffprobe -ErrorAction Stop
```

기존 `wmenc-as-ai`의 실행 기록은 포트 8000을 사용합니다. Windows에서 실제 포트를 확인하고 기존 프로세스를 유지합니다. 새 Core는 `127.0.0.1:8100`에서 실행합니다. 8100이 이미 사용 중이면 새 Core에만 8101을 사용하고 아래 모든 Core 포트와 HTTPS 원본 포트를 함께 바꿉니다. Ollama 11434와 SearXNG 8888은 현재 설정을 사용합니다. [Windows 포트 확인](https://learn.microsoft.com/en-us/powershell/module/nettcpip/get-nettcpconnection?view=windowsserver2025-ps), [SHA-256 확인](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.utility/get-filehash?view=powershell-7)

Core용 Python 3.14 x64와 Windows용 `ffmpeg`, `ffprobe`를 준비합니다. FFmpeg 경로를 추가했다면 PowerShell을 다시 열어 `Get-Command`로 확인합니다. 기존 서버의 Python과 가상환경은 그대로 사용합니다. [Windows Python](https://docs.python.org/3.14/using/windows.html), [FFmpeg 배포 파일](https://ffmpeg.org/download.html)

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item .env.example .env }
notepad .env
```

## 2. Core 환경변수 설정

아래 값을 Core 폴더의 `.env` 편집기에서 설정합니다. 비밀값은 실제 Windows 기존 워커 설정이나 승인된 비밀 저장소에서 읽습니다. 프로세스의 환경변수가 `.env`보다 우선하므로 두 서버를 실행하는 셸이나 서비스 설정을 따로 확인합니다.

| 기존 설정 | Core `.env` | 적용값 |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | `OLLAMA_BASE_URL` | 현재 사용 중인 Windows Ollama 주소. 배포 예시는 `http://192.168.0.198:11434`입니다. |
| `VISION_MODEL` | `OLLAMA_MODEL` | `qwen3-vl:8b-instruct`. 기존 워커 모델과 일치시킵니다. |
| 현재 SearXNG 설정 | `SEARXNG_BASE_URL` | 현재 주소 `http://192.168.0.198:8888`. 웹·이미지·상품 검색의 기존 사용 설정을 적용합니다. |
| `SUPABASE_URL` | `SUPABASE_URL` | Market과 같은 Supabase 프로젝트의 HTTPS 기본 주소 |
| `AI_BACKEND_SECRET` 및 Edge의 `AS_AI_BACKEND_SECRET` | `AI_BACKEND_SECRET` | Edge가 분석 접수에 넣는 기존 비밀값 |
| `AS_AI_CALLBACK_URL` | `AS_AI_CALLBACK_URL` | 기존 HTTPS 주소 `https://<프로젝트>.supabase.co/functions/v1/complete-as-ai-analysis` |
| `AS_AI_CALLBACK_SECRET` | `AS_AI_CALLBACK_SECRET` | 완료 Edge Function에 등록된 기존 콜백 비밀값 |
| Core 모델 동시성 | `WM_AI_MAX_CONCURRENT_CHATS`, `OLLAMA_NUM_CTX` | 각각 `1`, `4096`. 영상은 입력에 따라 컨텍스트를 늘립니다. |
| Core 작업 및 대기 | `AS_AI_MAX_PENDING_JOBS`, `OLLAMA_CHAT_TIMEOUT_SECONDS` | 각각 `2`, `180`. 작업 한도에는 대기·분석·콜백 중인 요청이 포함됩니다. |

같은 Windows 호스트에서 해당 서비스의 루프백 주소가 응답하면 `127.0.0.1`을 Core의 두 백엔드 URL에 사용할 수 있습니다. 기존 Ollama 바인딩과 SearXNG Docker 설정은 유지합니다. `SUPABASE_SERVICE_ROLE_KEY`는 기존 서비스와 Edge에만 둡니다. Core는 첨부파일 읽기에 Edge가 발급한 단기 서명 URL을 사용합니다. `SUPABASE_ENABLED`와 공개 키는 Core의 사용자 컨텍스트 기능 설정입니다. Market A/S 전환에 필요한 서버 간 인증과 독립적입니다.

## 3. 실행 전후 확인

기존 워커의 실제 `.env` 파일을 읽을 수 있으면 아래 명령으로 일치 여부를 점검합니다. 워커가 별도 서비스 환경변수로 실행되는 경우 `--legacy-env` 옵션을 생략하고 실제 실행 설정과 대조합니다.

```powershell
$legacyEnv = Read-Host '기존 A/S 워커의 .env 절대 경로'
.\.venv\Scripts\python.exe -m scripts.check_deployment --port 8100 --legacy-env $legacyEnv --verify-callback
if ($LASTEXITCODE -ne 0) { throw '사전 점검 실패 항목을 확인하세요.' }
.\.venv\Scripts\python.exe -m app --port 8100
```

별도의 PowerShell을 열어 실행 중인 Core를 확인합니다.

```powershell
Set-Location -LiteralPath (Join-Path $env:USERPROFILE 'wmenc-ai-core\2026-12-09')
.\.venv\Scripts\python.exe -m scripts.check_deployment --port 8100 --running
```

사전 점검은 모델 설치 여부, SearXNG `/healthz`, FFmpeg 경로, 비밀값 설정과 포트를 확인합니다. 실행 후에는 로컬 `/health`의 HTTP 200, 워커의 무인증 빈 요청에 대한 HTTP 401, 같은 빈 요청에 로컬 비밀값을 붙였을 때 HTTP 422를 기대합니다. `--verify-callback`은 같은 프로젝트의 HTTPS 콜백에 빈 JSON을 보냅니다. 인증 후 식별자 검증의 HTTP 400 응답이 오면 통과합니다. 콜백 빈 요청은 DB 접근 전 입력 검증에서 종료되며 스크립트는 판정, 상태 코드 또는 오류 종류만 표시합니다.

운영 운용에는 기존 Windows 서비스 관리 방식이나 작업 스케줄러로 Core를 단독 등록합니다. 작업 스케줄러를 쓰면 아래 값을 적용하고 실행 계정의 `.env`, `ffmpeg` 및 `ffprobe` 접근을 확인합니다. 수동으로 확인한 Core 인스턴스를 내린 뒤 등록한 Core를 시작하고 `--running`을 다시 실행합니다.

| 작업 스케줄러 항목 | 설정 |
| --- | --- |
| 프로그램 | 새 배포 폴더 아래 `.venv\Scripts\python.exe`의 절대 경로 |
| 인수 | `-m app --port 8100` |
| 시작 위치 | 새 배포 폴더의 절대 경로 |
| 시작 및 재시작 | 부팅 시 시작, 실패 시 재시작, 장기 실행 시간 제한 해제 |
| 이미 실행 중 | 새 인스턴스 시작 안 함 |

## 4. HTTPS 접수 경로 준비

신규 Core의 공개 호스트는 운영자가 지정한 뒤 확인할 수 있습니다. 기존 HTTPS 프록시에서 새 호스트의 `/analyze-supabase/start` 경로만 Windows의 `http://127.0.0.1:8100`으로 전달합니다. 원본 HTTP의 `Host`를 `127.0.0.1`로 보내고, `X-WMENC-AI-SECRET`과 요청 본문을 전달합니다. 프록시의 요청 헤더 로그에서는 비밀값을 제외합니다. Core 포트는 루프백에 두고 새 호스트의 다른 경로는 404로 처리합니다.

Cloudflare Tunnel이 Core와 같은 Windows 호스트에서 실행된다면 새 **Published application** 호스트에 경로 `^/analyze-supabase/start$`, 서비스 `http://127.0.0.1:8100`, **HTTP Host Header** `127.0.0.1`을 지정합니다. 로컬 관리형 터널은 새 호스트의 전용 규칙을 기존 와일드카드나 마지막 규칙보다 앞에 두고, 같은 호스트의 나머지는 `http_status:404`로 처리합니다. [Cloudflare 라우팅](https://developers.cloudflare.com/tunnel/concepts/routing/), [경로 규칙](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/configuration-file/), [원본 Host 설정](https://developers.cloudflare.com/tunnel/reference/origin-parameters/#httphostheader)

DNS와 TLS 인증서가 준비되면 공개 호스트를 점검합니다. Windows에서 점검한 뒤 가능하면 사외 네트워크에서도 같은 HTTPS 경로를 확인합니다.

```powershell
$coreHttps = (Read-Host '신규 Core HTTPS 기본 주소').TrimEnd('/')
Resolve-DnsName ([uri]$coreHttps).DnsSafeHost
.\.venv\Scripts\python.exe -m scripts.check_deployment --port 8100 --running --https-url $coreHttps --verify-callback
if ($LASTEXITCODE -ne 0) { throw 'HTTPS 및 콜백 실패 항목을 확인하세요.' }
```

공개 `POST /analyze-supabase/start`가 `401`과 `X-WM-AI-Backend: wmenc-ai-core`를 함께 반환하면 새 워커에 도달한 것입니다. `/docs`, `/openapi.json`, `/api/v1/chat` 요청은 거부되어야 합니다. 이 공개 점검에서 워커 비밀값을 보내지 않습니다. HTTP 401에 Core 식별 헤더가 없으면 프록시가 반환한 응답인지, 기존 워커를 가리키는지 확인합니다. HTTP 400 `Invalid host header`는 프록시가 전달하는 원본 `Host` 설정을 점검합니다.

### 접수와 콜백 계약

`analyze-as-issue`는 `AS_AI_BACKEND_URL`에 `/analyze-supabase/start`를 붙이고 `AS_AI_BACKEND_SECRET`을 `X-WMENC-AI-SECRET`으로 보냅니다. 접수 기한 15초 안에 HTTP 202와 `accepted: true`, 동일한 `analysis_id`가 필요합니다. 본문에는 `user_id`, `lease_id`와 필요한 경우 서명 첨부 및 추가 질문 답변이 들어갑니다.

Core는 같은 식별자 3개를 `complete-as-ai-analysis`로 되돌려 보냅니다. 콜백의 같은 헤더에는 `AS_AI_CALLBACK_SECRET`을 사용합니다. 완료는 `raw_result`와 `model`, 실패는 `error_message`를 보냅니다. Edge가 안전 정책을 적용해 최종 `result`를 구성하며, 저장 RPC는 현재 lease를 확인합니다.

## 5. 승인된 환경에서 검증

Windows에서 일반 채팅을 먼저 확인합니다. 기존 워커의 분석이 진행 중이면 같은 GPU를 사용하므로 한가한 시간에 생성 시험을 진행합니다.

```powershell
$core = 'http://127.0.0.1:8100'
$data = @{
    messages = @(@{role='user'; content='안녕, 너는 누구야?'})
    web_search = 'off'
    image_search = 'off'
    product_search = 'off'
}
$body = [System.Text.Encoding]::UTF8.GetBytes(($data | ConvertTo-Json -Depth 6 -Compress))
Invoke-RestMethod -Method Post -Uri "$core/api/v1/chat" -ContentType 'application/json; charset=utf-8' -Body $body
'{"stream":true,"web_search":"off","image_search":"off","product_search":"off","messages":[{"role":"user","content":"Hello. Who are you?"}]}' |
    curl.exe --silent --show-error --no-buffer --header 'Content-Type: application/json' --data-binary '@-' "$core/api/v1/chat"

.\.venv\Scripts\python.exe -m unittest discover -s tests
```

웹·이미지·상품 검색은 아래 경로에서 실제 SearXNG 응답을 확인할 수 있습니다. SearXNG 상태 점검에 통과한 상태에서 결과가 없으면 검색별 오류 코드나 `failed_engines`를 확인합니다.

```powershell
$query = [uri]::EscapeDataString('샤워기 호스')
Invoke-RestMethod -Uri "$core/api/v1/search/web?query=$query"
Invoke-RestMethod -Uri "$core/api/v1/search/images?query=$query"
Invoke-RestMethod -Uri "$core/api/v1/search/products?query=$query"
```

Market 앱 검증은 연결된 별도 테스트 프로젝트에서 먼저 진행합니다. 별도 프로젝트가 없으면 전환 승인을 받은 직후 운영 테스트 계정으로 아래 항목을 소량 검증합니다. 실제 접수와 최종 저장 결과를 각각 확인합니다. 오래 걸리는 과부하·만료 시험은 격리 환경에서 실행합니다.

| 항목 | 확인 방법과 통과 기준 |
| --- | --- |
| 일반 AI 채팅 | 위 요청에서 JSON `answer`가 오고 스트리밍은 `delta` 후 `done`이 옵니다. |
| 앱 텍스트 A/S | 승인 계정으로 샤워기 호스 연결부 누수 등 낮은 위험의 증상만 입력합니다. 202 접수 후 앱에 진단과 검증된 가이드 또는 안전한 안내가 표시됩니다. |
| 사진 A/S | 개인정보가 없는 사진 1장을 첨부합니다. 첨부가 열리고 사진에서 관찰할 수 있는 단서가 결과에 반영됩니다. |
| 동영상 A/S | 개인정보가 없는 짧은 MP4 영상을 첨부합니다. 프레임 추출과 진단이 끝나고 앱에 완료로 표시됩니다. |
| 추가 확인 질문 | 위치·증상이 모호한 입력에서 추가 질문과 선택지를 확인하고 하나를 고릅니다. 선택 내용이 후속 분석에 반영됩니다. |
| v3 저장 | 새 요청이 `completed`가 되고 그 행의 `result.schema_version`이 `3`입니다. |
| 주변 구매처 및 수리업체 | 본인의 `user_homes`가 있는 계정으로 완료 결과에서 두 종류를 각각 엽니다. 허용된 `purchase_search`와 `service_search`가 기존 `nearby-as-places` 및 Kakao 결과로 이어집니다. 충분한 근거가 있는 완료 사례를 선택합니다. |
| 기존 A/S 기록 | 전환 전에 저장된 본인 기록을 앱에서 다시 엽니다. 접근 권한과 기존 결과 표시를 확인합니다. |
| 채팅과 A/S 동시 요청 | 채팅 생성 중 A/S를 접수하고 접수가 15초 이내인지 확인합니다. A/S가 모델 슬롯을 기다렸다가 처리되는지, A/S 처리 중 채팅을 먼저 거절한 경우 슬롯이 비면 재시도 가능한지 확인합니다. |
| 대기와 작업 만료 | 격리 환경에서 다른 계정의 분석도 보내 슬롯 대기와 한도 초과 429를 확인합니다. Core 분석 기한에 실패 콜백이 오는지, 10분을 넘긴 lease의 완료가 거부되고 앱의 기존 재시도가 새 lease를 받는지 확인합니다. |

v3 확인에는 대상 행의 상태와 버전만 보는 조회를 사용할 수 있습니다. UUID는 승인된 테스트 요청의 값으로 바꿉니다.

```sql
select status, result->>'schema_version' as schema_version, completed_at
from public.as_ai_analyses
where id = '<테스트-분석-UUID>'::uuid;
```

새 Core는 작업 접수부터 분석까지 최대 480초를 사용합니다. 콜백 자체는 최대 3회, 시도당 15초와 총 재시도 대기 6초입니다. 운영 lease의 10분은 Edge가 작업을 확보할 때 시작합니다. 앱에서 `processing`이 지속되면 접수, 모델 대기, 생성, 콜백 상태를 순서대로 확인합니다. 여러 분석을 검사할 때는 접수, 완료 또는 실패까지 걸린 시간을 각각 기록합니다.

## 6. 운영 전환과 롤백

1. 기존 `AS_AI_BACKEND_URL`의 전체 기본 주소를 승인된 배포 기록에 남깁니다. 기존 Windows 워커의 리스너, 상태 요청 및 실제 HTTPS 경로를 확인합니다. 가능하면 기존 워커에 접수된 분석을 완료한 뒤 전환합니다. 기존 프로세스와 HTTPS 라우트는 롤백에 사용합니다.
2. 신규 Core의 지속 실행, HTTPS 라우팅과 콜백 점검을 통과한 뒤 운영 전환 승인을 받습니다. 승인 후 Supabase Dashboard의 **Edge Functions → Secrets**에서 `AS_AI_BACKEND_URL` 값만 `$coreHttps`의 값으로 바꿉니다. 값에는 `https://`와 호스트를 넣고 `/analyze-supabase/start`는 Edge가 붙입니다. 저장한 Secret은 배포된 Edge에 적용됩니다. [Supabase Edge Secrets](https://supabase.com/docs/guides/functions/secrets)
3. 승인된 계정으로 텍스트 A/S부터 접수해 접수 202, 앱 완료, v3 저장을 확인합니다. 이어서 사진·영상·추가 질문·주변 검색을 확인합니다. 접수 오류, 콜백 인증 실패, 완료 행 누락이나 비정상 지연이 보이면 즉시 복구합니다.
4. **롤백은 같은 Secrets 화면에서 `AS_AI_BACKEND_URL`을 기록한 기존 HTTPS 기본 주소로 되돌립니다.** 앱에서 새로 요청한 테스트 분석이 기존 워커에서 완료되는지 확인합니다. 이미 새 Core가 접수한 작업은 완료 또는 만료까지 관찰합니다. 만료·실패 건은 앱의 재시도로 새 lease를 받습니다. 같은 요청을 두 워커에 수동으로 다시 보내면 모델 작업이 중복될 수 있습니다.

기존 워커를 포트 8000으로 확인한 경우 Windows에서 아래 명령으로 롤백 경로를 점검합니다. 로컬은 HTTP 200, 기존 HTTPS는 비밀값이 없는 합성 요청에 HTTP 401을 기대합니다.

```powershell
$oldAsHttps = (Read-Host '기록해 둔 기존 A/S HTTPS 기본 주소').TrimEnd('/')
curl.exe --silent --show-error --connect-timeout 5 --max-time 10 --output NUL --write-out '%{http_code}\n' http://127.0.0.1:8000/health
'{"analysis_id":"00000000-0000-4000-8000-000000000001","user_id":"00000000-0000-4000-8000-000000000002","lease_id":"00000000-0000-4000-8000-000000000003","description":"cutover probe"}' |
    curl.exe --silent --show-error --connect-timeout 5 --max-time 10 --output NUL --write-out '%{http_code}\n' --header 'Content-Type: application/json' --data-binary '@-' "$oldAsHttps/analyze-supabase/start"
```

CLI로 전환 또는 롤백할 때는 해당 조치의 승인을 받은 뒤 로그인된 관리용 PowerShell에서 `AS_AI_BACKEND_URL` 하나만 지정합니다.

```powershell
$projectRef = Read-Host '운영 Supabase Project Ref'
$coreHttps = (Read-Host '점검을 통과한 신규 Core HTTPS 기본 주소').TrimEnd('/')
$oldAsHttps = (Read-Host '기록해 둔 기존 A/S HTTPS 기본 주소').TrimEnd('/')
```

```powershell
# 전환할 때 실행
supabase secrets set "AS_AI_BACKEND_URL=$coreHttps" --project-ref $projectRef
```

```powershell
# 복구할 때 실행
supabase secrets set "AS_AI_BACKEND_URL=$oldAsHttps" --project-ref $projectRef
```

## 7. GitHub SQL과 운영 DB의 차이

운영 값은 2026년 12월 9일 운영자 확인을 기준으로 합니다. GitHub 값은 Market 커밋 `1b7ddbd`에서 읽었습니다.

| 항목 | Market `1b7ddbd` SQL | 실제 운영 DB |
| --- | --- | --- |
| `as_ai_analyses_result_schema_check` | `20261020010000_as_ai_contract_v2.sql`에서 완료 결과 v1·v2 허용 | v1·v2·v3 허용 |
| `complete_as_ai_analysis` | `20261102000000_as_ai_async_processing.sql`에서 v1·v2 허용 | v1·v2·v3 허용 |
| 분석 lease | 10분 | 10분 |
| 일일 분석 한도 | 최근 24시간 완료 5회 | 개발 테스트용 100회 |
| 완료 결과 | 해당 없음 | v1 7건, v2 49건, v3 62건 |

기존 보고서의 `INVALID_ANALYSIS_RESULT`는 당시 GitHub SQL 조건으로 재현한 결과입니다. 운영 DB의 v3 저장 경로는 운영자가 확인했습니다. 전환 작업은 Edge의 `AS_AI_BACKEND_URL`에 한정하고, 전환 후에는 새 Core에서 발생한 개별 요청의 저장을 확인합니다. [기존 통합 검증 보고서](../reports/as-consolidation-2026-12-09.md)
