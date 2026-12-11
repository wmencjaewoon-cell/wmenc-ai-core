# 계산과 반복 생성 검증

2026년 12월 10일 KST에 개발 Core를 Windows Ollama 0.40.21에 연결해 검증했습니다. 각 응답의 Ollama 청크와 Core의 NDJSON 이벤트를 같은 요청에서 수집했습니다. 웹 클라이언트는 수집한 응답을 로컬에서 다시 읽히고 기존 마크다운 컴포넌트로 렌더링했습니다.

## 실제 요청

| 요청 | 실제 결과 | Ollama 호출 및 시간 |
| --- | --- | --- |
| 수정 전 `올해 몇일 남았어` | 오늘을 포함한 22일이라고 답했습니다. 한 요청에서 받은 Ollama 청크 66개의 텍스트는 Core `delta`와 같았습니다. 이 요청에서는 신고된 251일·10일·21일 반복이 재현되지 않았습니다. | 1회, 5.704초 |
| 수정 후 `올해 몇일 남았어` | 연말까지 오늘 제외 21일, 포함 22일. `done_reason=calculation` | 0회, 0.003초 |
| `84㎡는 몇 평이야?` | 25.41평 | 0회, 0.002초 |
| `올해 몇 퍼센트 지났어?` | 오늘 제외 약 93.97%, 포함 약 94.25% | 0회, 0.001초 |
| `오늘부터 100일 뒤는 언제야?` | 2027년 3월 20일 토요일 | 0회, 0.001초 |
| 120,000원에서 15% 할인하고 고객 안내문 작성 | 모델 입력에 서버 계산값 102,000원을 전달했습니다. 모델 안내문과 서버 계산의 표시 금액이 일치했습니다. | 1회, 5.038초 |
| 같은 문장을 일반 텍스트로 여러 번 출력하는 시험 | Ollama에서 같은 문장 세 번째가 시작된 뒤 Core가 중단했습니다. 원본 25번째 청크까지 받았으며 Ollama는 아직 `done=false`였습니다. Core는 `done_reason=repetition`, `completion_status=incomplete`로 종료했습니다. | 1회, 0.712초 |
| 중단 직후 `안녕, 너는 누구야?` | `stop`으로 정상 완료 | 1회, 1.453초 |
| 반복 `print`가 포함된 파이썬 예제와 표 | 출력 3줄과 표 3행이 응답에 남았고 `stop`으로 정상 완료됐습니다. | 1회, 1.710초 |

실제 반복 시험에서 중복 문장은 Core나 웹에서 덧붙여진 것이 아니라 Ollama 청크에 있었습니다. 웹 클라이언트로 재생한 네 응답에서 누적 `delta`와 `done.answer`가 일치했습니다. 중단 응답은 기존 마크다운 화면에서 중단 안내가 표시됐지만 현 웹의 상태 저장 로직은 여전히 모든 `done`을 완료로 분류했습니다. 운영 웹에 로그인해 화면 상태를 검증하는 작업은 별도로 남아 있습니다.

## 회귀 검증

날짜의 시간대, 자정·연말·윤년, 월 단위 이동, 시작일과 종료일 포함, 소수 반올림과 단위 검증을 확인했습니다. 0으로 나누기, 잘못된 수식, 허용 범위를 넘는 계산에서 오류 결과를 반환합니다. 모델 모의 스트림에서는 날짜 숫자만 바뀌는 반복도 확인했고, 제품 검색의 취소 정리가 끝나기 전에도 다음 요청이 모델 슬롯을 사용하는지 확인했습니다. 기존 코드 블록과 표의 반복 행은 유지했습니다.

기존 180개를 포함한 Python 테스트 201개와 Market Edge의 v3 콜백 및 주변 검색 호환성 검사가 통과했습니다.

## 변경 파일

- 계산과 단위 · `app/calculation.py`, `app/calculation_math.py`, `app/calculation_values.py`, `app/date_time.py`, `app/tool_schema.py`
- 모델 출력과 연결 정리 · `app/repetition.py`, `app/ollama.py`, `app/api.py`, `app/grounded_answer.py`, `app/schemas.py`
- 설정 · `.env.example`, `app/config.py`
- 검증 · `tests/test_calculation.py`, `tests/test_chat_generation.py`, `tests/test_image_search.py`
- 운영과 연동 문서 · `README.md`, `docs/web-ai-api.md`

## 운영과 웹 연동

`WM_AI_CHAT_MAX_TOKENS=2048`, `WM_AI_CHAT_LONG_MAX_TOKENS=3072`, `WM_AI_CHAT_REPEAT_PENALTY=1.12`가 기본값입니다. 일반 채팅에는 의도에 따라 더 낮은 출력 한도를 적용할 수 있습니다. 코드·표·상세 응답은 별도 한도를 사용합니다. Ollama의 접속과 생성 타임아웃 및 기존 공통 모델 동시 실행 한도는 해당 설정을 따릅니다. [Ollama API](https://docs.ollama.com/api/chat) · [Ollama 생성 옵션](https://docs.ollama.com/modelfile)

웹에서는 `completion_status=incomplete`를 부분 응답으로 표시하고 그 본문을 다음 대화 이력에서 제외하면 됩니다. 계산 카드를 추가한다면 `tools.calculations[]`의 결과와 오류 상태를 사용합니다. 변경 범위는 Core와 검증 문서입니다. [웹 API 계약](../docs/web-ai-api.md#계산과-미완료-응답-표시)
