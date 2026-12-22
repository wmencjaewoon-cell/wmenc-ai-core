# Windows Threads 운영 가이드

기존 Core의 단일 Uvicorn 프로세스, 8100 포트, Ollama, Web 프록시와 Supabase Auth를 사용한다. 외부 Threads 소스 폴더와 별도 서비스가 필요 없다. 설정을 켜기 전에는 DB 접속이나 자동화 작업이 없다. 개발 단계에서 실계정 댓글 게시와 운영 SQL 적용을 수행하지 않았다.

## 1. 사전 확인

1. 기존 Windows Core 작업 계정과 토큰 파일 소유자를 확인한다. 이전 독립 스크립트의 예약 실행과 겹치지 않도록 운영 전 동시 실행 여부를 확인한다. 원본 폴더와 토큰을 삭제하지 않는다.
2. Meta 앱 대시보드에서 회사 Threads 계정 ID, 앱 ID와 실제 승인 범위를 확인한다. 키워드 검색, 공개 글 응답, 자동화 및 업무 데이터 보관 목적이 승인됐는지 확인한다. 권한 목록만으로 자동 영업 댓글이 허용된다고 판단하지 않는다.
3. 계정이 고객용 Web 로그인과 같은 Supabase 프로젝트에 있는지 확인한다. 초기 관리자의 Supabase Auth 사용자 UUID를 로컬에서 확인한다. 비밀값과 실제 계정 정보를 이슈, Git, 채팅, 화면 캡처에 넣지 않는다.
4. Windows에서 Core 실행 계정으로 아래 명령을 실행한다. 응답에는 토큰 원문을 표시하지 않는다.

```powershell
$tokenPath = Join-Path $env:LOCALAPPDATA "WMENC\threads_token.json"
Test-Path -LiteralPath $tokenPath
if (Test-Path -LiteralPath $tokenPath) {
    $record = Get-Content -LiteralPath $tokenPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $record.token_kind
    [DateTimeOffset]::FromUnixTimeSeconds([long]$record.expires_at).ToLocalTime()
    $record.scopes
    Remove-Variable record
    icacls (Split-Path -Parent $tokenPath)
}
```

기존 장기 토큰 JSON의 access_token, user_id, token_kind, expires_at을 검사한다. 자동 갱신에는 obtained_at도 필요하다. Core와 기존 실행 계정이 다르면 THREADS_TOKEN_FILE에 이전 파일의 절대 경로를 명시한다. 배포 폴더 밖에 두고 운영 계정과 지정 관리자만 읽도록 폴더 ACL을 제한한다. 교체에는 임시 파일 생성과 이름 변경 권한도 필요하다. 파일은 기존 호환용 평문 JSON이므로 보호된 볼륨과 암호화된 백업을 사용한다.

## 2. 별도 검토가 필요한 Supabase 설치

먼저 별도 검증 프로젝트에서 [supabase-threads.sql](supabase-threads.sql)을 검토한다. 운영 적용은 별도 승인 후 진행한다. 기존 public 업무 테이블과 사용자 RLS는 변경하지 않는다. 마이그레이션은 신규 설치용이며 한 번만 적용한다. 이미 wm_threads 또는 wm_threads_runtime이 존재하면 덮어쓰지 말고 소유자와 버전을 확인한다.

1. SQL은 전용 wm_threads 스키마와 테이블 13개, 기본 로그인 불가 역할 wm_threads_runtime을 만든다. auth.users는 관리자 UUID 외래키로만 사용한다. Data API의 공개 스키마 목록에 추가하지 않는다.
2. 승인된 DB 관리자가 아래 자리표시자를 실제 값으로 대체해 운영할 Threads 계정 한 개와 owner 한 명을 등록한다. 계정 ID에는 사용자명 대신 Meta가 반환한 숫자 ID 문자열을 사용한다. settings의 초기값은 semi_auto와 자동화 중지다.

```sql
begin;
insert into wm_threads.accounts (id) values ('<THREADS_USER_ID>');
insert into wm_threads.settings (account_id) values ('<THREADS_USER_ID>');
insert into wm_threads.members (account_id,user_id,role)
values ('<THREADS_USER_ID>','<SUPABASE_OWNER_UUID>'::uuid,'owner');
commit;
```

3. DB 관리자가 허용된 보안 채널에서 전용 역할에 강한 비밀번호를 설정한다. psql의 숨김 입력 명령은 아래와 같다. 비밀번호를 SQL 본문에 넣지 않는다.

```text
\password wm_threads_runtime
```

4. 비밀번호 설정 후 관리자가 역할의 로그인을 허용한다.

```sql
alter role wm_threads_runtime login;
select rolname,rolsuper,rolbypassrls from pg_roles where rolname='wm_threads_runtime';
select count(*) as rls_tables from pg_class
where relnamespace='wm_threads'::regnamespace and relkind='r' and relrowsecurity;
```

rolsuper와 rolbypassrls가 모두 false, rls_tables가 13인지 확인한다. 역할에 데이터베이스 CONNECT와 실제 사용 스키마 권한이 있는지 확인한다. 기존 업무 테이블이나 public 함수에 대한 PUBLIC 기본 권한도 별도 검토한다. 권한 부여 문제를 해결하기 위해 postgres, service_role 또는 테이블 소유자 계정을 Core에 넣지 않는다.

Core는 Supabase 인증을 통과한 사용자 UUID로 멤버십을 검사한다. DB에서 현재 역할과 연결된 회사 계정 외 행에는 RLS가 적용된다. 업무 역할은 브라우저의 사용자 JWT를 재사용하지 않는다. 역할 하나에 회사 계정 하나만 연결하며 여러 회사 계정을 병행하는 구조는 별도 설계가 필요하다.

DB 연결은 [Supabase 직접 연결 또는 세션 풀러](https://supabase.com/docs/guides/database/connecting-to-postgres)를 사용한다. 작업 선점에 세션 수준 잠금을 사용하므로 트랜잭션 풀러는 사용할 수 없다. Windows에서 DB 호스트의 인증서와 이름이 검증되어야 한다. 필요하면 프로젝트 CA를 신뢰 저장소에 설치한다. SSL 검증 해제 옵션은 사용하지 않는다.

## 3. 배포와 환경변수

검증된 커밋이 별도로 승인되어 원격에 올라간 뒤 기존 Windows 배포 폴더에서 실행한다. 작업 중인 변경과 현재 커밋을 먼저 확인한다. 미커밋 내역이 있으면 덮어쓰지 않는다. 기존 실행 프로세스를 중복 기동하지 않는다.

```powershell
git status --short
git rev-parse HEAD
git pull --ff-only
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

기존 .env의 다른 설정을 유지한다. 아래는 예시다. 프로세스 환경변수가 .env보다 우선한다. 비밀값은 Windows에서만 입력한다. .env는 Git 외부 비밀 설정으로 관리하고 접근 권한을 제한한다.

```dotenv
WM_AI_THREADS_ENABLED=true
WM_AI_THREADS_WORKER_ENABLED=false
WM_AI_THREADS_PUBLISH_ENABLED=false
WM_AI_THREADS_AUTO_PUBLISH_ENABLED=false
WM_AI_THREADS_DATABASE_URL=postgresql://wm_threads_runtime:<URL_ENCODED_PASSWORD>@<DB_HOST>:5432/postgres
WM_AI_THREADS_SSL_CA_FILE=
THREADS_EXPECTED_USER_ID=<THREADS_USER_ID>
THREADS_TOKEN_FILE=
THREADS_APP_ID=<THREADS_APP_ID>
THREADS_APP_SECRET=
THREADS_REDIRECT_URI=
THREADS_API_VERSION=v1.0
THREADS_API_TIMEOUT_SECONDS=20
WM_AI_THREADS_IDLE_SECONDS=30
WM_AI_THREADS_NUM_PREDICT=768
WM_AI_THREADS_TEMPERATURE=0.3
WM_AI_THREADS_TOKEN_REFRESH_DAYS=10
WM_AI_THREADS_MAX_PENDING_JOBS=20
```

- 세션 풀러 사용자명은 프로젝트의 Connect 패널에 맞춰 wm_threads_runtime.프로젝트참조값 형식으로 설정한다. URL에는 추가 쿼리나 프래그먼트를 넣지 않는다.
- Windows에서 프로젝트 CA가 필요하면 위 빈 줄을 다음 설정으로 바꾼다.

  ~~~dotenv
  WM_AI_THREADS_SSL_CA_FILE=C:\wm-ai\prod-ca-2021.crt
  ~~~

  Core 실행 계정이 읽을 수 있는 PEM 형식 CA 인증서의 절대 경로를 사용한다. Threads DB 연결 풀에서만 기본 신뢰 목록에 인증서를 추가하며 서버 인증서와 호스트 이름 검증을 유지한다. 생략하거나 비워 두면 기존 기본 신뢰 목록을 사용한다. 테스트 셸에서 임시 설정한 SSL_CERT_FILE은 다른 서비스에 영향을 주지 않도록 운영 환경에 복사하지 않는다. 설정 또는 파일 교체 후 Core를 재시작하고 로그인한 관리자로 GET /api/v1/web/threads/me를 확인한다. 503 threads_db_ca_invalid이면 경로, 파일 읽기 권한과 PEM 형식을 확인한다. [Python SSLContext 문서](https://docs.python.org/3/library/ssl.html#ssl.SSLContext.load_verify_locations)
- 기존 SUPABASE_ENABLED와 WM_AI_WEB_TEST_ENABLED, 프로젝트 URL, 공개 키 및 Web 허용 정책을 유지한다. 테스트 허용 목록 모드라면 owner도 Web 허용 목록에 포함한다.
- 기존 장기 토큰 검증에는 새 OAuth 시크릿이 필요 없다. 앱 ID를 설정하면 Meta가 반환한 앱 ID까지 확인한다. Web에서 OAuth를 새로 시작할 때만 앱 ID, 앱 시크릿, 승인된 정확한 HTTPS 복귀 주소가 모두 필요하다.
- 복귀 주소의 경로는 /api/v1/web/threads/oauth/callback이다. Meta 앱의 허용 주소와 정확히 일치하고 실제 Core에 전달되는 주소를 사용한다. OAuth state와 code는 일시적인 값이다. 쿼리, 응답, Authorization, Meta 디버그 URL이 프록시 로그에 남지 않도록 확인한다. 기존 도메인과 터널은 자동 변경하지 않는다.
- [.env.example](../.env.example)의 Threads 스위치는 기본 false다. 모델명과 동시 실행 제한은 기존 Core 설정을 사용한다. 8GB GPU에서는 모델 동시 실행 1, Uvicorn 단일 워커를 유지한다.

기존 Windows 시작 작업을 통해 Core를 재시작한다. 수동 기동 환경에서만 아래 명령을 사용한다.

```powershell
.\.venv\Scripts\python.exe -m app --port 8100 --log-dir "$env:LOCALAPPDATA\WMENC\core-logs"
```

## 4. 쓰기 범위를 단계별로 확인

먼저 시범용 데이터로 Ollama만 점검한다. 아래 명령은 Meta, Supabase 및 토큰 파일에 접근하지 않는다.

```powershell
.\.venv\Scripts\python.exe -m scripts.verify_threads_ai
```

1. Core /health와 기존 채팅, A/S를 확인한다. [API 계약](threads-api.md)에 따라 비로그인, 일반 사용자, 소유자의 /me가 각각 401, 403, 200인지 확인한다.
2. worker, publish, auto_publish를 모두 끈 상태로 owner가 POST /account/verify를 호출한다. Meta의 me와 debug_token만 조회하고 연결 상태를 업무 DB에 기록한다. Windows 파일의 소유 계정 및 앱 ID를 확인한다.
3. 별도 검증 환경에서 worker만 켜고 재시작한다. 연결된 계정은 주기적 토큰 확인과 갱신이 시작될 수 있다. POST /search를 실행해 검색, 중복 제거, AI 판단 및 초안을 확인한다. 실제 게시 경로는 계속 차단된다.
4. 반자동 상태로 키워드를 등록하고 자동화를 시작한다. 브라우저를 닫고 다음 검색 후 다시 열어 작업 이력과 예약 시각을 확인한다. 모드 또는 프롬프트 변경 시 다시 시작해야 한다.
5. 수동 게시 허용과 완전자동 게시 허용은 각각 별도 운영 승인이 필요하다. 승인 전에는 두 게시 스위치를 false로 유지한다. 실제 게시 대신 로컬 통합 테스트로 두 흐름을 확인할 수 있다. 이미 활성화한 자동 작업은 재시작 시 복원되므로 게시 스위치를 변경하기 전 자동화를 정지하고 미처리 작업을 확인한다.

## 5. 정책과 복구

- 검색은 threads_basic과 threads_keyword_search를 검사한다. 운영 게시에는 threads_content_publish, threads_manage_replies, threads_read_replies도 확인한다. [Meta OAuth](https://developers.facebook.com/documentation/threads/get-started/get-access-tokens-and-permissions), [장기 토큰 갱신](https://developers.facebook.com/documentation/threads/get-started/long-lived-tokens), [게시 제한](https://developers.facebook.com/documentation/threads/overview), [게시 상태](https://developers.facebook.com/documentation/threads/troubleshooting)를 운영 시 다시 확인한다.
- 자동화는 한 번에 하나의 키워드를 순환한다. 공용 GPU에 고객 요청이 들어오면 진행 중인 Threads 추론을 취소하고 뒤로 미룬다. GPU가 즉시 비워지는지는 실제 서버에서 확인한다. 읽기 오류는 제한적으로 재시도한다. 인증 오류는 자동화를 일시 정지한다.
- 자동 게시 대상은 자동화로 수집한 24시간 이내 게시글 중 명시적 업체·견적 요청, candidate, 소속 표시와 표현 검사 등을 통과한 글이다. 검토 필요, 불확실한 답글 이력, 변경된 원문, 권한 부족, 최근 7일 같은 작성자 또는 동일 댓글 등은 게시하지 않는다. Meta가 해당 원문과 답글을 API로 조회할 수 없는 경우도 포함한다. 이 조건이 Meta의 영업 자동화 승인을 대체하지 않는다.
- 댓글 게시 전 컨테이너 ID와 게시 의도를 먼저 저장한다. 생성 후 약 30초 대기한다. publishing 상태에서 통신이 끊기면 uncertain으로 전환한다. 해당 작업은 retry 금지다. reconcile로 같은 컨테이너를 조회하고 확정할 수 없으면 실제 계정에서 직접 확인한다. 새 컨테이너로 반복 전송하지 않는다.
- Web의 stop은 자동 예약만 중지한다. 전체 긴급 정지는 worker, publish, auto_publish 스위치를 모두 끄고 Core를 재시작한다. 이미 전송한 댓글은 삭제되지 않는다. disconnect 또한 원격 앱 철회나 로컬 파일 삭제를 수행하지 않는다.
- worker는 6시간 간격으로 만료된 게시글 원문, 작성자, 링크, 분석 문장과 초안을 비운다. 기본 보존 기간은 30일이다. 중복 방지용 식별자와 작업·감사 메타데이터는 남는다. worker 중지 기간에는 정리가 지연된다. 추가 삭제 요구 및 보존 정책은 운영자가 별도 관리한다.
- 오류 확인은 GET /automation/status, /logs, /jobs, /publications와 기존 Core 운영 로그를 사용한다. 토큰 파일을 터미널로 출력하지 않는다. 서비스가 비활성화되면 환경변수 유효성, 서비스 계정, 실제 작업 경로, 보호 파일 권한을 확인한다.
- 롤백은 WM_AI_THREADS_ENABLED=false와 기존 커밋의 독립 배포본으로 진행한다. 업무 테이블을 삭제하지 않는다. 이전 독립 스크립트의 JSONL은 자동 이관되지 않는다. 전환 전 과거 게시 이력을 대조하고 운영 계정 중복 실행을 차단한다.

## 6. 격리 검증

Python 단위 테스트와 별도로 Mac 또는 Linux에서 PostgreSQL 17의 initdb, pg_ctl 경로를 지정해 실행한다. 임시 클러스터와 Unix 소켓만 사용한다. 실제 Meta, Supabase Auth, Ollama 호출은 모두 모의 응답으로 대체한다.

```sh
.venv/bin/python tests/check_threads_db.py --pg-bin "$(pg_config --bindir)"
node --disable-warning=ExperimentalWarning tests/check_market_edge_contract.mjs ../market/interior-market
```
