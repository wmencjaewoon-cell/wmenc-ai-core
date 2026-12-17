# 온라인 상품 상세 검색 검증 — 2026-12-17

기준 코드는 `557884a`입니다. Mac에서 기존 코드와 수정한 FastAPI 앱을 각각 실행하고 실제 Windows SearXNG `2026.12.3+44427d4a8`에 연결했습니다. 상품 상세 메타데이터는 Core가 판매처의 공개 페이지에서 읽었습니다. 웹사이트의 로그인 화면과 배포된 HTTPS Core의 응답은 이번 측정에 포함하지 않았습니다.

## 기존 응답이 검색 링크에 그친 원인

SearXNG 설정에 Google, Bing, Naver, Brave, Yahoo가 활성화돼 있었고 Google CSE와 DuckDuckGo는 비활성 상태였습니다. 상품 전용 `shopping` 카테고리에 등록된 Geizhals도 비활성 상태였습니다. 엔진을 한 개씩 지정하고 `categories`를 생략해 `샤워기 호스 구매`의 원본 결과를 확인했습니다. SearXNG는 두 파라미터를 함께 보내면 명시한 엔진과 카테고리 소속 엔진을 합칩니다. [SearXNG 검색 API](https://docs.searxng.org/dev/search_api.html) · [엔진 선택 구현](https://github.com/searxng/searxng/blob/44427d4a8/searx/webadapter.py#L156-L189)

| 엔진 | HTTP | 원본 결과 | 개별 상품 상세 URL | 소요 | 관찰 |
| --- | ---: | ---: | ---: | ---: | --- |
| Google | 200 | 0 | 0 | 0.033초 | 엔진이 접근 거부로 일시 중지 |
| Bing | 200 | 10 | 0 | 0.179초 | 카테고리·검색 페이지 중심 |
| Naver | 200 | 2 | 0 | 0.449초 | 판매처 홈페이지. 후속 실측에서는 일시적인 접근 거부도 발생 |
| Brave | 200 | 0 | 0 | 0.012초 | 엔진 호출 한도. 앞선 일반 검색에서 반환된 결과 25건 중 호스트 없는 `http:///go/v1/…` 19건도 확인 |
| Yahoo | 200 | 7 | 0 | 0.974초 | 카테고리·검색 페이지 중심. 도메인·경로를 지정하면 상세 링크 반환 |

기존 Core의 첫 채팅은 2.693초였습니다. 기본 검색에서 원본 19건 중 구매 참고 링크 3건, 쿠팡 보완에서 18건 중 참고 링크 1건, 스마트스토어 보완에서 17건 중 0건을 통과시켰습니다. 세 요청 모두 관련 상세 상품은 0건이었습니다. 스마트스토어에는 `/products/` 형태 URL이 1건 있었지만 제목이 `smartstore.naver.com`이고 본문도 제공되지 않아 관련 상품으로 확인할 수 없었습니다. 기존 상품 배열에는 쿠팡·G마켓·다나와 검색 페이지가 남았습니다.

별도의 도메인 비교에서는 `샤워기 호스 site:item.gmarket.co.kr`가 상세 URL 27건, `샤워기 호스 site:itempage3.auction.co.kr`가 상세 URL 26건을 반환했습니다. 기존 필터는 숫자 전용 조건 때문에 옥션의 `itemno=D…` 같은 실제 상품 ID를 놓쳤습니다. 쿠팡의 경로 지정에도 호스 연결 부품과 무관한 상품이 섞였고, 표기 변형인 `샤워호스`를 사용했을 때 대림바스·필터포유·제일바스 호스 상세 URL이 들어왔습니다. `site:prod.danawa.com`에서 확인한 호스 링크는 품목별 가격 비교 페이지였습니다. 판매자의 개별 상세 페이지는 별도 식별합니다. [Google 사이트 검색](https://developers.google.com/search/docs/monitor-debug/search-operators/all-search-site) · [Bing 고급 검색 키워드](https://support.microsoft.com/en-us/bing/advanced-search-keywords)

기존 반복 요청은 `cached=true`로 0.001초에 같은 링크를 재사용했습니다. 당시 링크만 남은 `partial` 결과의 캐시는 90초였습니다. 별도로 기존 검색 제한을 2초로 낮추자 1.414초 응답에서 쿠팡 보완 호출이 `searxng_timeout`으로 끝났습니다. 기본 15초 실측에서는 보완 호출까지 실행됐고, 상세 주소가 거의 들어오지 않은 검색식과 필터링이 원인이었습니다.

## 적용한 검색 및 표시 기준

- 상품명과 사용자가 지정한 판매처·브랜드·치수·용도 조건으로 검색합니다. 범용 검색의 상세 결과에서 판매처가 부족하면 상세 주소가 있는 쿠팡·G마켓·옥션·11번가, 스마트스토어와 제품군별 전문몰을 조건에 맞게 확인합니다. 일반 검색 1회와 보완 최대 6회를 기존 15초 예산에서 수행합니다. SearXNG가 일시 중지했다고 보고한 엔진은 같은 요청의 이후 보완 대상에서 제외합니다.
- 모바일·데스크톱 상품 주소와 옥션 영문·숫자 상품 번호를 인식합니다. 같은 판매처의 같은 상품은 한 번만 보여 줍니다. 용도와 규격이 맞는 상세 결과를 우선하고, 확인된 판매가와 이미지, 판매처 다양성을 반영합니다. 실측에서 발견한 호스 연결 부품, 타일 공구·발판, 페인트 제거 도구 등의 오분류를 필터링했습니다.
- 상세 카드에는 출처와 조회 시각을 기록합니다. 허용한 판매처의 HTTPS 주소에서 robots.txt를 확인하고, 허용된 상품 페이지의 Product JSON-LD 또는 상품 Open Graph에서 확인한 값만 추가합니다. HTTP 403·429와 CAPTCHA는 그대로 처리합니다. 도메인에 대한 등록, DNS 공인 주소 확인, 요청 제한을 적용합니다. 가격은 검색 발췌와 판매처 메타데이터를 구분합니다. 가격·이미지·재고·배송을 확인하지 못하면 미확인 상태로 남깁니다.
- 호스 실측에서 G마켓·옥션 상품 페이지는 robots.txt로 조회 가능했지만 실제 페이지에서 HTTP 403을 받았습니다. 쿠팡은 robots.txt 요청에 HTTP 403을 반환했습니다. 스마트스토어와 11번가는 측정한 상품 상세 경로의 조회를 robots.txt에서 제한했습니다. 허용하지 않는 판매처의 검색 색인 자료는 확인할 수 있는 범위에서만 상품 카드로 제공했습니다.
- 상품 상세 카드가 있는 상품군은 카드가 우선이며, 공식 검색 링크는 `merchant_search_links`로 별도 제공됩니다. 이미지는 API가 반환한 URL을, 가격은 검색 발췌와 판매 페이지에서 확인한 표시 금액을 집계했습니다.

## 실제 Core API 측정

로컬 Core의 `GET /api/v1/search/products`에서 기본 5건을 요청했습니다. 각 품목의 첫 응답을 측정했으며 페인트는 퍼티·실란트를 제외한 뒤 재측정했습니다. 모든 요청은 HTTP 200과 상품 상세 카드 5건을 반환했습니다. 합계는 상세 50건, 이미지 URL 5건, 표시 가격 10건입니다. 가격 3건은 판매 페이지의 공개 상품 메타데이터, 7건은 검색 발췌에서 확인했습니다.

| 품목 | 상세 | 이미지 | 가격 | 판매 페이지 확인 | 시간 | 판매처 | 상세 메타데이터 미확인 원인 |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| 샤워기 호스 | 5 | 1 | 2 | 0 | 5.409초 | 쿠팡, G마켓, 옥션, 11번가 | 페이지 403, robots.txt 403·경로 차단 |
| LED 전구 | 5 | 0 | 1 | 0 | 4.084초 | 쿠팡, G마켓, 옥션, 11번가, 대경엘이디 | 페이지 403, robots.txt 403·경로 차단, 구조화 상품 정보 없음 |
| 방문 손잡이 | 5 | 2 | 2 | 1 | 7.189초 | 쿠팡, G마켓, 옥션, 11번가, 철물의민족 | 페이지 403, robots.txt 403·경로 차단 |
| 싱크대 수전 | 5 | 0 | 0 | 0 | 4.037초 | 쿠팡, G마켓, 옥션, 로얄앤코 | 페이지·robots.txt 403, 로얄앤코 구조화 상품 정보 없음 |
| 실리콘 | 5 | 1 | 2 | 1 | 3.786초 | 쿠팡, G마켓, 옥션, 11번가, 글루몰 | 페이지 403, robots.txt 403·경로 차단 |
| 타일 | 5 | 0 | 2 | 0 | 2.799초 | 쿠팡, G마켓, 옥션, 11번가 | 페이지 403, robots.txt 403·경로 차단 |
| 전동드릴 | 5 | 0 | 0 | 0 | 2.715초 | 쿠팡, G마켓, 옥션, 11번가 | 페이지 403, robots.txt 403·경로 차단 |
| 욕실 환풍기 | 5 | 1 | 1 | 1 | 3.605초 | 쿠팡, G마켓, 옥션, 11번가, 힘펠 공식몰 | 페이지 403, robots.txt 403·경로 차단, HTTPS 확인 대상 외 링크 |
| 경첩 | 5 | 0 | 0 | 0 | 2.892초 | 쿠팡, G마켓, 옥션, 11번가 | 페이지 403, robots.txt 403·경로 차단 |
| 페인트 | 5 | 0 | 0 | 0 | 3.285초 | 쿠팡, G마켓, 옥션 | 페이지·robots.txt 403 |

샤워기 호스의 최종 검색에서 일반 원본 44건 중 19건은 호스트 없는 URL이었습니다. 쿠팡 보완은 원본 16건 중 상세 형태 6건, 관련 상세 3건이었습니다. G마켓은 상세 27건 중 19건이 관련됐고, 옥션은 상세 26건, 11번가는 상세 형태 7건 중 관련 상세 3건을 확보했습니다. 네이버는 상세 형태 1건이 있었으나 제목과 설명으로 상품을 확인할 수 없어 공식 검색 링크를 제공했습니다. 같은 Core로 반복한 호스 요청은 `cached=true`, 상세 5건, 0.001초였습니다.

실제 결과 예시입니다.

- 샤워기 호스는 쿠팡의 대림바스 디클린 PVC 상세 주소를 확보했습니다. 옥션 스텐 1.5m의 2,100원과 황동·스텐 1.5m의 3,600원은 검색 발췌에 표시된 금액입니다. [쿠팡 대림바스 상세](https://www.coupang.com/vp/products/6653422886) · [옥션 스텐 1.5m](https://itempage3.auction.co.kr/DetailView.aspx?itemno=D667092721) · [옥션 황동·스텐 1.5m](https://itempage3.auction.co.kr/DetailView.aspx?itemno=D671355710)
- 철물의민족 방문 손잡이 56,800원, 글루몰 무초산 실리콘 270ml × 25개 37,125원, 힘펠 C2-100LW 환풍기 46,000원과 각 상품 이미지는 판매 페이지에서 확인했습니다. [철물의민족 제품](https://www.chulmin.co.kr/product/detail.html?product_no=149) · [글루몰 제품](https://gluemall.co.kr/product/o-kong-seal-ss900-%EB%AC%B4%EC%B4%88%EC%82%B0%EC%8B%A4%EB%A6%AC%EC%BD%98%EC%8B%A4%EB%9E%80%ED%8A%B8%EC%95%84%EC%9D%B4%EB%B3%B4%EB%A6%AC%EC%83%89-%EC%9A%A9%EB%9F%89270ml%C3%9725ea/1646/) · [힘펠 공식 제품](https://himpelshop.com/product/%ED%9E%98%ED%8E%A0-%ED%94%8C%EB%A0%89%EC%8A%A4-c2-100lw-%EC%9A%95%EC%8B%A4-%ED%99%98%ED%92%8D%EA%B8%B0-%EC%A4%91%EC%A0%95%EC%95%95-90cmh/87/)

### 실제 채팅과 회귀 검사

| 동일 대화 요청 | 결과 | 시간 |
| --- | --- | ---: |
| 샤워기 호스 온라인 구매처 알려줘 | 상품 상세 5건 | 3.042초 |
| 쿠팡에서 찾아줘 | 쿠팡의 호스 상품 상세 3건 | 0.713초 |
| 네이버 쇼핑에서도 찾아줘 | 상품 제목을 확인하지 못해 공식 검색 링크 제공 | 1.483초 |
| 1.5m짜리로 찾아줘 | 네이버와 1.5m 조건을 함께 검색하고 해당 공식 링크 제공 | 2.180초 |
| 더 저렴한 제품은? | 같은 판매처·길이 조건을 유지했습니다. 가격 비교 근거가 부족하다고 안내했고 NDJSON `delta`와 `done.answer`가 일치했습니다. | 2.269초 |

판매처 지정 없이 요청한 1.5m 호스는 상품 상세 3건을 0.897초에 반환했습니다. 상품 응답은 `done_reason=product_search`의 결정적 경로를 사용합니다. 같은 로컬 Core에서 실제 Windows Ollama의 일반 채팅도 별도로 5.098초에 완료됐습니다. 모델은 `qwen3-vl:8b-instruct`이며 종료 사유는 `stop`입니다.

Python 단위·모의 API 테스트 278개가 통과했습니다. Market의 v3 완료 콜백과 주변 검색 호환성 fixture도 통과했습니다. 뉴스·날씨·이미지·A/S 안전·후속 요청을 포함합니다. 위 표의 상품 건수와 시간은 실제 검색 측정이며, 단위 테스트와 Market fixture는 외부 시스템을 모의한 호환성 검사입니다.

## 상품 데이터 공급자 비교

SearXNG는 여러 판매처의 상세 주소를 찾는 데 사용할 수 있습니다. 판매가와 이미지의 제공 범위는 검색 엔진의 색인과 판매처의 공개 범위에 따라 달라집니다. 현재 Core의 `ProductProvider` 계약은 다른 공급자를 추가할 때도 공통 카드, 캐시와 요청 한도를 사용할 수 있습니다.

| 공급자 | 제공 범위 | 요금·호출 제한 | 인증·사용 조건 |
| --- | --- | --- | --- |
| 자체 SearXNG | 검색 색인과 판매처 공개 상세 정보 | 공급자 호출 과금 없음. 자체 운영비와 개별 엔진 제한 적용 | 추가 키 없이 현재 서버 사용. 공개 페이지의 접근 정책 적용 |
| 네이버 개발자센터 쇼핑 검색 | 종전 네이버 쇼핑 전체 검색 | 공식 공지상 2026-07-31 종료. 기존 키도 중지되며 NAVER API HUB 이전 대상에서 제외 | 신규 발급·대체 검색 API 없음. [서비스 종료](https://developers.naver.com/notice/article/32564) · [이전 대상](https://developers.naver.com/notice/article/32530) |
| 네이버 커머스API | 인증한 판매자 범위의 상품 조회·운영 | 공개 제약 문서에 요청량 제어가 있으며 한도는 앱과 리소스 조건에 따름 | 커머스 애플리케이션 ID·시크릿과 OAuth 토큰. [인증](https://apicenter.commerce.naver.com/docs/auth) · [상품 목록](https://apicenter.commerce.naver.com/docs/commerce-api/current/search-product) · [제약](https://apicenter.commerce.naver.com/docs/restriction) |
| 쿠팡 파트너스 Search | 쿠팡 상품 검색과 제휴 상품 정보 | 공식 가이드의 Search 한도는 시간당 10회. 가이드에 별도 호출 요금표는 공개되지 않음 | 최종 승인, Access Key·Secret Key와 서명. 제휴 관계 고지와 채널 이용 조건은 파트너스 기준 적용. [파트너스 API 및 한도](https://partners.coupangcdn.com/partners-guide/partners-guide-20241216163254.pdf#page=32) |
| 11번가 Open API | 공식 자료에 셀러·일반 고객용 Open API와 상품 영역이 안내됨 | 신규 일반 상품검색 사용 가능 여부, 비용과 한도는 공개 안내에서 확인하지 못함 | 승인된 용도의 Open API 인증키로 확인 필요. [공식 Open API 센터](https://openapi.11st.co.kr/) · [11번가 기술 발표](https://techtalk.11stcorp.com/2023/pdf/TECH-TALK-2023_SESSION-04.pdf#page=3) |
| SerpApi Google Shopping | Google Shopping 검색 결과의 가격·상품·판매처. 국내 판매처별 범위는 검증 필요 | 무료 월 250회·시간당 50회. Starter 월 USD 25, 월 1,000회·시간당 200회 | API 키와 제공 약관. [검색 명세](https://serpapi.com/google-shopping-api) · [가격표](https://serpapi.com/pricing) · [약관](https://serpapi.com/legal) |
| DataForSEO Merchant | Google Shopping 상품·판매자 검색. 국내 판매처별 범위는 검증 필요 | 상품 검색 기본 USD 0.001, 우선 USD 0.002부터. 공개 명세상 분당 최대 10,000 API 호출, POST당 최대 100개 비동기 작업 | 계정 API 로그인·비밀번호. 신규 계정에는 제한된 체험 크레딧이 안내됨. [Merchant 가격표](https://dataforseo.com/pricing/merchant/google-shopping-api) · [작업 명세](https://docs.dataforseo.com/v3/merchant/google/products/task_post/) · [체험 안내](https://dataforseo.com/pricing) |

쿠팡 판매자용 카탈로그 검색은 판매 상품 등록을 위한 매칭 기능입니다. 이번 구현의 공급자는 자체 SearXNG와 등록된 공개 판매 페이지입니다. [쿠팡 판매자 상품 매칭 문서](https://developers.coupang.com/ko/api/products/coupang-find-search-api)

## 변경 파일과 재현

- `app/product_catalog.py`, `app/product_merchants.py`, `app/product_search.py`, `app/searxng.py`에 상품명·검색 조건·판매처별 보완 검색과 캐시를 반영했습니다.
- `app/product_results.py`, `app/product_pages.py`, `app/public_http.py`, `app/product_schema.py`에 상세 링크 식별, 관련성·중복 검증, 공개 메타데이터와 확인 시각을 반영했습니다. `app/news_http.py`는 기존 공인 주소 확인 함수를 공통 파일에서 가져옵니다.
- `app/config.py`, `.env.example`, `app/api.py`, `docs/web-ai-api.md`에 설정·API 필드를 정리했습니다. `PRODUCT_PAGE_METADATA_ENABLED`의 기본값은 `true`입니다. 기존 웹의 상품 카드와 공식 링크 형식을 사용합니다. 상세 진단 정보는 `product_attempts`에, 판매 페이지 조회 상태는 `product_metadata_checks`에 추가됐습니다.
- `tests/test_product_search.py`, `tests/test_product_pages.py`에서 판매처 보완, 중복, 관련성, 재질·규격, 가격 기준, 접근 제한을 검증했습니다.

```bash
.venv/bin/python -m unittest discover -s tests
node --disable-warning=ExperimentalWarning tests/check_market_edge_contract.mjs ../market/interior-market
curl --get 'http://127.0.0.1:8100/api/v1/search/products' --data-urlencode 'query=샤워기 호스'
```
