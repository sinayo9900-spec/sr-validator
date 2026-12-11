# S/R 오류 사전 검증기 (sr-validator)

선적요청서(S/R)를 Claude로 읽어 항목을 뽑고, **B/L 발행 전에** 부킹 대조와 해운 규칙으로 오류·경고를 잡아 주는 Streamlit 도구입니다. 검토·수정·확인·화주 연락 초안·수정 이력(추가 전용, 권한 확인)까지 서류팀의 하루 흐름으로 만들었습니다.

## 해결하는 문제

선사 서류팀은 화주가 보낸 S/R(PDF·엑셀·메일)을 확인해 B/L을 만듭니다. S/R 오류는 B/L 정정으로 이어지고 정정은 비용입니다. 선사가 공개한 한국 요금표 기준(2026-12-11 확인):

- Hapag-Lloyd: B/L Amendment Fee(MAF) 정정 1건당 KRW 60,000 — [Local Charges Update Overview Q1 2024, 16쪽](https://www.hapag-lloyd.com/content/dam/website/downloads/press_and_media/publications/Hapag-Lloyd_Local_Charges_Update_Overview_Q12024.pdf)
- Maersk: Transport Document Amendment Fee(AME, 서류 정정비) KRW 55,000 — [머스크 수출 Surcharge Tariff(2025-07-01 기준)](https://www.maersk.com/~/media_sc9/maersk/local-information/files/asia-pacific/korea/overview-useful-links/surcharge-tariff-2024.pdf)

서류에서 글자를 뽑아 주는 도구는 이미 있습니다. 이 프로젝트는 **뽑은 뒤의 검증**에 집중합니다. 발행 전에 틀린 곳을 이유와 함께 보여 줍니다.

## 데모

<!-- TODO(사용자): 30초 이내 GIF를 docs/demo.gif로 저장한 뒤 아래 줄을 ![데모](docs/demo.gif)로 교체 -->
(데모 GIF 준비 중)

## 업무 흐름

```
작업 목록(마감 순) → 서류 검토(형광펜·정렬) → 수정·재검사 / 경고 확인 → 확인 메일 초안 → 검토 완료 → 수정 이력
        ↑ [새 S/R 등록]: 파일을 올리면 그 자리에서 추출·검사
```

- 작업 목록: 마감까지 남은 시간(2시간 이내 빨강, 6시간 이내 주황), 담당 배정(가져가기·넘기기).
- 서류 검토: 오류 값은 빨간 형광펜, 경고 값은 노란 형광펜. 값 수정 시 사유 종류(AI가 잘못 읽음 / 서류 자체 오류)를 남김. 오류·미확인 경고가 남아도 사유를 적고 강행 완료할 수 있고, 이력에 "강행 완료"로 빨갛게 남음.
- 확인 메일 초안은 규칙 결과로 만든 템플릿, [AI로 다시 쓰기]만 Claude 사용.
- 확인 메일: [메일 앱으로 열기] 뒤 "보냈나요? [예]"를 누르면 이력에 '화주 연락'이 기록됩니다(앱이 직접 발송하지는 않음).
- 권한 3종: 담당자(등록·수정·확인·연락·완료·배정) / 조회 전용(보기만) / 관리자(담당자 권한 + 승인·관리 권한, 해당 화면은 다음 단계).

<!-- TODO(사용자): 화면 캡처 3장(작업 목록, 서류 검토, 수정 이력)을 docs/ 아래에 저장하고 여기에 삽입 -->
(화면 캡처 준비 중)

## 검증 규칙

`src/sr_validator/rules.py`의 규칙 코드 11개입니다. 오류는 규칙상 확정적으로 틀림, 경고는 담당자 확인이 필요한 경우입니다. 각 규칙에 단위 테스트가 있습니다.

| 코드 | 등급 | 내용 |
|---|---|---|
| `REQUIRED_MISSING` | 오류 | 필수 항목 누락(부킹번호, Shipper, Consignee, POL, POD, 품명, 총중량, 컨테이너 번호·타입) |
| `CNTR_FORMAT` | 오류 | 컨테이너 번호 형식(영문 3자 + U/J/Z + 숫자 7자리) |
| `CNTR_CHECK_DIGIT` | 오류 | ISO 6346 체크숫자 불일치(올바른 값을 함께 표시) |
| `BOOKING_NOT_FOUND` | 오류 | 부킹 표에 없는 부킹번호 |
| `BOOKING_MISMATCH` | 오류 | 부킹과 다른 선명/항차, POL, POD, Shipper, 컨테이너 타입·수량 |
| `PORT_UNKNOWN` | 오류 | 알 수 없는 항구 코드(POL, POD, 인도지) |
| `DG_NO_UN` | 오류 | 위험물 표시인데 UN 번호 없음 |
| `OVER_MAX_PAYLOAD` | 오류 | 컨테이너 타입별 최대 적재중량 초과 |
| `HS_FORMAT` | 오류 | HS 코드가 숫자 6자리 이상이 아님 |
| `VGM_MISMATCH` | 경고 | VGM과 (화물중량 + 컨테이너 자체중량)의 차이가 허용치 초과 |
| `PKG_SUM_MISMATCH` | 경고 | 컨테이너별 포장 수 합계와 총 포장 수 불일치 |

자체중량·최대 적재중량·허용 차이(500kg)는 **대표값**입니다(`src/sr_validator/reference.py`). 실제 컨테이너 제원이나 선사 기준이 아닙니다.

## 설계 판단

- **AI는 읽기, 판단은 규칙.** Claude는 서류에서 값을 뽑고 메일 문장을 쓸 뿐이고, 오류·경고는 위 규칙 코드만 냅니다. 같은 추출값이면 결과가 같고 이유를 설명할 수 있습니다.
- **사람이 최종 결정.** 값 수정, 경고 확인, 강행 완료는 모두 사람이 사유와 함께 남깁니다.
- **추가 전용 이력.** 이력은 DB 트리거로 수정·삭제가 막혀 있습니다.
- **데모의 AI 결과는 실제 값.** 데모 건의 추출은 실제 Claude 호출 결과(`data/demo/extractions.jsonl`)이고, AI 오류를 꾸며내지 않습니다. 데모 이력의 "AI가 잘못 읽음"은 실제 추출과 정답의 차이에서만 만들어집니다.

## 검증과 보안

- 판정은 규칙 코드가 하고 AI 출력은 값으로만 쓰입니다(`rules.py`). 서류 속 문장이 판정 방식을 바꿀 수는 없지만, 추출값 자체는 틀릴 수 있어 담당자가 원문 형광펜과 대조합니다.
- Claude 호출은 `claude -p` 하나이고 격리 옵션을 켭니다: 내장 도구 없음(`--tools ""`), MCP 없음(`--strict-mcp-config`), 설정·플러그인 없음(`--setting-sources ""`, `--disable-slash-commands`), 세션 저장 없음(`--no-session-persistence`), 호출마다 빈 임시 폴더에서 실행, 프롬프트는 stdin으로 전달(`extract/claude_cli.py`).
- 서류 글자는 지시가 아니라 데이터로 취급하도록 추출·메일 프롬프트에 명시합니다(`extract/claude_cli.py`, `outputs.py`).
- 이력은 추가 전용: `history` 테이블의 UPDATE·DELETE·REPLACE를 DB 트리거가 막습니다(`store.py`).
- 권한 확인은 화면이 아니라 `workflow` 함수 안에서 합니다. 버튼을 숨겨도 함수를 직접 부르면 `PermissionError`이고, 역할은 세션 값이 아니라 매 실행마다 DB에서 다시 읽습니다(`workflow.py`, `ui_common.current_user`).
- 서류에서 온 값은 마크다운에 넣기 전에 이스케이프하고 공백·줄바꿈을 한 줄로 접으며(`md_escape`), 이력 표는 HTML 이스케이프 후 그립니다.
- 이력 CSV는 `=` `+` `-` `@` 탭 CR로 시작하는 셀 앞에 작은따옴표를 붙여 엑셀 수식 실행을 막습니다.
- 다음 단계: 메일함에서 시작하는 에이전트의 프롬프트 인젝션·과도한 권한 평가는 [메일 접수 에이전트 설계](docs/superpowers/specs/2026-12-11-메일접수-에이전트-design.md)에 정리했습니다. 아직 구현하지 않았습니다.

## 실행 방법

필요한 것: Python 3.12 이상, [uv](https://docs.astral.sh/uv/). 추출 단계에는 로그인된 Claude Code CLI(`claude`)가 필요합니다.

```bash
uv sync

# 1. 합성 데이터 생성 (선택: 저장소에 이미 data/demo/ 12건이 들어 있음)
uv run python -m sr_validator.generator --n 12 --seed 7 --out data/demo

# 2. 데모 서류를 실제 Claude로 추출 (Claude Code CLI 로그인 필요, 파일당 약 $0.04, 이미 추출된 파일은 건너뜀)
uv run python scripts/extract_demo.py

# 3. 데모 DB 채우기 (data/app.db를 새로 만듦. 앱을 먼저 종료)
uv run python scripts/seed_demo.py

# 4. 앱 실행
uv run streamlit run app.py

# 테스트
uv run python -m pytest -q
```

Windows에서 exe 실행 파일이 막혀 있으면 `python -m uv run python -m streamlit run app.py`처럼 `python -m`으로 실행하세요.

데모 계정(데모 전용 합성 계정, 실제 계정 아님):

| 아이디 | 역할 | 비밀번호 |
|---|---|---|
| `damdang` | 담당자 | `demo1234` |
| `admin` | 관리자 | `demo1234` |
| `viewer` | 조회 전용 | `demo1234` |

## 추출 결과 (Claude)

데모 세트 12건(합성, PDF 표 양식·PDF 서한 양식·엑셀·메일 텍스트 각 3건)을 실제 `claude -p`로 추출한 결과입니다. 그중 6건에는 규칙별 서류 오류를 일부러 하나씩 심었습니다.

| 항목 | 값 |
|---|---|
| 파일 수 | 12 |
| 정답과 다른 항목 | 0 / 384 (단위·표기 정규화 후, `scripts/seed_demo.py`와 같은 비교) |
| 총 비용 | $0.465 (CLI가 보고한 API 환산값) |
| 건당 비용 | 평균 $0.039 (최소 $0.034 ~ 최대 $0.044) |
| 건당 시간 | 5.6 ~ 8.7초 (평균 6.7초) |

해석에 주의: 12건뿐인 작은 합성 표본이고 양식도 이 프로젝트의 생성기가 만든 4종이라 실제 서류의 정확도를 뜻하지 않습니다. 지금은 Claude만 측정했고, 다른 추출 방식과의 비교는 아직 없습니다. 이 표본에서 AI가 잘못 읽은 값이 없으므로 데모 이력에는 "AI가 잘못 읽음" 수정이 만들어지지 않습니다.

## 한계와 다음 단계

- 아직 없음: 수정본(버전) 비교, 통계, 관리 화면, 화주 연락 전용 화면(회신 추적 등).
- 검증은 대표값 기반 규칙입니다. 항구 코드·컨테이너 제원은 일부만 담았고, HS 코드는 형식만 검사합니다(품명과의 일치 검사 없음).
- 다음 단계 후보: BERT 토큰 분류와의 비교·라우팅, 스캔 PDF OCR, HS 코드 RAG, 메일 접수 에이전트(위 설계 문서).
- Streamlit·SQLite·1인 로컬 사용 기준입니다. 실서비스라면 웹 프레임워크로 분리하고 ICC 연동이 필요합니다(현재는 CSV로 만든 가짜 부킹 표).
- 모든 데이터는 직접 만든 합성 데이터이고 실제 고객 데이터는 없습니다.

---

개인 포트폴리오 프로젝트이며 고려해운(KMTC)과 무관합니다. 모든 데이터는 합성 데이터입니다.
