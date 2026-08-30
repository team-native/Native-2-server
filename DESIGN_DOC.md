# 보이스피싱 예방 · 시니어 맞춤형 송금 서비스 — 설계 문서

기준 명세: [FN-001] ~ [FN-006]
스택: Python 3.12 + FastAPI + Mangum(Serverless, AWS Lambda 배포 가정)

---

## 1. API 설계 요약 (API Design Summary)

### 1.1 엔드포인트 목록

| FN | Method | URL | Request Body 핵심 필드 | 성공 응답 | 실패 응답 |
|---|---|---|---|---|---|
| FN-001 | POST | `/api/v1/conversations/upload` | `multipart/form-data`: `user_id`, `file`(png/jpg, ≤10MB) | `201` `{ image_id, preview_url, status:"COMPLETED" }` | `415`(형식 오류) `413`(용량 초과) |
| FN-001 | GET | `/api/v1/conversations/{image_id}` | - | `200` `{ image_id, preview_url }` | `404` |
| FN-002 | POST | `/api/v1/conversations/{image_id}/analyze` | `{ }` (path param만 사용) | `200` `{ risk_level:"안전|주의|위험", risk_score, keywords[], status:"COMPLETED" }` | `422`(OCR 실패) `200`(폴백, `mode:"BASIC_ACCOUNT_ONLY"`) |
| FN-003 | POST | `/api/v1/accounts/verify` | `{ bank_code, account_number, holder_name? }` | `200` `{ account_status:"정상|의심|신고", report_count, status:"COMPLETED" }` | `422`(형식 오류, `NULL` 반환) `200`(폴백, `mode:"DELAYED"`) |
| FN-004 | POST | `/api/v1/transfers/{transfer_id}/amount` | `{ amount }` | `200` `{ amount_tier:"소액|중액|고액", amount, status:"COMPLETED" }` | `422`(0 이하/음수/비숫자, `NULL` 반환) |
| FN-005 | GET | `/api/v1/transfers/{transfer_id}/template` | query: `amount_tier` | `200` `{ template_type, ui_components[], confirm_steps }` | `200`(누락 시 기본값 `소액` 템플릿으로 대체) |
| FN-006 | POST | `/api/v1/transfers/{transfer_id}/guidance` | `{ }` | `200` `{ summary, share_link, status:"COMPLETED" }` | `200`(공유 미지원 기기, `share_link`는 클립보드 복사용 텍스트로 대체) |

공통 규칙
- 모든 응답은 `{ data, error, request_id, timestamp }` 래핑 구조를 따른다.
- 인증은 `Authorization: Bearer <JWT>` 헤더, 미인증 시 `401`.
- 상태값(`ACTIVE/RUNNING/COMPLETED/NULL`)은 각 리소스의 `status` 필드로 노출한다.

### 1.2 타임아웃 / 폴백(Fallback) 처리 로직

**[FN-002] 외부 AI API (Claude/Codex) 호출**
- 타임아웃: 5초(연결) / 12초(응답) — `asyncio.wait_for` 사용
- 1차 실패 시 1회 재시도(backoff 300ms)
- 최종 실패(타임아웃/5xx) → `RUNNING` 상태에서 즉시 폴백:
  - 응답을 `200`으로 유지하되 `mode:"BASIC_ACCOUNT_ONLY"`, `risk_level:null` 반환
  - 사용자에게 "AI 분석이 지연되어 계좌 기본 검증만 진행합니다" 배너 노출
  - 시스템 로그/알림(Slack, CloudWatch Alarm)으로 장애 통지

**[FN-003] 사기 DB / 피싱 신고 API 조회**
- 타임아웃: 3초
- 실패 시 즉시 재시도 없이 폴백:
  - `mode:"DELAYED"`, `account_status:"UNKNOWN"` 반환, "계좌 조회 지연" 문구 노출
  - 백그라운드 큐(SQS)에 재조회 작업 등록, 완료 시 push/polling으로 결과 갱신
- 회로차단(circuit breaker): 최근 1분 내 실패율 50% 초과 시 10초간 해당 API 호출을 건너뛰고 곧바로 `DELAYED` 반환

---

## 2. 데이터 흐름 및 상태 전이 (State Transition Map)

### 2.1 상태 전이 규칙 (모든 기능 공통)

```
ACTIVE ──(트리거 발생)──▶ RUNNING ──(정상 처리)──▶ COMPLETED
                              │
                              └──(검증 실패/폴백 조건)──▶ NULL(예외) 또는 COMPLETED(폴백 모드)
```

- `ACTIVE`: 선행 조건 충족, 사용자 액션 대기
- `RUNNING`: 서버 처리 중(OCR, AI 호출, DB 조회 등 비동기 작업)
- `COMPLETED`: 처리 성공, 다음 기능으로 데이터 전달 가능
- `NULL`: 입력값 자체가 유효하지 않아 진행 불가(재입력 필요, 다음 기능으로 데이터 전달 불가)

### 2.2 기능 간 데이터 전달 시퀀스

```
[FN-001] 이미지 업로드 (image_id, preview_url)
      │  COMPLETED 시 image_id 전달
      ▼
[FN-002] OCR + AI 위험도 분석 (image_id 입력 → risk_level, risk_score 출력)
      │  COMPLETED 시 risk_level 전달 (송금 화면 경고 배너에 사용)
      ▼
[FN-003] 계좌 검증 (계좌번호 입력 → account_status 출력)  ※ FN-002와 병렬 또는 자동 트리거 가능
      │  COMPLETED 시 account_status 전달
      ▼
[FN-004] 송금 금액 입력 → 구간 분류 (amount → amount_tier)
      │  COMPLETED 시 amount_tier 전달
      ▼
[FN-005] 액수별 맞춤 템플릿 렌더링 (amount_tier 입력 → UI 구성 출력)
      │  amount_tier 누락/NULL 시 '소액' 기본 템플릿으로 폴백
      ▼
[FN-006] 시니어용 쉬운 안내 페이지 (risk_level + account_status + amount_tier 종합 → 요약/공유링크)
```

핵심: FN-002(AI 위험도)와 FN-003(계좌 검증)의 결과가 모두 FN-006 요약 데이터에 합류하며, FN-004→FN-005는 단방향 파이프라인(구간 분류 결과가 UI 템플릿 선택의 유일한 입력)이다.

---

## 3. 예외 상황 및 에러 핸들링 매트릭스 (Edge Case Matrix)

| 예외 상황 | 해당 기능 | 사용자 노출 메시지 | 시스템 처리 정책 |
|---|---|---|---|
| 네트워크 순간 끊김(업로드 중단) | FN-001 | "업로드가 중단되었어요. 다시 시도해 주세요" | 부분 업로드 파일 삭제, 재시도 버튼 활성화(최대 3회) |
| OCR 부분 인식(글자 일부만 판독) | FN-002 | "일부 내용만 읽혔어요. 더 선명한 사진으로 다시 시도해 볼까요?" | `confidence_score < 0.6`이면 부분 인식으로 간주, 재업로드 유도 + 인식된 부분만으로 참고용 분석 제공 |
| 복수 사기 이력 계좌(다건 신고) | FN-003 | "이 계좌는 여러 차례 신고된 이력이 있어요. 송금을 멈춰주세요" | `report_count ≥ 2`이면 `account_status:"신고"` 강제 지정, 송금 버튼 2차 확인(자녀 확인) 강제 |
| 동일 이미지 중복 업로드 | FN-001 | "이미 분석 중인 대화예요" | 파일 해시(SHA-256) 비교 후 기존 `image_id` 재사용, 중복 분석 요청 방지 |
| 외부 AI API 응답 지연(타임아웃) | FN-002 | "AI 분석이 지연되어 기본 검증만 진행할게요" | 위 1.2절 폴백 로직 적용, `RUNNING`→`COMPLETED(BASIC_ACCOUNT_ONLY)` |
| 사기 DB 조회 서비스 점검 | FN-003 | "계좌 조회가 지연되고 있어요. 잠시 후 다시 확인해요" | `DELAYED` 모드, 비동기 재조회 후 결과 갱신 알림 |
| 동시 다중 요청(같은 사용자 중복 클릭) | FN-002, FN-003, FN-004 | (별도 메시지 없음, 버튼 비활성화) | Idempotency-Key 헤더 기반 중복 요청 무시, 진행 중이면 기존 작업 상태 반환 |
| 계좌번호 자릿수 오류 | FN-003 | "계좌번호를 다시 확인해 주세요" | `422`, `status:"NULL"`, 다음 단계 진행 차단 |
| 송금액에 특수문자/공백 포함 | FN-004 | "숫자만 입력해 주세요" | 서버 측 정규식 검증 실패 시 `422`, `NULL` |
| 세션 만료(고연령층 입력 지연으로 토큰 만료) | 전체 | "잠시 자리를 비우셨네요. 처음부터 다시 시작할게요" | `401` 발생 시 진행 중이던 임시 데이터(업로드 이미지 등)는 24시간 보관 후 자동 삭제, 재로그인 시 이어하기 제안 |
| 공유 기능 미지원 기기 | FN-006 | "공유 대신 링크를 복사했어요" | Web Share API 미지원 시 클립보드 복사로 자동 대체 |
| 이미지 해상도 과도하게 낮음 | FN-001/FN-002 | "사진이 흐려서 잘 안 보여요. 밝은 곳에서 다시 찍어주세요" | 업로드 시점에 최소 해상도(예: 600px) 미달이면 사전 경고, OCR 단계로 넘기지 않음 |

---

## 4. 핵심 테스트 케이스 (QA Test Cases)

### FN-001 대화 캡쳐 이미지 업로드

| TC ID | 구분 | 사전조건 | 입력값 | 수행 단계 | 기대 결과 |
|---|---|---|---|---|---|
| TC-001-01 | Happy | 로그인 완료 | JPG, 2MB | 파일 선택 → 업로드 | `201`, `status:COMPLETED`, 미리보기 노출 |
| TC-001-02 | Negative | 로그인 완료 | PDF 파일 | 파일 선택 → 업로드 | `415`, "지원하지 않는 파일 형식" 메시지 |
| TC-001-03 | Boundary | 로그인 완료 | 정확히 10MB 초과(10.1MB) PNG | 업로드 시도 | `413`, 업로드 차단 |

### FN-002 AI 기반 대화 맥락 분석 및 위험도 측정

| TC ID | 구분 | 사전조건 | 입력값 | 수행 단계 | 기대 결과 |
|---|---|---|---|---|---|
| TC-002-01 | Happy | FN-001 완료(선명한 이미지) | image_id | "위험도 분석하기" 클릭 | `200`, `risk_level` 중 하나 반환, `status:COMPLETED` |
| TC-002-02 | Negative | 저해상도/흐린 이미지 업로드됨 | image_id | 분석 요청 | OCR confidence < 0.6 → 재업로드 안내 문구 노출 |
| TC-002-03 | Boundary | AI API 응답 12초 초과 지연 상황 모킹 | image_id | 분석 요청 | 폴백 동작: `mode:"BASIC_ACCOUNT_ONLY"`, `200` 응답, 지연 알림 배너 |

### FN-003 송금 대상 사기 의심 계좌 검증

| TC ID | 구분 | 사전조건 | 입력값 | 수행 단계 | 기대 결과 |
|---|---|---|---|---|---|
| TC-003-01 | Happy | 로그인 완료 | 정상 은행코드+계좌번호 | 계좌 검증 요청 | `200`, `account_status:"정상"` |
| TC-003-02 | Negative | 로그인 완료 | 계좌번호에 문자 포함("123가456") | 계좌 검증 요청 | `422`, `status:"NULL"`, 진행 차단 |
| TC-003-03 | Boundary | 신고 이력 2건 이상인 테스트 계좌 | 해당 계좌번호 | 계좌 검증 요청 | `account_status:"신고"` 강제, 2차 확인 단계 노출 |

### FN-004 송금 금액 기반 액수 구간 자동 분류

| TC ID | 구분 | 사전조건 | 입력값 | 수행 단계 | 기대 결과 |
|---|---|---|---|---|---|
| TC-004-01 | Happy | 송금 대상 지정 완료 | 500,000원 | 금액 입력 → 다음 | `200`, `amount_tier:"중액"`(예시 기준) |
| TC-004-02 | Negative | 송금 대상 지정 완료 | -10,000원 | 금액 입력 → 다음 | `422`, `status:"NULL"` |
| TC-004-03 | Boundary | 송금 대상 지정 완료 | 0원 | 금액 입력 → 다음 | `422`, `status:"NULL"`, 진행 중단 |

### FN-005 액수별 맞춤 송금 템플릿 제시

| TC ID | 구분 | 사전조건 | 입력값 | 수행 단계 | 기대 결과 |
|---|---|---|---|---|---|
| TC-005-01 | Happy | FN-004 완료(`amount_tier:"고액"`) | amount_tier=고액 | 템플릿 자동 렌더링 | 자녀 확인 유도 + 2차 검증 UI 노출 |
| TC-005-02 | Negative | `amount_tier` 값 누락(NULL 전달) | amount_tier=null | 템플릿 렌더링 요청 | 기본값 "소액" 템플릿으로 대체 렌더링 |
| TC-005-03 | Boundary | 정의되지 않은 구간값 전달(오류 데이터) | amount_tier="초고액" | 템플릿 렌더링 요청 | 알 수 없는 값 → "소액" 기본 템플릿 폴백 + 로그 기록 |

### FN-006 고연령층 부모 및 자녀용 쉬운 안내 페이지 제공

| TC ID | 구분 | 사전조건 | 입력값 | 수행 단계 | 기대 결과 |
|---|---|---|---|---|---|
| TC-006-01 | Happy | 위험도 분석 및 템플릿 할당 완료 | transfer_id | "자녀에게 물어보기" 클릭 | `200`, 요약 페이지 + 공유 링크 생성 |
| TC-006-02 | Negative | Web Share API 미지원 브라우저 환경 | transfer_id | 공유 버튼 클릭 | 공유 대신 링크 클립보드 복사로 대체, 안내 토스트 노출 |
| TC-006-03 | Boundary | FN-002/FN-003 결과가 일부 누락(폴백 모드로 진행됨) | transfer_id | 안내 페이지 생성 요청 | 누락된 항목은 "확인 불가"로 표기, 나머지 정보로 요약 정상 생성 |