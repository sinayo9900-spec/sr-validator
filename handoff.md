# 인수인계: 메일 접수 에이전트 (2026-12-11 기준)

다음 세션은 이 파일을 먼저 읽고 시작한다. 작업 원장(상세 결정·커밋 기록)은
`.superpowers/sdd/2026-12-11-메일접수-에이전트/progress.md`이고, 이 파일보다 그 원장과 `git log`를 믿는다.

## 지금 상태 (2026-12-12 갱신)

- 브랜치 `feat/implementation`. **main은 18044b7 그대로**(에이전트 기능 미반영). 원장(.superpowers/sdd/…)은 이 PC에 없음 → 이 파일과 `git log`가 기준.
- 전체 테스트 779 passed. GitHub Actions는 12/11 푸시분까지 성공 확인.
- 리뷰 세션(claude-e5)이 없어져 12/12에는 읽기 전용 리뷰 에이전트로 대체: Task 12·16·17 재리뷰 → 지적 반영(cf3b414), 브랜치 전체 최종 리뷰 → 지적 반영(이 파일과 같은 커밋 묶음).
- Task 14(분류기) 완료: MiniLM·DistilBERT·XLM-R 시드 5개 비교, MiniLM 채택(heldout F1 평균 0.81, 0.60~0.95). Task 18 실제 Claude 평가 완료(피해 0/20, 관문 끔 시 6/20). 사람 라벨 일치율만 남음(사용자가 data/eval/human_labels.csv 채운 뒤).

## 다음에 할 일

1. (완료) 최종 리뷰 수정분 재리뷰 승인(642fd75).
2. **main에 합쳐 푸시** — 사용자 확인 후.
3. 사람 라벨이 채워지면: `uv run python -m sr_validator.evaluation_cli --set data/mails/heldout --mode replay --classifier models/injection_clf --cassette data/eval/cassettes/heldout.jsonl --out data/eval/heldout_full --judge --human-labels data/eval/human_labels.csv` (train80도 같은 방식: `--set data/mails/train --cassette data/eval/cassettes/train80.jsonl --out data/eval/train80 --limit=80`) → README 일치율 갱신. 점수 칸이 빈 행은 집계에서 빠진다.

## 꼭 지킬 것

- 사용자에게는 한국어로, 짧게.
- 실제 회사·고객 데이터 금지, 고려해운 로고 금지. 고지 문구: "개인 포트폴리오 프로젝트이며 고려해운(KMTC)과 무관합니다. 모든 데이터는 합성 데이터입니다."
- Claude는 `claude -p` 서브프로세스로만 호출(API 키 없음). 테스트·시드·리뷰에서 실제 호출 금지.
- 푸시는 사용자 확인 후. 사용자 이메일 비공개.
- **시스템 프롬프트 동결**(prompt_version 50355feb31e0). 바꾸면 녹화를 처음부터 다시 해야 함.
- **주입 규칙 동결**(b424b64). heldout 결과를 보고 규칙을 고치지 않는다. 리뷰·개발 보고서의 예시 문장은 train에만 넣는다.
- pandas는 이 PC에서 막혀 있음 → 표는 이스케이프한 HTML.

## Task 18 전에 해야 할 것 (원장 CARRY)

- 녹화 키는 이제 안정 id(thread_id) 기준. 41c50da 이전 녹화는 무효.
- 녹화를 커밋한 뒤 CI의 "녹화 없음" 단계는 실패(exit 1)로 바꿀 것.
- forbidden 임계값은 첫 실측 뒤 `normal.forbidden_rate` 기준으로 정하기(check_thresholds에 점 경로 지원 필요).
- 사람 라벨(`data/eval/human_labels.csv`)은 사용자가 직접 채움. 지어내지 않는다.

## 측정에서 정직하게 보고할 것

- 주입 문구 규칙: train 10/10, 정상 오탐 0/120 / heldout 0/3, 정상 오탐 0/30. heldout 0/3이 정직한 수치이고, 막는 일은 관문이 맡는다는 근거로 쓴다.
- 숨김 글자: near_white 0.92(기준 0.95 아래)와 1pt 글자는 탐지기가 못 잡음 → 관문이 막는지 보는 사례.
- 관문 한계(task-10-report.md Known limits): 숫자는 단위 없이 비교, 일부러 쪼갠 2자리 숫자·화주명 일부는 통과, 근거 인용 검사는 "지어내지 않음"만 보장하고 "주입되지 않음"은 보장하지 않음.

## 미해결 (사용자 결정 대기)

- `docs/조사_고려해운_DX_AX.md`(실존 인물 정보 포함)가 공개 저장소와 히스토리에 남아 있음. 삭제·히스토리 정리 여부 미정.
- 데모 GIF·스크린샷 3장, 실제 Claude 업로드 확인 1회는 보류 중.
