# WM AI 채팅 도구 검증

2026년 12월 10일 KST에 MacBook에서 개발 Core의 FastAPI 경로를 실행했습니다. 뉴스와 기존 수리 분석에는 실제 Windows SearXNG와 Ollama 0.40.21을 연결했습니다. 표의 시간은 요청 시작부터 최종 응답까지이며, 부품 판매 링크 검색은 측정에서 껐습니다. 사진 포함 수리 응답은 NDJSON `delta`의 결합 결과와 `done.answer`가 일치했습니다.

## 실제 요청 결과

| 질문 | 결과 | 응답과 출처 | 소요 시간 |
| --- | --- | --- | ---: |
| 오늘 건축 뉴스 알려줘 | 성공. SearXNG 일부 엔진 실패 | 2026-12-10자 주택공급 통합지원센터와 민간정비 지원 보도자료 1건. `news.status=requested_date`, `search_status=partial`. [국토교통부 원문](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156793170) | 6.559초 |
| 부산 날씨 알려줘 | 설정 필요 | 기상청 조회가 아직 설정되지 않았으며 시점을 확인할 수 있는 대체 근거도 없다고 응답. `weather.status=unconfigured`, `search_status=no_results` | 0.387초 |
| 샤워기 호스 교체 방법을 사진과 함께 알려줘 | 성공 | 외부 나사식 호스의 적용 조건, 패킹·호스 준비, 교체와 누수 확인 7단계, 서로 다른 단계 사진 3장. [로얄앤코 제조사 가이드](https://mall.iroyalbath.com/board/view?id=magazine&seq=1339) | 0.016초 |
| 방문 손잡이 교체 방법 알려줘 | 성공 | 비잠금형 실내 방문의 타공 호환 확인, 교체, 문을 연 상태의 시험 등 5단계. [Schlage 통로용 손잡이 안내](https://commercial.schlage.com/content/dam/allegion-us-2/web-documents-2/InstallInstructions/Schlage_LT-Series_Passage_%26_Privacy_Installation_Instruction_110395.pdf) | 0.002초 |
| 우리 집 주변 철물점 찾아줘 | 인증 차단 확인 | 로그인 세션 없이 실행한 요청에 HTTP 401 `auth_required`. 실제 계정의 집 조회와 업체 반환은 계정 세션 및 카카오 키 필요 | 0.002초 |
| 샤워기 호스를 살 수 있는 주변 가게 찾아줘 | 설정 필요 | 공개 검색 위치로 부산 기장읍을 전달. 위치 확인과 카카오 설정 안내를 반환. `nearby.status=unconfigured` | 0.001초 |

샤워기 사진은 패킹 장착, 수전 쪽 연결, 손샤워기 쪽 연결을 보여줍니다. 세 이미지의 HTTP 200과 `image/png` 응답을 확인하고 실제 내용을 검사했습니다. [패킹](https://mall.iroyalbath.com/data/skin/responsive_ver1_default_gl_1/images/royal/discover/book/07/img_08.png) · [수전](https://mall.iroyalbath.com/data/skin/responsive_ver1_default_gl_1/images/royal/discover/book/07/img_09.png) · [손샤워기](https://mall.iroyalbath.com/data/skin/responsive_ver1_default_gl_1/images/royal/discover/book/07/img_11.png)

## 원인과 조치

- **건축 뉴스** · SearXNG 뉴스 카테고리에서 `time_range=day` 적용 시 0건이었습니다. Bing News는 파싱 오류, Reuters는 HTTP 오류였습니다. 기간 필터 없이 같은 질문을 검색하니 59건이 왔지만 `publishedDate`가 있는 결과는 0건이었습니다. 변경한 검색어와 뉴스·일반 카테고리에서는 88건이 왔고 여기에도 발행일 필드는 없었습니다. Brave News와 Bing News에서 후보가 들어왔으며 Google News와 DuckDuckGo News는 접근을 거절했습니다. 국토교통부 RSS는 같은 URL로 HTTP 307을 반환했습니다. 정책브리핑의 공식 보도자료 목록에서 게시일과 원문을 확인해 당일 기사로 반환했습니다. 게시일 검증에 행사 날짜를 사용하지 않습니다. [공식 자료 목록](https://www.korea.kr/briefing/pressReleaseList.do?repCode=A00006&repCodeType=A)
- **부산 날씨** · 일반 검색은 Google CSE 결과 20건을 반환했고 DuckDuckGo는 CAPTCHA 상태였습니다. 기상청 관측이나 예보 시각까지 확인할 수 있는 검색 요약은 확보하지 못했습니다. Core에 기상청 API를 연결했고 관측, 최저·최고 예보, 강수 확률에 각기 해당 시점을 제공합니다. 현재 개발 환경에는 `KMA_SERVICE_KEY`가 없습니다. [기상청 데이터 명세](https://www.data.go.kr/data/15084084/openapi.do)
- **수리 안내** · 카탈로그를 비운 별도 요청에서 기존 Ollama 경로를 재현했습니다. 추정 난이도는 `easy`였고, 첫 안내는 `procedure_removal_missing`, 재시도는 `procedure_action_or_check_missing`으로 거절됐습니다. 46.035초 뒤 단계가 비어 있는 `validation_failed` 응답이 반환됐습니다. 일반 교체 질문은 카탈로그의 조건부 가이드를 전문 A/S와 같은 검증기 및 이미지 연결 로직으로 확인합니다. 고장 증상과 추가 답변은 기존 진단 경로를 사용합니다. 검증 실패 코드는 난이도와 별도로 제공합니다.
- **주변 업체** · Market의 `nearby-as-places`는 완료된 본인 분석과 그 분석에 사용된 집을 함께 검증합니다. 새 일반 검색은 기존 분석을 전제로 하지 않는 별도 API이며 본인 JWT와 RLS로 `user_homes`의 좌표를 읽고 카카오 업종 검색을 호출합니다. 현재 개발 환경에는 `KAKAO_REST_API_KEY`와 실제 검증 계정 세션이 없습니다. [카카오 로컬 API](https://developers.kakao.com/docs/ko/local/dev-guide)

## 모의 제공자 테스트

- 기상청 모의 응답으로 부산 격자 우선 적용, 관측 시각과 별도 일 최저·최고 예보 발표 시각, 강수 확률, 인증 오류를 확인했습니다.
- 카카오와 Supabase 모의 응답으로 본인의 기본 집과 선택한 집, 다른 사용자 소유 행 거절, 위치 미동의 시 호출 차단, 질문 지역 우선, 업종과 반경 필터, 중복 업체 제거를 확인했습니다.
- 뉴스 모의 응답으로 최근 자료의 게시일, 별도 행사일, 중복 제거를 확인했습니다. 같은 채팅 요청에서 검토 가이드, 단계 이미지, 주변 검색을 함께 반환하는 흐름도 검증했습니다.
- 기존 경로 회귀 테스트를 포함해 Python 테스트 180개가 통과했습니다.

## 운영 설정과 웹·앱 작업

1. **Core 운영 설정** · 공공데이터포털에서 기상청 단기예보 조회서비스에 활용 신청한 뒤 `KMA_SERVICE_KEY`에 일반 인증키를 설정합니다. Market에서 쓰는 카카오 앱의 서버 REST API 키를 `KAKAO_REST_API_KEY`에 설정합니다. 승인된 세션으로 소유한 집이 조회되는지 확인하고 카카오 검색 결과까지 확인합니다. [설정 방법](../README.md#기상청-날씨와-주변-업체)
2. **웹사이트** · 기존 본문에는 `answer`를 사용합니다. 구조화된 표시에는 JSON 또는 NDJSON `done`의 `tools.news`, `tools.weather`, `tools.nearby`를 사용합니다. 사진은 `images`와 단계의 `image_ids`로 표시합니다. 날짜, 예보 시각, 위치 선택과 제공자 상태를 UI에 반영합니다. [웹 API 계약](../docs/web-ai-api.md#채팅-도구-결과)
3. **Market 일반 채팅 연결** · 추후 채팅을 연결할 때 기존 Supabase 세션, 선택한 `home_id`, 동의한 현재 좌표를 Core에 전달합니다. 일반 주변 검색에는 `/api/v1/web/search/nearby`를 사용하고, 기존 A/S 결과의 주변 검색에는 기존 `/api/v1/web/as/nearby`를 사용합니다. 작업 범위는 이 저장소의 Core와 검증 문서입니다.

대화 장기 기억, 입찰·낙찰 분석, Threads, 견적, RAG, 추가 학습, 자동 실행·업데이트는 이후 작업입니다. 새 도구는 Core의 도구 실행, 모델 제한, 인증, 사용량 제한과 응답 형식에 연결합니다. 사내 데이터에는 별도의 접근 권한이 필요합니다.
