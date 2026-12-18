# 상품 검색 의도와 후속 대화 검증 — 2026-12-18

## 기준 코드에서 확인한 원인

Mac의 `0ef565c`를 별도 폴더에서 실행했습니다. 로컬 Web 소스의 `previousMessages()`와 `createCoreClient().chat()`을 실행해 실제 HTTP로 `/api/v1/web/chat`에 보냈습니다. 첫 요청은 `messages`에 `샤워기 호스 2m 찾아줘`, 두 번째 요청은 `[user, assistant, user]` 순서로 `샤워기 호스 2m 찾아줘`와 `쿠팡에서 찾아줘`를 포함했습니다. 세 검색 옵션은 `auto`, `stream`은 `true`였으며 두 요청의 `conversation_id`는 같았습니다. 브라우저의 Supabase 세션은 Mac 테스트에서만 모의로 공급했습니다. 본문 검사에는 테스트 문장과 이전 답변의 길이만 사용했습니다.

| 기준 코드에 보낸 요청 | 실제 도구 및 응답 | 응답 시간 |
| --- | --- | ---: |
| 샤워기 호스 2m 찾아줘 | `샤워기 호스 2m`로 일반 웹 검색, `partial` 출처 5건. 상품 `skipped`, 이미지 `skipped`, Ollama 1회, `stop`. 관련 없는 Microsoft 캡처 도구 출처 포함 | 9.407초 |
| 같은 대화에서 쿠팡에서 찾아줘 | 이력을 받았으나 `tools.followup.status=clarification_required`, `context_required`. 외부 조회 및 모델 실행 0회 | 0.006초 |
| 쿠팡에서 샤워기 호스 2m 찾아줘 | `쿠팡에서 샤워기 호스 2m`로 일반 웹 검색, `partial` 출처 5건. 상품 `skipped`, 이미지 `skipped`, Ollama 1회, `stop`. Bing 퀴즈와 판매처 첫 화면 포함 | 6.651초 |

- `rule_search_intent()`는 `찾아줘`를 일반 검색 신호로 처리했습니다. 기존 `wants_purchase()`는 `구매`, `구입`, `판매처` 등 명시적 표현을 확인했습니다. 상품 `auto`와 후속 상품을 찾는 경로 양쪽이 같은 함수에서 실패했습니다. `online_purchase_requested()`도 이전에는 쇼핑몰 이름만으로 온라인 판매처를 확인하지 못했습니다. `local_only()`는 세 요청에서 `false`였으므로 원인에서 제외했습니다.
- 기준 검색은 주제 일치보다 SearXNG 점수와 공식 도메인 가중치를 먼저 사용했습니다. 이 때문에 원본 인덱스의 무관한 제목과 일반 판매처 첫 화면이 출처에 들어갔습니다. 신고된 Steam 페이지와 같은 종류의 무관 출처를 실제로 재현했고, 이 회차에서 나타난 사이트는 위 표에 기록했습니다.
- HTTPS `https://ai-web-api.wmenc.co.kr/api/v1/web/chat`은 미인증 요청을 HTTP 401로 차단했습니다. Windows LAN의 8100 포트는 Mac에서 연결되지 않았습니다. 운영 로그인이 필요한 배포 Web의 실제 브라우저 요청과 Windows 프로세스가 로드한 정확한 Git 커밋은 확인하지 못했습니다. Web 클라이언트 소스와 Mac의 실제 HTTP 재현으로 Core 결함을 확인했습니다.

## 변경 내용

- `app/product_catalog.py`와 `app/chat_intent.py`가 찾아보기·추천 동작의 대상에 품목, 규격, 판매처, 자재 종류가 포함되는지 판단합니다. 같은 분류 기준을 상품 `auto`와 후속 요청에서 사용합니다. 규격 표현 `600각`은 `600x600mm`로 해석합니다. 특정 상품명이 카탈로그에 없어도 공개 품목을 추출합니다. `app/product_results.py`는 제목과 판매처의 분류를 대조해 부품·자재 요청에 걸린 완제품을 걸러냅니다.
- `app/followup_context.py`가 이전 상품을 찾고 순서대로 판매처, 가격순, 규격 및 명시적 가격 범위 변경을 적용합니다. `app/product_search.py`는 확인된 표시가에 가격 범위를 적용하고 가격 조건별 캐시를 사용합니다. 재고와 배송비 확인 방식은 기존 계약을 따릅니다.
- `app/api.py`에서는 온라인 상품 의도를 일반 웹 검색보다 먼저 적용하고 수리, 안전, 주변 업체 분기를 유지합니다. 검토 가이드에서 부품을 요청하면 같은 수리 대상을 이어서 검색합니다. 부품 검색 요청에 필요한 경우 기존 시간 예산에서 상세 페이지 보완 검색을 실행합니다.
- `app/searxng.py`의 일반 웹 결과는 같은 주제의 출처를 우선하고, 제품명이 있는 질의에서 주제와 맞지 않는 결과와 첫 화면을 걸러냅니다. 뉴스와 날짜 조건이 있는 출처는 기존의 전용 검증을 사용합니다.
- `tests/test_product_search.py`, `tests/test_web_search.py`, `tests/test_image_search.py`에서 무관 출처·첫 화면, 암묵적 상품 요청, 규격·판매처·가격 조건의 누적, 검토 가이드의 부품 후속 조회, 이미지 및 NDJSON 호환성을 검증합니다. Python 300개와 Market Edge v3 콜백·주변 검색 호환성 검사가 통과했습니다. [웹 API 계약](../docs/web-ai-api.md#온라인-판매처-후속-검색)

## 최종 수정본 실제 API

Mac 루프백 Core에서 Windows Ollama 0.40.22, Windows SearXNG, 판매처 공개 HTTPS에 연결했습니다. 1~5번은 실제 Web 소스가 직렬화한 NDJSON 요청이고, 나머지는 같은 Core에 보낸 HTTP 요청입니다. Mac 테스트용 세션을 사용했으며 12번은 공개 채팅의 위치 분기로 검증했습니다. 아래는 최종 이벤트까지의 시간입니다.

모든 응답은 HTTP 200으로 완료됐습니다. 상태 열의 순서는 웹 검색 / 상품 검색 / 일반 이미지 검색입니다. 상품 이미지 보완은 상품 검색 안에서 실행되므로 일반 이미지 검색이 `skipped`일 때도 상품 이미지가 올 수 있습니다. 가격 및 이미지 열은 값을 확인한 상품 카드 수입니다.

| 번호와 요청 | 처리한 의도와 도구 | 검색 상태 | 상세 / 가격 / 상품 이미지 | 일반 이미지 | 링크 판정 | 종료 사유와 시간 |
| --- | --- | --- | ---: | ---: | --- | --- |
| 1. 샤워기 호스 2m 찾아줘 | 상품 | `skipped` / `partial` / `skipped` | 5 / 3 / 0 | 0 | `access_restricted` 5 | `product_search` · 2.925초 |
| 2. 쿠팡에서 찾아줘 | 상품, 판매처 변경 | `skipped` / `partial` / `skipped` | 5 / 0 / 0 | 0 | `access_restricted` 5 | `product_search` · 1.213초 |
| 3. 더 저렴한 거 찾아줘 | 상품, 가격순 변경 | `skipped` / `partial` / `skipped` | 5 / 0 / 0 | 0 | `access_restricted` 5 | `product_search` · 0.703초 |
| 4. 3m짜리로 찾아줘 | 상품, 길이 변경 | `skipped` / `partial` / `skipped` | 5 / 0 / 0 | 0 | `access_restricted` 5 | `product_search` · 1.569초 |
| 5. 쿠팡에서 샤워기 호스 2m 찾아줘 | 독립 상품 요청 | `skipped` / `partial` / `skipped` | 5 / 0 / 0 | 0 | `access_restricted` 5 | `product_search` · 0.007초 |
| 6. 600각 포세린 타일 찾아줘 | 상품, 규격·재질 | `skipped` / `partial` / `skipped` | 5 / 0 / 0 | 0 | `access_restricted` 4, `search_result_only` 1 | `product_search` · 5.342초 |
| 7. 싱크대 경첩 추천해줘 | 상품 추천 | `skipped` / `partial` / `skipped` | 5 / 2 / 0 | 0 | `access_restricted` 5 | `product_search` · 4.583초 |
| 8. 저렴한 테이블 상판 자재 추천해줘 | 상품 추천, 표시가 기준 | `skipped` / `partial` / `skipped` | 5 / 4 / 1 | 0 | `access_restricted` 5 | `product_search` · 6.003초 |
| 9. 샤워기 호스 교체 방법 알려줘 | 검토 수리 가이드 7단계와 참고 구매처 | `skipped` / `partial` / `skipped` | 0 / 0 / 0 | 0 | `search_result_only` 검색 페이지 4 | `reviewed_guide` · 1.172초 |
| 10. 필요한 부품도 찾아줘 | 같은 검토 가이드의 부품과 상세 상품 | `skipped` / `partial` / `skipped` | 5 / 3 / 1 | 0 | `access_restricted` 5 | `reviewed_guide` · 3.105초 |
| 11. 샤워기 호스 교체 방법과 필요한 공구 및 부품 찾아줘 | 검토 수리 가이드 7단계, 준비물, 부품 상품 | `skipped` / `partial` / `skipped` | 5 / 3 / 1 | 0 | `access_restricted` 5 | `reviewed_guide` · 0.007초 |
| 12. 주변에 샤워기 호스 판매하는 곳 알려줘 | 주변 판매점 분기, 위치 안내 | `skipped` / `skipped` / `skipped` | 0 / 0 / 0 | 0 | 해당 없음 | `location_context` · 0.003초 |
| 13. 거실 인테리어에서 자연광을 활용하는 원리 알려줘 | 일반 지식, Ollama 1회 | `skipped` / `skipped` / `skipped` | 0 / 0 / 0 | 0 | 해당 없음 | `stop` · 18.841초 |
| 14. 샤워기 호스 2m 찾아줘, 상품 검색 `off` | 상품 검색 생략 안내 | `skipped` / `skipped` / `skipped` | 0 / 0 / 0 | 0 | 해당 없음 | `product_search` · 0.007초 |
| 15. 조절식 스패너가 어떻게 생겼어?, 상품 검색 `on` | 형태 설명, 웹·이미지·상품, Ollama 1회 | `partial` / `partial` / `partial` | 2 / 0 / 1 | 5 | `access_restricted` 1, `search_result_only` 1 | `stop` · 9.981초 |
| 16. 새 대화에서 쿠팡에서 찾아줘 | 품목 확인 질문 | `skipped` / `skipped` / `skipped` | 0 / 0 / 0 | 0 | 해당 없음 | `context_required` · 0.006초 |

### 실제 검색어와 결과 확인

- 1번은 `샤워기 호스 2m 구매`를 사용했습니다. 보완 검색은 `샤워기 호스 2m`에 `site:smartstore.naver.com`, `site:mall.iroyalbath.com/goods`, `site:itempage3.auction.co.kr`, `site:www.11st.co.kr/products`를 각각 붙였습니다. 제목에서 2m를 확인한 카드 5건의 표시 가격은 1,890원, 2,500원, 4,250원이었습니다. 가격 근거는 검색 발췌입니다. [11번가 상세 후보](https://www.11st.co.kr/products/2899159386) · [옥션 상세 후보](https://itempage3.auction.co.kr/DetailView.aspx?itemno=B604400126)
- 2·3·5번은 `샤워호스 2m site:www.coupang.com/vp/products`, 4번은 `샤워호스 3m site:www.coupang.com/vp/products`를 사용했습니다. 3번에서 가격순이 켜졌고 4번에도 유지됐습니다. 쿠팡 후보에서 확인된 가격이 없어 더 저렴한 상품을 판정할 수 없다고 답했습니다. 쿠팡의 robots.txt 접근 제한으로 상세 본문 조회를 생략했고, 기존 이미지 보완에서도 동일 상품 이미지를 확인하지 못했습니다. 카드에 공식 상품명 검색 주소를 제공했습니다. 5번은 2번의 같은 상품 조건 캐시를 사용했습니다. [2m 쿠팡 후보](https://www.coupang.com/vp/products/8743219409) · [3m 쿠팡 후보](https://www.coupang.com/vp/products/4394628536)
- 6번은 `타일 600x600mm 포세린 구매`와 `타일 600x600mm 포세린 site:www.coupang.com/vp/products`, `타일 600x600mm 포세린 site:item.gmarket.co.kr`를 사용했습니다. 상세 카드 5건 중 3건은 규격 일치, 단위가 명시되지 않은 2건은 규격 미확인으로 표시했습니다.
- 7번은 `싱크대 경첩 구매`와 `싱크대 경첩`을 `site:smartstore.naver.com`, `site:iveranda.com`, `site:itempage3.auction.co.kr`, `site:www.11st.co.kr/products`로 각각 검색했습니다. 8번은 `테이블 상판 구매`와 `테이블 상판`에 `site:www.coupang.com/vp/products`, `site:item.gmarket.co.kr`, `site:smartstore.naver.com`, `site:itempage3.auction.co.kr`, `site:www.11st.co.kr/products`, `site:prdm.daisomall.co.kr`을 각각 붙여 보완 검색했습니다. 초기 검증에 나온 캠핑 테이블 완제품을 확인한 뒤 제목과 판매처 분류를 함께 대조하도록 수정했습니다. 표의 8번은 이 수정으로 다시 측정한 결과입니다. [원목 상판 상세 후보](https://itempage3.auction.co.kr/DetailView.aspx?itemno=E776024727) · [쿠팡 교체 상판 상세 후보](https://www.coupang.com/vp/products/9085686710)
- 9번은 `샤워기 호스 구매`에서 검색 페이지 4건을 확보했습니다. 10·11번은 같은 제목으로 일반 조회한 뒤 쿠팡 `샤워호스 site:www.coupang.com/vp/products`와 `샤워기 호스`에 G마켓 상세, 스마트스토어, 로얄앤코 상품, 옥션 상세, 11번가 상세 범위를 사용했습니다. 10번은 앞서 확인한 가이드의 부품 정보에 집중했고 11번은 수리 절차와 준비물을 함께 표시했습니다. 마른 천은 구매 카드 대상에서 제외됐고 고무 패킹은 호스에 포함 여부를 확인하도록 안내했습니다. 11번은 10번의 상세 상품 조회를 재사용했습니다.
- 12번은 `tools.nearby.errors=["kakao_unconfigured"]`로 지역 안내를 반환했습니다. 이 요청에 기준 위치를 붙이지 않았으며 테스트 환경의 카카오 키가 없어서 실제 매장 조회는 미검증입니다. 위치·인증과 소유권 관련 검사는 기존 회귀 테스트에서 통과했습니다.
- 13번은 검색 없이 Ollama가 입력 443토큰과 출력 823토큰을 처리해 `stop`으로 종료했습니다. 15번은 일반 웹과 이미지에서 `조절식 스패너`, 상품에서 `몽키스패너 구매`를 사용했습니다. 일반 이미지 5장과 별도 상품 이미지 1장을 받았습니다. 14·16번에 외부 검색어를 전송하지 않았습니다.
- 별도로 쿠팡 2m 질문에서 `product_search: "off"`, `web_search: "on"`을 사용해 일반 웹 결과 정제를 확인했습니다. `쿠팡에서 샤워기 호스 2m` 검색은 1.593초에 `partial`로 응답했습니다. 제목과 내용이 관련된 출처 5건을 받았고 기준 응답에 섞였던 퀴즈와 판매처 첫 화면은 나타나지 않았습니다. [실제로 사용된 상세 출처](https://www.coupang.com/vp/products/9291071641)

일반·상품 검색의 `partial`은 Google 접근 거부, Brave 호출 제한과 일부 Naver 접근 거부로 발생했습니다. 상세 URL은 모두 실제 검색 결과에서 확보했으며, 이 회차에서 서버가 확인한 상세 본문은 없었습니다. 접근 제한과 검색 결과 기반 후보는 기존 `link_status`로 표시합니다. 상품 썸네일과 가격은 확보한 경우에만 반환했습니다. Windows 운영 프로세스와 실제 사용자 브라우저 구매 동작은 이 실측과 별도로 확인해야 합니다.

## Windows 반영과 확인

수정된 Core 파일을 기존 Windows 배포 방식으로 반영합니다. Git에서 배포하는 경우 수정 파일을 반영한 커밋을 기준으로 사용합니다. Mac의 `0ef565c`는 이번 변경의 기준 커밋입니다. Windows PowerShell에서 기존 Core 작업 폴더와 적용할 커밋을 확인합니다.

```powershell
Set-Location -LiteralPath (Read-Host 'Windows Core 배포 폴더')
git status --short
git rev-parse --short HEAD
$revision = Read-Host '수정 파일이 들어 있는 배포 커밋 SHA'
git fetch origin
if ($LASTEXITCODE -ne 0) { throw '배포 커밋 가져오기 실패' }
git merge --ff-only $revision
if ($LASTEXITCODE -ne 0) { throw '배포 폴더와 커밋을 확인하세요.' }
git rev-parse --short HEAD
```

기존 `.env`와 가상환경을 사용해 Core 프로세스를 재시작합니다. 서비스나 작업 스케줄러로 실행 중이면 등록된 Core 항목에서 재시작합니다. 수동 실행 환경에서는 기존 Core 터미널을 종료하고 같은 폴더에서 다음 명령으로 시작합니다. [Windows 배포 절차](../docs/windows-as-cutover.md#3-실행-전후-확인)

```powershell
.\.venv\Scripts\python.exe -m app --port 8100
```

다른 PowerShell에서 포트 8100을 사용 중인 프로세스의 경로와 시작 시각, 실제 응답을 확인합니다. 변경 후 스모크의 기대값은 `done_reason=product_search`이며 `product_queries`에 규격이 포함됩니다.

```powershell
$owner = (Get-NetTCPConnection -LocalPort 8100 -State Listen).OwningProcess
Get-Process -Id $owner | Select-Object Id, Path, StartTime
Invoke-RestMethod http://127.0.0.1:8100/health
$question = @{ messages = @(@{ role = 'user'; content = '샤워기 호스 2m 찾아줘' }); product_search = 'auto' }
$body = [Text.Encoding]::UTF8.GetBytes(($question | ConvertTo-Json -Depth 5))
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8100/api/v1/chat -ContentType 'application/json; charset=utf-8' -Body $body |
    Select-Object done_reason, product_search_status, product_queries
```

기존 웹 계정으로 로그인해 새 대화에서 같은 질문과 `쿠팡에서 찾아줘`를 순서대로 보냅니다. 브라우저 개발자 도구의 `Request Payload`에서 같은 대화 UUID와 두 사용자 메시지를 확인하고 최종 `done`의 `product_queries`, `products`, `link_status`를 확인합니다. 기존 `messages`와 검색 옵션으로 연동할 수 있습니다.
