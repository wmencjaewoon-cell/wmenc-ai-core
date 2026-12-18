# 상품 구매 링크 검증 — 2026-12-17

Mac에서 기준 커밋 `2e5ad1f`와 수정된 Core를 각각 실행했습니다. 두 버전에서 Windows SearXNG의 원본 결과를 기록하고 Core 응답과 대조했습니다. 판매처 조회에는 Core의 공개 HTTPS 요청을 사용했습니다. 접속 결과는 이 실행 환경에서 측정했으며 사용자 브라우저나 계정의 구매 가능 여부는 확인하지 못했습니다. [SearXNG 검색 API](https://docs.searxng.org/dev/search_api.html)

## 쿠팡 후속 검색 재현

`샤워기 호스 온라인 구매처 알려줘`에 이어 `쿠팡에서 찾아줘`를 같은 대화로 요청했습니다. 기준 코드와 최종 코드에서 모두 같은 상품 3개와 이미지 URL 3개를 반환했습니다. 각 카드의 상품 번호 `6653422886`, `6569790524`, `8610902355`와 직접 상세 주소는 Windows SearXNG 원본과 일치했고 원본에 검색 추적 파라미터가 없었습니다. 기준 코드에는 상품명으로 찾을 공식 검색 링크가 없었습니다. [대림바스 샤워호스 상세 주소](https://www.coupang.com/vp/products/6653422886) · [필터포유 샤워호스 상세 주소](https://www.coupang.com/vp/products/6569790524) · [제일바스 샤워호스 상세 주소](https://www.coupang.com/vp/products/8610902355)

Core 서버의 쿠팡 `robots.txt` 확인은 HTTP 403을 받았습니다. Core는 상세 요청을 건너뛰었으므로 사용자가 본 권한 안내 화면의 실제 HTTP 상태나 브라우저에서 발생한 원인은 확인하지 못했습니다. 최종 응답은 세 카드 모두 `access_restricted`, `robots_http_status=403`, `http_status=null`을 반환합니다. 상품명·이미지·상세 주소를 보존했고, 카드별 공식 검색 링크와 Markdown에도 같은 상품명으로 연결하는 링크를 제공했습니다. 기존 후속 요청은 1.242초, 수정 후는 1.355초였습니다. 측정마다 검색 엔진 응답 시간이 달라 이 차이를 코드 추가 비용으로 해석할 수는 없습니다. [대림바스 샤워호스 공식 상품명 검색](https://www.coupang.com/np/search?q=%EB%8C%80%EB%A6%BC%EB%B0%94%EC%8A%A4+%EB%94%94%ED%81%B4%EB%A6%B0+PVC+%EC%83%A4%EC%9B%8C%ED%98%B8%EC%8A%A4) · [Robots Exclusion Protocol](https://www.rfc-editor.org/rfc/rfc9309.html)

최종 후속 검색에서는 원본 16건 중 6건이 상세 주소 형태였습니다. 판매처 범위 밖 8건, 상품 불일치 3건, 중복 1건을 제외하고 상세 상품 3건과 검색 페이지 후보 1건을 얻었습니다. 상세 카드가 있어 검색 페이지 후보를 카드 목록에서 제외했습니다. Bing 10건과 Yahoo 6건을 받았고 Google은 접근 거부로 보고됐습니다. NDJSON은 `delta` 다음 `done`으로 종료됐으며 두 이벤트의 본문이 일치했습니다. `done_reason=product_search`와 `completion_status=complete`를 확인했습니다.

## 일반 상품 검색 10개 품목

모든 요청은 실제 SearXNG와 연결한 Core에서 HTTP 200으로 응답했습니다. 아래 시간은 캐시에서 바로 반환한 요청을 제외한 전체 API 응답 시간입니다. 공식 검색 열은 판매처 상품명 검색 링크가 제공된 카드 수입니다.

| 품목 | 상세 카드 | 상세 확인 | 접근 제한 | 검증 불가 | 공식 검색 | 응답 시간 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 샤워기 호스 | 5 | 0 | 5 | 0 | 5 | 4.069초 |
| 샤워기 헤드 | 5 | 1 | 4 | 0 | 4 | 4.797초 |
| LED 전구 | 5 | 0 | 4 | 1 | 4 | 5.608초 |
| 방문 손잡이 | 5 | 1 | 4 | 0 | 4 | 4.024초 |
| 경첩 | 5 | 0 | 5 | 0 | 5 | 3.851초 |
| 실리콘 | 5 | 1 | 4 | 0 | 4 | 3.874초 |
| 타일 | 5 | 0 | 5 | 0 | 5 | 6.251초 |
| 수전 | 5 | 1 | 4 | 0 | 4 | 3.950초 |
| 줄자 | 5 | 0 | 5 | 0 | 5 | 3.832초 |
| 전동드릴 | 5 | 0 | 5 | 0 | 5 | 3.707초 |
| 합계 | 50 | 4 | 45 | 1 | 45 | 중앙값 3.987초 |

50개 카드에 이미지 URL 13건과 출처가 표시된 가격 16건이 포함됐습니다. 상세를 확인한 4건은 로얄앤코 2건, 철물의민족 1건, 글루몰 1건입니다. 대경엘이디 1건은 HTTP 200으로 응답했지만 동일 상품 상세임을 확인할 구조화 근거가 부족했습니다. 샤워기 호스를 다시 조회한 캐시 응답은 0.002초였고 새 SearXNG 호출은 0회였습니다. 전체 10개 요청은 Brave 호출 제한과 일부 Google 접근 거부가 있어 `partial`로 분류됐습니다. [로얄앤코 샤워기 세트](https://m.mall.iroyalbath.com/goods/view?no=302) · [로얄앤코 수전](https://mall.iroyalbath.com/goods/view?no=3204) · [철물의민족 방문 손잡이](https://www.chulmin.co.kr/product/detail.html?product_no=149)

## 판매처별 상세 확인율

10개 일반 검색과 쿠팡 후속 검색, 판매처 지정 검색 4개에서 상세 URL을 집계했습니다. 중복을 제거한 표의 확인율은 Core가 상품 상세를 확인한 비율입니다. 제한에 따라 상세 요청을 생략한 카드도 분모에 포함합니다.

| 판매처 | 상세 확인율 | 실제 관측 | 관측 요청 시간 |
| --- | ---: | --- | ---: |
| 쿠팡 | 0/13 (0%) | robots.txt HTTP 403. 상품 본문 조회 생략 | robots.txt 0.087초 |
| 네이버 쇼핑 | 0/1 (0%) | 스마트스토어 robots.txt HTTP 200, 상세 경로 수집 제한 | robots.txt 0.059초 |
| G마켓 | 0/10 (0%) | 첫 상세 요청 HTTP 403, 같은 호스트의 이후 9건 조회 보류 | 상세 0.057초 |
| 옥션 | 0/14 (0%) | 첫 상세 요청 HTTP 403, 같은 호스트의 이후 13건 조회 보류 | 상세 0.061초 |
| 11번가 | 0/11 (0%) | robots.txt HTTP 200, 상세 경로 수집 제한 | robots.txt 0.141초 |
| 다이소몰 | 0/4 (0%) | 상세 요청 4건 HTTP 302, 리다이렉트 미추적 | 상세 0.061~0.066초 |
| 제조사·전문몰 | 4/5 (80%) | 상세 요청 5건 HTTP 200, 이 중 1건은 동일 상품 상세 근거 부족 | 개별 HTTPS 상세 확인 |

판매처 지정 요청 결과는 `다이소 줄자` 4건·1.850초, `네이버 쇼핑 줄자` 1건·0.767초, `11번가 줄자` 2건·1.233초, `쿠팡 LED 전구` 2건·1.118초였습니다. 다이소몰은 실제로 반환된 `SCR_PDL_0001?pdNo=…` 형식을 추가해 줄자 카드가 0건에서 4건이 됐습니다. 예를 들어 `pdNo=1047283&recmYn=N`이 보존되고 공식 검색에는 `셀프 오토락 줄자 19 mm X 3 m`가 사용됐습니다. [다이소몰 원본 상세 주소](https://prdm.daisomall.co.kr/pd/pdl/SCR_PDL_0001?pdNo=1047283&recmYn=N) · [다이소몰 공식 상품명 검색](https://www.daisomall.co.kr/ds/dst/SCR_DST_0015?searchTerm=%EC%85%80%ED%94%84+%EC%98%A4%ED%86%A0%EB%9D%BD+%EC%A4%84%EC%9E%90+19+mm+X+3+m)

## 실제 URL 대조

캐시 재조회 두 건을 제외한 62개 카드의 `source_url`을 SearXNG 원본에 대응시켰습니다. 추적 파라미터를 제거한 실제 반환 예시는 다음과 같습니다.

| 품목 | SearXNG 원본의 쿼리 | Core `product_url`의 쿼리 |
| --- | --- | --- |
| 쿠팡 번개표 LED 전구 `8528393707` | `itemId=6066292519&vendorItemId=95921316709&q=211-120=&searchId=b6076a31883766&sourceType=search&rank=4&itemsCount=60&searchRank=4` | `itemId=6066292519&vendorItemId=95921316709` |
| 쿠팡 데크 타일 `6908345268` | `vendorItemId=87622188218&sourceType=SDP_ALSO_VIEWED` | `vendorItemId=87622188218` |

두 예시 모두 `/vp/products/{상품번호}`를 유지합니다. 11번가의 `checkCtlgPrd` 같은 판매처 페이지 선택 값도 보존합니다. 추적 링크와 공식 검색·가격 비교 페이지는 상세 상품으로 분류하지 않습니다. 상품 상세 주소와 옵션 값은 원본에서 가져오며 검색 엔진 경유 주소를 판매처 주소로 추측해 바꾸지 않습니다. [쿠팡 상품 번호 및 옵션 ID 안내](https://developers.coupang.com/ko/faq/i-dont-understand-what-each-id-means)

## 변경 파일 및 웹 적용

- `app/product_results.py`, `app/product_merchants.py`에서 판매처 상세 경로와 상품 번호를 확인하고 알려진 추적 항목을 제거합니다. `app/product_pages.py`는 기존 공개 페이지 요청과 시간 예산을 재사용하여 HTTP 응답과 상품 메타데이터를 확인합니다. 직접 확인한 권한 안내 화면, 404·410, 판매 종료 또는 다른 상품에는 상세 버튼에 쓰이는 URL을 비웁니다. 판매자의 서버 접근 제한만 확인한 상태에서는 상세 주소를 보존하고 공식 검색을 함께 반환합니다. [HTTP 상태 코드 정의](https://www.rfc-editor.org/rfc/rfc9110.html#name-status-codes)
- `app/product_search.py`, `app/product_schema.py`에서 `listing_number`, `link_status`, `link_evidence`, `fallback_search_url`을 JSON 및 NDJSON 상품 카드에 제공합니다. `app/product_catalog.py`, `app/product_images.py`에서 모델명과 상품명 정제 로직을 공유합니다. 기존 규격·가격·이미지 출처, 이미지 보완, 대화 문맥과 캐시를 사용합니다.
- 웹은 `verified`일 때 상세 보기를 사용합니다. `access_restricted`, `search_result_only`, `unverified`일 때는 공식 검색 주소가 있으면 카드에 표시하고, `product_url=null`이면 상세 버튼을 숨깁니다. `removed_or_discontinued`에서는 공식 검색을 사용할 수 있습니다. `source_url`은 근거 표시용입니다. `merchant_search_links[].product_id`로 카드와 연결하고 중복 링크는 URL로 정리할 수 있습니다. [웹 API 계약](../docs/web-ai-api.md#상품-구매-링크-상태)
- `tests/test_product_pages.py`, `tests/test_product_search.py`에 회귀 테스트를 추가해 Python **296개**가 통과했습니다. 6개 판매처의 링크 정규화, 경유 주소 제외, HTTP 200 권한 화면, 옵션 식별 곤란, 판매 종료·404·410, 이미지 및 공식 검색 링크를 포함한 NDJSON 응답은 모의 테스트로 확인했습니다. 해당 NDJSON 회귀 테스트에서는 Ollama 호출이 0회였습니다. Market Edge v3 콜백 및 주변 검색 호환성 fixture도 통과했습니다. 실제 판매 종료나 사용자가 본 브라우저 권한 화면은 위 실측에서 확인하지 못했습니다.
