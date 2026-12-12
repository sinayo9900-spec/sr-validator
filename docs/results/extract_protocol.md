# 추출 백엔드 비교 규약 (Claude / BERT / LoRA)

설계문서 5.6의 추출 3종을 같은 조건에서 비교하기 위한 공통 규약이다. 백엔드마다 결과는 `docs/results/extract_<백엔드>.md`와 `data/eval/extract_<백엔드>_<세트>.json`에 따로 쓰고, README의 최종 비교표는 셋이 모인 뒤 한 번에 합친다.

## 데이터
`uv run python scripts/make_extract_sets.py`로 만든다(고정 시드, 약 2초, `data/extract/`는 저장소에 올리지 않음).

| 세트 | 건수 | 시드 | 양식 | 용도 |
|---|---|---|---|---|
| `train` | 2000 | 101 | PDF 표, 엑셀, 메일 | 학습. 검증용은 여기서 떼어 쓴다 |
| `test_seen` | 200 | 202 | PDF 표, 엑셀, 메일 | 같은 양식 성능 |
| `test_unseen` | 100 | 303 | PDF 편지 | 처음 보는 양식 성능. 항목 이름이 다르다(Exporter, Receiver, Loading Port, Tariff Code…) |

- `test_unseen`은 학습, 하이퍼파라미터 조정, 체크포인트·모델 선택 어디에도 쓰지 않는다. 최종 보고에만 쓴다.
- 예외(지식 증류, 설계 5.12): 다른 시드로 따로 만든 PDF 편지 세트(`data/extract/distill`, 시드 404)는 **Claude 라벨**로 학습·선택에 쓸 수 있다(비교 실험으로 같은 세트를 정답 라벨로 학습한 상한도 따로 보고한다). `test_unseen` 서류 자체는 여전히 금지이고, 증류 결과는 "처음 보는 양식"이 아니라 "이 양식의 학습 때 보지 않은 서류" 성능으로 읽는다([extract_bert_distill.md](extract_bert_distill.md)).
- **검증 세트는 `train`의 마지막 200건(id 1801~2000)**으로 고정한다. 학습은 앞 1800건(또는 그 일부)으로 하고, 조정·선택은 검증 세트로만 한다.
- `data/demo/`(앱 데모 12건, PDF 편지 양식 3건 포함)는 학습·검증·선택 어디에도 쓰지 않는다.
- 서류의 약 3분의 2에는 일부러 넣은 오류(부킹 불일치, 중량 합계 불일치 등)가 있다. 추출은 서류에 적힌 값을 그대로 옮겨야 하고, 정답도 서류에 적힌 값이다.

### 한계
- **값 목록이 작다.** 세 세트는 같은 값 목록에서 뽑는다: 화주 6종, 수하인 6종, 통지처 5종, 품명·HS 코드 13종, 항구 25~27종. `test_unseen`의 이 항목 값은 100% train에 나온 값이고, 선명·항차도 99%가 겹친다. 모델이 값을 외워서 맞힐 수 있으므로, 이 항목들의 정확도는 실제 메일보다 높게 나오는 상한값으로 읽는다.
- **처음 보는 양식이 1종뿐이다.** 설계(5.7)는 "최소 2종을 학습에서 빼고, 학습용 템플릿 코드와 별도로 작성"이었지만, 지금은 기존 생성기(`render.py`)의 PDF 편지 양식 1종을 뺐을 뿐이다. 다른 점은 레이아웃, 항목 이름(Exporter, Receiver…), 무게 단위(MT)다.

## 채점
`src/sr_validator/extract/scoring.py`

- 추출 함수 모양: `(text: str) -> ExtractionResult`. `extract_with_claude`와 같다. 입력은 `file_to_text`로 얻은 텍스트다.
- 양쪽을 `normalize.to_shipping_request`로 정규화한 뒤 말단 값끼리 비교한다(데모 비교와 같음). 그래서 `34,642 KGS`와 `34642`는 같은 값이다.
- 보고 지표
  - 항목 정확도(`field_accuracy`): 맞은 정답 항목 수 / 정답 항목 수.
  - **채운 항목 정확도**(`filled_accuracy`): 빈 값(null, false, 빈 문자열)이 아닌 정답 항목만 본 정확도. 정답이 null인 UN 번호나 위험물=아니오는 아무것도 안 뽑아도 맞으므로(빈 추출만으로 `test_seen` 항목 정확도 약 6%), 비교의 주 지표는 이것으로 한다.
  - 서류 일치율(`doc_exact`): 틀린 항목과 남는 항목이 모두 없는 서류의 비율.
  - 실패 수: 추출기가 예외를 낸 서류. 정답 항목 전부 틀림으로 센다.
  - 남는 항목 수: 정답에 없는 컨테이너 등.
  - 건당 시간, 비용. 양식별 집계와 항목별 정확도.
- 실수 값은 소수 셋째 자리로 반올림해 비교한다. 그래서 "16.246 MT"를 kg로 바꿀 때 생기는 부동소수점 오차가 오답이 되지 않는다.
- 설계 5.8의 "필드별 F1"은 쓰지 않는다. 항목마다 정답이 하나뿐이라 항목별 정확도와 채운 항목 정확도로 충분하다고 보았다.

## 실행 조건
- **장치**: 맥북 MPS. 서류 한 건씩 추출한다(배치 없음). 로컬 모델은 `--warmup 1`로 모델 로딩 시간을 건당 시간에서 뺀다. 추출기 안에서 텍스트별 결과를 캐시하지 않는다(워밍업 호출이 첫 서류를 쓰기 때문). 학습 시간은 별도로 보고한다.
- **비용**: 로컬 모델은 `ExtractionResult.cost_usd = 0.0`으로 돌려준다. Claude는 CLI가 알려 주는 API 환산 비용이다.
- **비교 기준 건수**: 전체(`test_seen` 200, `test_unseen` 100)와 함께, Claude와 같은 조건인 **각 세트 앞 30건**(`--limit 30`) 수치를 반드시 낸다.
- **결과 파일 이름**: `data/eval/extract_<백엔드>_<세트>.json`. 앞 30건은 `data/eval/extract_<백엔드>_<세트>_30.json`. 예: `extract_bert_test_unseen.json`, `extract_claude_test_seen_30.json`.
- 명령: `uv run python -m sr_validator.extract.scoring --set data/extract/test_unseen --extractor 패키지.모듈:함수 --warmup 1 --out data/eval/extract_<백엔드>_test_unseen.json [--limit 30]`

## Claude 기준선
구독 사용량이 들어서 `test_seen`과 `test_unseen`의 앞 30건씩(총 60건)만 잰다. 건수와 비용을 먼저 알리고 승인을 받은 뒤 실행한다.
