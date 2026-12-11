# WM AI Core 날씨·뉴스·복합 채팅 검증

2026년 12월 11일 한국 표준시 기준입니다. Mac의 격리된 Core에 HTTP로 요청하고 Windows Ollama 0.40.21의 `qwen3-vl:8b-instruct`와 Windows SearXNG를 사용했습니다. 운영 HTTPS 웹 로그인과 유효한 기상청·카카오 인증은 이번 검증 환경에서 사용할 수 없었습니다.

## 기상청 실패 원인과 적용 내용

격리 Core에는 `KMA_SERVICE_KEY`가 없어 현재 관측과 향후 예보를 `unconfigured`로 반환했습니다. 당일 부산 날씨의 대체 검색에서도 날짜와 지역이 확인되는 기상청 자료를 확보하지 못해 `freshness_unverified`로 종료했습니다. 운영 Windows의 키 설정, 활성화 상태, 단기·중기 승인은 이번 요청으로 확인할 수 없었습니다.

Mac에서 인증키를 보내지 않고 공식 HTTPS에 요청했을 때 여섯 경로 모두 HTTP 401이었습니다. 제공자 오류 코드가 포함되지 않았습니다. HTTPS 응답을 확인한 시간은 초단기실황 0.122초, 초단기예보 0.121초, 단기예보 0.119초, 중기전망 0.065초, 중기육상 0.088초, 중기기온 0.090초였습니다. 유효한 키를 사용한 실데이터와 계정별 호출 한도는 미검증입니다.

- 단기와 중기는 각자 활용 승인이 필요하며 같은 계정의 일반 인증키를 사용합니다. 설정값의 퍼센트 인코딩을 한 번만 해제하고 HTTP 클라이언트가 쿼리를 인코딩합니다. JSON·XML의 제공자 코드와 실제 HTTP 상태를 분리합니다. `20`은 활용 승인 확인, `30`은 키 등록 여부 확인, `22`는 호출 한도, `03`은 자료 없음에 해당합니다. HTTPS URL에 들어가는 키는 로그에서 필터링합니다. [단기 조회서비스](https://www.data.go.kr/data/15084084/openapi.do) · [중기 조회서비스](https://www.data.go.kr/data/15059468/openapi.do)
- 단기는 02·05·08·11·14시 발표분의 글피와 17·20·23시 발표분의 그글피까지 처리합니다. 그글피는 3시간 간격입니다. 중기는 11월 26일 18시 이후 18시 1회 발표를 적용합니다. 상세 중기 서비스의 11일차 안내와 별도로 공개 REST 활용가이드의 날짜별 필드는 발표일 기준 5~10일 후까지입니다. 5~7일 후는 오전·오후, 8~10일 후는 하루 확률을 표시합니다. [단기 공식 활용가이드](https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_000000007732424&fileDetailSn=1) · [중기 공식 활용가이드](https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_000000007776938&fileDetailSn=1) · [기상청 상세 중기예보 공지](https://www.kma.go.kr/kma/ext/noti.jsp?bid=noti&mode=view&num=72)
- 발표가 늦으면 이전 공개 자료를 조회하고 실제 발표 시각을 같이 반환합니다. 중기는 공공 REST의 24시간 조회 가능 범위를 지킵니다. 경계를 막 넘긴 경우 직전 성공 자료가 캐시에 있을 때 15분 이내로 제한해 반환합니다. 캐시는 격자·구역·발표분별이며 동시 조회를 공유합니다. Core의 한도는 프로세스당 4건 병렬, 분당 60회, 각 서비스 하루 10,000회입니다. 기상청의 계정별 초당 허용치는 확인하지 못했습니다.
- 상세 주소와 정확한 좌표는 날씨 응답·진단에 기록하지 않습니다. 부산 단기 대표 격자 `(98, 76)`와 중기 육상 `11H20000`, 기온 `11H20201`을 검사했습니다. 양산 덕계동 격자는 `(99, 80)`입니다. 공사 일정에는 검증된 강수 확률이 있을 때 후보일을 제시합니다. 자료가 없으면 일정 추천을 보류하고 작업 전 확인 사항을 안내합니다. [기상청 지역표 및 기존 검증](kma-weather-validation-2026-12-11.md)

## Windows SearXNG 실측

`/config`는 HTTP 200이었고 뉴스 카테고리에 Bing News, Brave News, Google News, DuckDuckGo News, Reuters, Wikinews가 활성화돼 있었습니다. 엔진별 조회에 `engines`를 사용해 한 엔진씩 요청했습니다.

| 엔진 | 전체 시간 | 실제 결과 |
| --- | ---: | --- |
| `duckduckgo news` | 0.019초 | 0건, `Suspended: access denied` |
| `google news` | 0.020초 | 0건, `Suspended: access denied` |
| `reuters` | 0.155초 | 0건, `HTTP error`. 외부 HTTP 숫자 코드는 응답에 없었고 묶음 검색에서는 일시 중지도 확인 |
| `bing news` | 0.580초 | 7건, 발행일 필드 0건. 별도 인테리어 묶음 검색에서 파싱 오류 관측 |
| `brave.news` | 0.496초 | 17건, 발행일 필드 0건 |
| `wikinews` | 묶음 검색 | 연동 검색의 건축 후보 2건과 경제 후보 5건 |

동일한 건축 검색어에서 `time_range=day` 적용 시 후보는 61건에서 10건, 발행일 필드가 있는 후보는 2건에서 0건으로 줄었습니다. 경제 검색에서는 각각 19건에서 10건, 5건에서 0건으로 줄었습니다. 이 검증에서 CAPTCHA나 타임아웃은 세 엔진의 실패 사유로 관측되지 않았습니다. Reuters의 외부 세부 상태와 Bing 응답 형식이 깨진 위치는 Windows 컨테이너 로그가 필요합니다.

Core는 날짜 필터 없이 뉴스 카테고리를 검색하고, 후보가 부족하면 관련 검색어로 뉴스와 일반 카테고리를 한 번 더 요청합니다. 발행일·판본 날짜·사건일을 검증하고 메뉴만 있는 문서, 언론사명뿐인 제목, 반복 기사를 제거합니다. 공개 메타데이터와 국토교통부 RSS·보도자료, 공개 이용 표시를 확인한 정책브리핑 본문을 보완 자료로 씁니다. 기업 이용이 제한된 SBS·연합뉴스 RSS는 자동 수집 대상에서 제외했고, 연합뉴스·파이낸셜뉴스는 이용 정책에 따라 뉴스 콘텐츠 수집에서 제외했습니다. [SBS RSS 이용 안내](https://news.sbs.co.kr/news/rss.do) · [연합뉴스 RSS](https://www.yna.co.kr/rss/index) · [연합뉴스 저작권 규약](https://www.yna.co.kr/policy/copyright) · [파이낸셜뉴스 저작권 규약](https://www.fnnews.com/userinfo/copyright) · [정책브리핑 저작권 정책](https://www.korea.kr/guide/copyRight.do)

외부 원문 요청은 승인된 HTTPS 호스트·경로, 공개 DNS 주소와 원래 호스트의 TLS 검증을 사용합니다. 리디렉션마다 다시 확인하며 robots 규칙과 응답 크기·시간·건수 제한을 적용합니다. 초기 Windows 모델 실측에서 출처에 없는 사건·인물 설명이 나왔습니다. 최종 뉴스 답변은 확인된 제목·요약·날짜를 서버에서 직접 렌더링합니다.

## 실제 API 질문과 응답

첫 응답 시간은 첫 NDJSON `delta`까지, 전체는 마지막 이벤트까지의 클라이언트 실측입니다. 직접 응답의 첫 `delta`는 모델 토큰 시간이 아닙니다. HTTP 200은 Core가 요청에 응답했다는 뜻이며 실제 관측이나 업체 검색 결과의 성공 여부는 도구 상태로 판정했습니다.

| 질문 | HTTP | 첫 응답 (초) | 전체 (초) | 확인한 결과 |
| --- | ---: | ---: | ---: | --- |
| 지금 부산 날씨 | 200 | 0.810 | 0.811 | `unconfigured`, 대체 웹 근거 없음. 수치 없음 |
| 내일 부산 날씨 | 200 | 0.002 | 0.002 | `unconfigured`, 예보 미검증 |
| 모레 부산 날씨 | 200 | 0.002 | 0.002 | `unconfigured`, 예보 미검증 |
| 글피 부산 날씨 | 200 | 0.001 | 0.002 | `unconfigured`, 예보 미검증 |
| 다음 주 부산 날씨 | 200 | 0.002 | 0.002 | `unconfigured`, 예보 미검증 |
| 앞으로 10일간 부산 날씨 | 200 | 0.001 | 0.002 | `unconfigured`, 예보 미검증 |
| 내일 양산 덕계동 날씨 | 200 | 0.002 | 0.002 | 지역명 확인, `unconfigured` |
| 오늘 뉴스 | 200 | 2.121 | 2.121 | 발행일 확인 7건, 검색 `partial` |
| 오늘 건축 뉴스 | 200 | 5.694 | 5.695 | 발행일 확인 1건, 검색 `partial` |
| 오늘 경제 뉴스 | 200 | 3.755 | 3.756 | 발행일 확인 5건, 검색 `partial` |
| 최근 인테리어 뉴스 | 200 | 1.876 | 1.876 | 발행일과 관련성을 함께 확인한 후보 0건, `freshness_unverified` |
| 오늘 부산 날씨와 건축 뉴스 | 200 | 1.259 | 1.260 | 날씨 `unconfigured`와 당일 건축 기사 1건을 함께 반환 |
| 내일 부산 날씨와 공사 주의점 | 200 | 0.002 | 0.002 | 예보 미확보 안내와 시방서·특보 확인 등 일반 준비 사항 |
| 다음 주 부산 날씨를 보고 공사 일정 추천 | 200 | 0.002 | 0.002 | 예보 미확보를 명시하고 작업 후보일을 제시하지 않음 |
| 샤워기 호스 교체 사진과 우리 집 주변 구매처 | 200 | 0.014 | 0.015 | 검토 가이드 7단계, 사진 3장. 집 주변 도구만 로그인 필요 |
| 올해 며칠 남았어 | 200 | 0.002 | 0.002 | 12월 31일까지 오늘 제외 20일, 오늘 포함 21일 |
| 120,000원에서 15% 할인 | 200 | 0.001 | 0.002 | 102,000원, 할인액 18,000원. JSON·NDJSON 값 일치 |
| 84제곱미터는 몇 평이고 필요한 자재는 얼마야 | 200 | 1.229 | 2.941 | 계산 결과 25.41평과 자재 사양 추가 요청. 모델 예시에도 평수 표현이 나올 수 있음 |
| 우리 집 주변 철물점 | 401 | — | 0.002 | `auth_required`, 로그인 없는 집 조회 차단 |
| 샤워기 호스 교체 방법 | 200 | 0.003 | 0.004 | 검토 가이드 7단계와 완료 확인·중단 조건 |
| 안녕, 너는 누구야 | 200 | 0.482 | 1.834 | 실제 Ollama가 “우명건축의 AI 어시스턴트인 WM AI”로 소개 |
| 같은 문장 12번 반복 요청 | 200 | 0.348 | 0.861 | NDJSON `done_reason=repetition`, `completion_status=incomplete` |
| 샤워기 호스 온라인 구매처 | 200 | 0.323 | 0.324 | 상품 후보 5건, 상품 검색 `partial` |

일반 뉴스에는 SBS 12시 뉴스, 건축 뉴스에는 강원 철도사업 국가계획 반영 보도, 경제 뉴스에는 정책브리핑의 민생 예산 자료가 포함됐습니다. 경제 카드의 정책브리핑 자료는 12월 11일 10시 54분 발행으로 표시됐습니다. 사진 요청은 제조사 자료에서 확인된 이미지 ID를 교체 및 확인 단계에 연결했습니다. [SBS 12시 뉴스](https://news.sbs.co.kr/news/endPage.do?news_id=N1008888623) · [MBN 강원 철도사업 보도](https://www.mbn.co.kr/news/society/5235816) · [정책브리핑 민생 예산](https://www.korea.kr/news/policyNewsView.do?newsId=148977643) · [로얄앤코 교체 가이드](https://mall.iroyalbath.com/board/view?id=magazine&seq=1339)

## 모의 테스트와 호환성

- Python 테스트 240개와 Market Edge v3 완료 콜백·주변 검색 호환성 검사가 통과했습니다. Edge 검사는 정상·거부 응답을 사용하는 로컬 계약 검사입니다.
- 기상청 모의 응답으로 부산 단기·중기 통합 10일, 18시 발표 전환, 게시 지연, 이전 발표 캐시, 한국 표준시 자정·월말·연말, `내일 오후 3시에 비 와`, `일주일 뒤`, `오늘이랑 내일`을 재검증했습니다. 단기 권한만 거부됐을 때 중기 자료를 보존하고, 제공 시간대와 관측을 구분하는 것을 확인했습니다. 정상 예보를 이용한 공사 후보일은 이 검증에 포함됩니다.
- Supabase 모의 JWT·RLS와 Kakao 모의 응답으로 본인 집만 조회, 다른 계정의 집 HTTP 403, 동의 없는 현재 위치 거부, 대표동네와 집 분리, 실제 공개 업체 필드의 변환을 확인했습니다. 운영 토큰과 카카오 키가 없어 로그인한 등록 집에서 실제 업체를 다시 조회하는 검증은 남아 있습니다.
- JSON과 NDJSON 모두 최종 `answer`, `display_answer`, 도구 데이터를 지원합니다. 권한 있는 테스트 계정의 진단 필드, 캐시 적중, 일반 계정의 진단 미노출을 모의 인증으로 확인했습니다. 운영 웹의 계정별 진단 화면 표시와 HTTPS 브라우저 렌더링은 미검증입니다.

## Windows 적용

1. Windows의 별도 Core 작업본에 이 변경분을 옮깁니다. `app/weather_data/`와 새 뉴스·날씨 모듈도 포함합니다. 기존 `.env`에서 단기와 중기의 활용 승인을 받은 같은 계정의 `KMA_SERVICE_KEY`를 설정합니다. 이전 설정이 있으면 공공데이터포털의 일반 인증키와 각 서비스 승인 상태를 확인합니다. 추가 필수 환경변수는 없습니다.
2. 기존 가상환경에서 아래 명령을 실행합니다. `--prompt-key`를 붙이면 검증기에서 터미널 숨김 입력을 사용할 수 있습니다. 서비스별 오류 코드와 발표 시각이 명령 결과에 표시됩니다.

   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m scripts.verify_kma_weather
   ```

3. `.\.venv\Scripts\python.exe -m app --port 8117`로 스테이징을 시작합니다. 별도 PowerShell에서 `curl.exe --fail --silent --show-error http://127.0.0.1:8117/health`를 실행합니다. 예보와 채팅을 확인한 뒤 기존 운영 구성에 맞춰 Core를 갱신합니다. [Windows Core 실행·전환 절차](../docs/windows-as-cutover.md)

SearXNG는 현재 정상 후보를 주는 Brave News와 Bing News를 사용할 수 있습니다. 차단된 두 엔진과 Reuters가 반복해서 실패하면 Windows에서 컨테이너 이름을 확인하고 해당 엔진의 오류 로그와 운영 설정을 비교합니다. 운영자가 변경을 승인한 경우에만 해당 뉴스 엔진을 `settings.yml`의 기존 `engines` 항목에서 `disabled: true`로 지정한 뒤 해당 컨테이너만 재시작합니다. `disabled`는 기본 비활성화 옵션입니다. [SearXNG 엔진 설정 문서](https://docs.searxng.org/admin/settings/settings_engines.html)

```powershell
docker ps --format '{{.Names}} {{.Image}} {{.Ports}}'
$SearxngContainer = 'docker ps에서 확인한 컨테이너 이름'
docker logs --since 15m $SearxngContainer 2>&1 | Select-String -AllMatches 'duckduckgo news|google news|reuters|bing news|access denied|HTTP error|parsing error|captcha|timeout' | ForEach-Object { $_.Matches.Value -join ' ' }
```

설정을 승인받아 변경한 경우 `docker restart $SearxngContainer`로 적용합니다.

## 웹사이트 후속 및 변경 파일

- `wmenc-ai-web/src/core/types.ts`에 최종 필드를 반영하고, `chatPresentation.ts`에서 카드가 렌더링될 때 `display_answer ?? 기존표시로직`을 사용합니다. 빈 문자열을 그대로 처리합니다. `answer`는 복사·히스토리용 전체 Markdown이며 `delta`는 스트리밍 미리보기에 사용합니다. `completion_status=incomplete`는 기존처럼 대화 이력에서 제외합니다.
- `ChatToolCards.tsx`에서 `daily_forecasts`와 `hourly`·`hourly_periods`·`periods`, 실제 `published_at`과 `evidence_basis`, 위치 출처와 `auth_required`를 표시합니다. 같은 응답의 `image_ids`로 사진을 기존 수리 단계에 연결합니다. `DeveloperDialog.tsx`는 권한이 있을 때 제공된 `diagnostics`만 노출하고, 고객 주소와 정확한 위치는 화면 로그에 남기지 않습니다. [웹 채팅 API 계약](../docs/web-ai-api.md)
- 날씨와 위치는 `app/weather.py`, `weather_dates.py`, `weather_forecasts.py`, `weather_provider.py`, `weather_regions.py`, `weather_data/`, `provider_http.py`, `user_context_chat.py`, `scripts/verify_kma_weather.py`를 변경했습니다.
- 뉴스는 `app/news.py`, `news_content.py`, `news_http.py`, `news_intent.py`, `fresh_search.py`, `web_search.py`, `searxng.py`를 변경했습니다. 응답과 모델 계측은 `app/api.py`, `calculation.py`, `grounded_answer.py`, `model_usage.py`, `ollama.py`, `schemas.py`, `tool_execution.py`, `tool_schema.py`에 반영했습니다.
- 회귀 검증은 `tests/test_chat_tools.py`, `test_web_search.py`, `test_weather_forecasts.py`, `test_news_quality.py`에 있습니다. 설정 예시는 `.env.example`, 사용법은 `README.md`, API 계약은 `docs/web-ai-api.md`에 있습니다. 이번 작업 범위는 Core 코드와 문서입니다.
