# 사용자별 대화 기억 검증

2026-12-21 KST

## 기존 연동 확인

- GitHub `main`의 `5b1bb8e`에는 계정별 브라우저 `localStorage`가 있었습니다. 작업 중 Mac Web에 IndexedDB와 Supabase 동기화가 추가된 것을 확인했습니다. 최종 Core는 Web의 `wm_ai_conversations`, `wm_ai_conversation_entries`와 `20261221000000_wm_ai_conversation_history.sql`의 계약을 재사용합니다. Core는 별도 대화 테이블 없이 읽기 전용 RPC를 사용합니다.
- Web과 Market의 Supabase 설정은 같은 프로젝트를 가리켰습니다. 운영 Data API의 비인증 스키마 조회는 401이므로 Web 마이그레이션이 운영에 적용됐는지는 판정하지 않았습니다.
- Mac Web의 `previousMessages()`를 직접 실행해 완료된 사용자 질문과 답변이 순서대로 이어지고 미완료 모델 답변이 제외되는 것을 확인했습니다. Core와 Ollama 클라이언트는 제한 이내 메시지의 순서와 역할을 보존했습니다. 이전 구현에는 일반 모델에 전달할 이력의 별도 예산이 없었습니다.

## 실제 Windows Ollama

실제 Windows Ollama의 `qwen3-vl:8b-instruct`와 Mac FastAPI를 연결했습니다. 인증은 합성 A/B 계정의 로컬 Supabase Auth 대역을 사용했습니다. 격리된 PostgreSQL에 Web 마이그레이션과 Core 조회 SQL을 순서대로 적용했습니다. 실제 Web의 `previousMessages()`와 기록 변환 함수로 Web 요청 및 동기화 행을 만들었습니다. Core를 재시작한 뒤 그 방에 현재 질문만 보냈습니다. 운영 계정과 운영 DB에는 데이터를 쓰지 않았습니다.

| 검증 | 결과 | 모델 입력·출력 토큰 | 첫 delta | 전체 |
| --- | --- | --- | --- | --- |
| Web JSON의 이전 답변 전달 | 앞선 `assistant`에만 넣은 `EXHIBIT-VIOLET-614` 반환 | 582 / 12 | — | 4.490초 |
| Web NDJSON과 기록 동기화 | `AURORA-4721` 및 `done` 확인. Web 형식으로 방 1개와 질문·답변 2행 저장 | 549 / 27 | 0.682초 | 0.682초 |
| Core 재시작 후 같은 방 | 인증된 `/api/v1/chat`에서 과거 `messages` 없이 `AURORA-4721` 반환 | 603 / 9 | — | 0.305초 |
| 같은 계정의 다른 방 | 관련 타일 질문의 `AURORA-4721`을 NDJSON `done`으로 반환 | 706 / 27 | 0.753초 | 0.753초 |
| 다른 계정에 같은 방 UUID 전송 | “확인할 수 없습니다” 응답, 상대 계정의 값 생략 | 538 / 45 | 0.916초 | 1.113초 |

모든 요청에서 HTTP 200과 `Cache-Control: no-store`를 확인했습니다. 각 요청은 모델을 한 번, 기억을 최대 한 번 조회했습니다. Core가 기록을 쓴 횟수는 0회였습니다. 시각은 로컬 Core와 격리 DB를 사용한 실측값입니다. 대화 모델의 최초 로드 시간과 운영 Supabase 왕복 시간은 이 측정에서 분리하지 않았습니다.

### 임베딩 검토

실제 Ollama `/api/embed`에서 `nomic-embed-text:latest`의 768차원 벡터를 받았습니다. 한국어 질문 1개와 후보 문서 2개를 한 번에 평가했을 때 전체 19.899초, 모델 로딩 13.826초였습니다. 해당 표본의 코사인 유사도는 관련 문장 0.705, 무관한 문장 0.687이었습니다. 대화 모델의 `/api/ps`에서 `num_ctx` 4096 상태의 GPU 메모리 보고값은 약 5.07 GiB였습니다. 이번 기억 조회는 PostgreSQL 키워드 검색으로 동작합니다. [Ollama 임베딩 API](https://docs.ollama.com/api/embed)

## 회귀 테스트와 적용 상태

- Python 320개, Market Edge 계약 검사, 수정된 Mac Web의 격리 복사본 `lint`·`build`가 통과했습니다. 신규 Core 회귀 검사는 이력 예산, Web 메시지 전달, 동일 방 복원, 다른 방 관련성, 계정 격리, 민감 질문의 조회 제외와 안전 경로를 포함합니다.
- `tests/check_chat_memory_rls.mjs`의 PostgreSQL 검사에서 Web 저장 스키마의 A/B 본인 조회, 교차 조회·삭제 차단, 타인 UUID 삽입 차단, 익명 차단과 재오픈 이후 복구가 통과했습니다. 미완료 재시도 및 더 최근 답변으로 대체된 이전 기록의 필터도 확인했습니다.
- [기억용 SQL](../docs/supabase-chat-memory.sql)은 로컬 검증에 적용했습니다. 운영 Supabase의 두 실계정 RLS와 운영 HTTPS의 장기 기억은 미검증입니다. 운영 SQL 적용과 기억 활성화는 승인된 프로젝트에서 별도로 진행합니다. [설정 및 검증 절차](../README.md#서버-대화-기억)

변경한 Core 파일은 `app/chat_memory.py`, `app/api.py`, `app/config.py`, `app/prompts.py`, `app/schemas.py`, `app/supabase.py`, `.env.example`입니다. 운영·연동 문서는 `README.md`, `docs/web-ai-api.md`, `docs/supabase-chat-memory.sql`에 있고 검증 코드는 `tests/test_chat_memory.py`와 `tests/check_chat_memory_rls.mjs`에 있습니다.
