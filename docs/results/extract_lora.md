# 추출 백엔드 3: 소형 LLM + LoRA (Qwen2.5-1.5B-Instruct)

> **요약.** 학습 전(제로샷) 채운 항목 정확도는 같은 양식 51.6%, 처음 보는 양식 35.2%다. LoRA 학습(500건, 1 epoch, 약 47분) 뒤에는 두 세트 모두 전체 건수에서 100%(서류 일치율도 100%)다.
> 이 100%는 "이 합성 데이터에서는 더 가릴 게 없다"는 뜻이다. 실제 서류에서도 그렇다는 근거는 아니다(6절).

설계문서 5.6의 "추출 백엔드 3"이다. 같은 서류 텍스트를 받아 Claude 추출과 같은 JSON을 만드는 것을,
작은 오픈 모델(약 15억 파라미터)에 LoRA 어댑터만 학습시켜 해 본다. 비교 조건은 [extract_protocol.md](extract_protocol.md)를 그대로 따른다.

## 1. 구현

### 파일
| 파일 | 역할 |
|---|---|
| `src/sr_validator/extract/lora.py` | 프롬프트·학습 정답 만들기·파싱, 학습 데이터 꺼내기(누출 방지), LoRA 학습 함수, 추출기 |
| `scripts/train_lora_extract.py` | 제로샷 채점 → 학습 → 학습 후 채점을 순서대로 돌리고 보고 파일을 쓴다 |
| `tests/test_lora_extract.py` | 단위 테스트 19개(아래 3절) |
| `pyproject.toml` / `uv.lock` | `ml` extra에 `peft` 추가(같이 따라온 것: accelerate, psutil) |

### 추출기 모양
- `extract_with_lora(text) -> ExtractionResult`(어댑터 사용), `extract_zero_shot(text)`(학습 전 기본 모델).
  `extract_with_claude`와 시그니처가 같아서 채점 CLI에 그대로 넣을 수 있다.
  ```
  uv run python -m sr_validator.extract.scoring --set data/extract/test_seen \
      --extractor sr_validator.extract.lora:extract_with_lora --warmup 1 --out data/eval/extract_lora_test_seen.json
  ```
- `cost_usd`는 항상 `0.0`(로컬 모델). 텍스트별 결과 캐시는 없다(규약).
- 어댑터 경로는 기본 `models/lora_extract/`, 환경 변수 `SR_LORA_ADAPTER`로 바꾼다. 불러올 때 기본 모델에 합쳐서(merge) 추론 속도를 아낀다.

### 입력과 출력
- **프롬프트**: `claude_cli._prompt`를 그대로 쓴다. 같은 키 목록, "JSON 객체만, 모르는 값은 null, 단위·표기를 바꾸지 말 것" 지시도 같다. 이것을 모델의 채팅 형식(chat template)에 사용자 메시지로 넣는다.
- **생성**: 탐욕적 디코딩(항상 가장 확률 높은 다음 토큰, 무작위성 없음), 최대 768토큰. 첫 JSON 객체가 닫히면 바로 멈춘다(제로샷 모델이 뒤에 설명을 붙이는 시간을 아낌).
- **파싱**: `claude_cli._first_json_object`를 재사용한다. ShippingRequest 키를 하나라도 가진 첫 JSON 객체를 꺼낸다. 못 찾으면 `ExtractionError`를 던지고, 채점기는 이를 "실패"(정답 항목 전부 틀림)로 센다. 보고서의 **JSON 파싱 실패율**은 이 `ExtractionError` 건수 / 서류 수다.

### 학습 정답(정답 JSON 문자열)
- 정답 SR(`truth.jsonl`)을 키 순서 그대로, 공백 없는 JSON으로 만든다.
- **무게만 서류 표기 그대로** 쓴다(`6589.0` → `"6,589 KGS"`). 프롬프트가 "단위·표기를 바꾸지 말 것"이라서, 모델이 숫자를 계산하지 않고 적힌 대로 옮기는 행동을 배우게 하려는 것이다.
  이렇게 해야 처음 보는 양식의 `"11.386 MT"` 같은 표기도 그대로 옮기고, 채점기의 정규화가 kg로 바꿔 준다. 서류에서 표기를 못 찾으면 숫자 그대로 둔다.
- 손실(loss)은 정답 JSON 부분에서만 계산하고, 프롬프트 부분은 빼 둔다(label = -100).

### 누출 방지(규약)
- `training_records(set_dir, n)`: 폴더 이름이 `train`이 아니면 `ValueError`. id 1~1800 안에서 앞 n건만 준다.
- `validation_records(set_dir)`: train의 id 1801~2000(검증 세트). 이것도 `train` 폴더만 받는다.
- 처음 보는 양식(`pdf-letter`)이 하나라도 섞이면 `ValueError`(폴더 이름이 train이어도). `train()` 함수도 받은 예시를 다시 검사한다.
- `test_unseen`은 스크립트에서 채점에만 쓴다. 하이퍼파라미터는 미리 정한 값을 바꾸지 않았고, 체크포인트를 고르지 않는다(1 epoch 끝난 것 하나만 저장).
- `data/demo/`는 어디에서도 읽지 않는다.

### 학습 설정(미리 정한 값, 조정 안 함)
| 항목 | 값 |
|---|---|
| 기본 모델 | `Qwen/Qwen2.5-1.5B-Instruct` (bf16, 약 3GB) |
| 학습 데이터 | train id 0001~0500 (500건, PDF 표·엑셀·메일), 1 epoch, 시드 0으로 섞음 |
| LoRA | r=16, alpha=32, dropout 0.05, 대상: 어텐션 q/k/v/o + MLP gate/up/down |
| 최적화 | AdamW, 학습률 2e-4, 앞 10% 워밍업 후 선형 감소, 기울기 자르기 1.0 |
| 배치 | 1건 × 기울기 누적 8 = 스텝당 8건 → 63스텝 |
| 메모리 절약 | bf16, 배치 1, gradient checkpointing |
| 장치 | 맥북 MPS(Apple GPU) |
| 저장 | 어댑터만 `models/lora_extract/` (gitignore) |

MLX로 바꾸지 않았다. fp16과 bf16의 생성 속도가 같았고(초당 약 14~15토큰), 전체 채점이 4시간 안쪽으로 끝날 것으로 보여 PyTorch(MPS)로 유지했다.

## 2. 실험 순서(`scripts/train_lora_extract.py`)
앞 30건(Claude와 같은 조건)이 먼저 나오도록 순서를 정했다.

1. `zs30` 제로샷, 각 세트 앞 30건 → `extract_lora_zeroshot_<세트>_30.json`
2. `train` LoRA 학습 → `models/lora_extract/`
3. `lora30` 학습 후, 각 세트 앞 30건 → `extract_lora_<세트>_30.json`
4. `val` 검증 세트 앞 30건으로 건전성 확인만(선택에 쓰지 않음)
5. `zs` 제로샷 전체(200 + 100건) → `extract_lora_zeroshot_<세트>.json`
6. `lora` 학습 후 전체 → `extract_lora_<세트>.json`

채점은 모두 `scoring.score(..., warmup=1)`이다. 실행별 파싱 실패율, 건당 시간, MPS 최대 메모리, 학습 시간과 손실은 `data/eval/lora_extract_report.json`에 쌓인다.

```
uv run python scripts/make_extract_sets.py          # 세트가 없으면
uv run python scripts/train_lora_extract.py --n-train 500
```

## 3. 테스트(`tests/test_lora_extract.py`, 19개)
모델 다운로드 없이 돈다. torch·transformers·peft가 없으면 모델이 필요한 테스트만 건너뛴다(importorskip, CI는 ml extra를 설치하지 않음).

| 묶음 | 확인하는 것 |
|---|---|
| 프롬프트 | Claude 추출 프롬프트와 글자 하나까지 같다 |
| 학습 정답 | 무게를 서류 표기로 옮긴다, 키 순서 유지, 표기가 없으면 숫자 유지, 정답 JSON을 채점하면 틀린 항목 0 |
| 파싱 | 앞에 잡담과 무관한 JSON이 있어도 SR 키를 가진 객체를 꺼낸다. 빈 문자열, JSON 없음, 덜 끝난 JSON, SR 키 없는 JSON은 `ExtractionError` |
| 누출 방지 | train 앞 1800건만, 검증은 1801~2000, `test_unseen`/`test_seen`/`demo` 폴더 거부, train 폴더 안의 `pdf-letter` 거부, `train()`에 `pdf-letter` 예시 거부 |
| 추출기 | `cost_usd == 0.0`, raw는 dict |
| 아주 작은 모델 | 글자 단위 토크나이저와 2층짜리 Qwen2 모델을 테스트 안에서 만들어 LoRA 학습 1스텝 → 어댑터만 저장(전체 모델 파일 없음) → 생성 → 무작위 모델 출력의 파싱 실패가 `ExtractionError`로 올라옴. 저장한 어댑터를 새 기본 모델에 다시 붙일 수 있음 |

전체 테스트: `uv run python -m pytest -q` → 825 passed(코드 커밋 c6e2880 시점).

실제 모델 스모크: 16건으로 4스텝 학습(74초, MPS 최대 10.1GB) 뒤 채점 CLI 경로로 `test_unseen` 2건이 실패 없이 돌았다(어댑터·CLI 연결 확인용, 수치는 결과로 쓰지 않음).

## 4. 지금까지 나온 수치

### 제로샷(학습 전), 각 세트 앞 30건
| 세트 | 채운 항목 정확도 | 항목 정확도 | 서류 일치율 | 파싱 실패율 | 건당 시간 | MPS 최대 메모리 |
|---|---|---|---|---|---|---|
| test_seen (같은 양식) | **50.8%** | 53.4% | 0% | 0% | 12.8초 | 3.15GB |
| test_unseen (처음 보는 양식) | **37.3%** | 40.8% | 0% | 0% | 15.1초 | 3.15GB |

**왜 낮은가(관찰).** 제로샷 모델은 JSON을 잘 만들지만(파싱 실패 0) 키 목록의 앞쪽 항목을 통째로 빼먹는다. 출력 한 건을 직접 보니
`containers`부터 시작해서 `booking_no`, `vessel_voyage`, `shipper`, `consignee`, `notify`, `pol`, `pod`, `place_of_delivery`, `description`, `hs_code`, `package_unit`이 아예 없었다.
그래서 test_seen에서 이 항목들의 정확도가 0%이고, 컨테이너 항목(번호·봉인·포장수·무게)은 거의 맞는다.

| 항목(test_seen 30건, 제로샷) | 정확도 |
|---|---|
| booking_no, vessel_voyage, shipper, notify, pol, pod, place_of_delivery, description, hs_code, package_unit | 0% |
| consignee | 3% |
| freight_term | 20% |
| measurement_cbm / total_gross_weight_kg / total_packages | 47% / 50% / 50% |
| containers[].no | 69% (`"CNTR QXAU..."`처럼 라벨까지 붙여 옮긴 경우) |
| containers[].packages / gross_weight_kg / vgm_kg | 100% |

test_unseen에서는 컨테이너 무게도 17%로 떨어진다. 서류의 무게가 `11.386 MT` 표기라서 단위 처리에서 틀린 것으로 추정하지만, 출력을 직접 확인하지는 않았다.

### 학습
| 항목 | 값 |
|---|---|
| 학습 건수·스텝 | 500건(train id 0001~0500), 63스텝, 1 epoch |
| 학습 시간 | 2817.5초(약 47분). 다른 작업과 GPU를 나눠 쓴 구간 포함(아래) |
| MPS 최대 메모리(학습) | 15.46GB(`torch.mps.driver_allocated_memory`, 캐시 포함이라 실제 사용량보다 크게 잡힐 수 있음) |
| 프로세스 최대 RSS | 5.66GB |
| 마지막 스텝 손실 | 0.00006 |

스텝별 평균 손실: 1스텝 0.117 → 5스텝 0.017 → 10스텝 0.0025 → 20스텝 이후 0.0001~0.001.

- 손실이 5스텝(40건) 만에 0.02 아래로 떨어졌다. 출력 형식이 고정돼 있고 값은 서류에서 그대로 베끼면 되는 작업이라 빨리 배운다.
- 스텝 5~15는 스텝당 약 180초로 느렸고, 이후는 약 17초다. 같은 맥에서 다른 작업(제로샷 출력 확인, BERT 세션 가능성)과 GPU를 나눠 쓴 구간으로 보인다. 방해가 없었다면 학습은 약 18분(63스텝 × 17초)으로 추정한다.

### 학습 후(LoRA), 각 세트 앞 30건
| 세트 | 채운 항목 정확도 | 항목 정확도 | 서류 일치율 | 파싱 실패율 | 건당 시간 | MPS 최대 메모리 |
|---|---|---|---|---|---|---|
| test_seen (같은 양식) | **100%** | 100% | 100% | 0% | 10.2초 | 6.26GB |
| test_unseen (처음 보는 양식) | **100%** | 100% | 100% | 0% | 10.2초 | 6.26GB |

- 검증 세트(train id 1801~) 앞 30건 건전성 확인: 채운 항목 정확도 100%, 실패 0건.
- 학습 후에는 키를 빠뜨리지 않고 모든 항목을 키 순서대로 출력한다. 출력이 짧아져(공백 없는 JSON) 건당 시간도 줄었다.
- **처음 보는 양식이 100%인 것을 누출로 의심해 확인했다.**
  - 학습 500건의 양식은 PDF 표·엑셀·메일뿐이다(편지 양식 0건).
  - `test_unseen` 100건 중 학습 서류와 텍스트가 같은 것, 부킹 번호나 컨테이너 번호가 겹치는 것이 모두 0건이다.
  - 출력 한 건(`test_unseen` 0005)을 원문과 대조했다. `Exporter`→shipper, `Receiver`→consignee, `Tariff Code`→hs_code로 옮기고, 무게는 `"10.225 MT"`처럼 적힌 대로 옮겼다. 오류가 심어진 값(`hs_code: "12AB"`)도 고치지 않고 그대로 옮겼다.
  - 그래서 누출보다는 "항목 이름의 뜻은 기본 모델이 원래 알고, LoRA는 빠짐없이·적힌 대로·정해진 형식으로 출력하는 법을 배웠다"로 해석한다. 다만 30건이고, 값 목록이 작아 외워서 맞힐 여지도 있다(6절).

## 5. 결과 비교(전체: test_seen 200건, test_unseen 100건)

| 지표 | 제로샷 seen | LoRA seen | 제로샷 unseen | LoRA unseen |
|---|---|---|---|---|
| **채운 항목 정확도** | 51.6% | **100%** | 35.2% | **100%** |
| 항목 정확도 | 54.5% | 100% | 39.1% | 100% |
| 서류 일치율 | 0% | 100% | 0% | 100% |
| JSON 파싱 실패율 | 0% | 0% | 0% | 0% |
| 남는 항목 수 | 0 | 0 | 0 | 0 |
| 건당 시간(워밍업 1회 뺌) | 9.1초 | 10.8초 | 14.7초 | 10.2초 |
| 채운 항목 정확도(앞 30건) | 50.8% | 100% | 37.3% | 100% |
| 건당 시간(앞 30건) | 12.8초 | 10.2초 | 15.1초 | 10.2초 |
| 비용 | 0 | 0 | 0 | 0 |

- 학습: 500건, 63스텝, 2817.5초(방해 포함, 방해 없으면 약 18분 추정). 학습 중 MPS 최대 15.46GB, 프로세스 최대 RSS 5.66GB.
- 추론 중 MPS 최대: 앞 30건 실행 3.15GB(제로샷)·6.26GB(LoRA). 전체 실행에서는 9.31GB로 찍혔다. 이 값은 한 프로세스가 모델을 여러 번 올렸다 내린 뒤의 누적 할당(캐시 포함)이라, 모델 하나의 추론 메모리는 30건 실행 값(3~6GB)이 더 가깝다.
- 검증 세트 앞 30건(건전성 확인): 100%, 실패 0.
- 양식별(제로샷, test_seen): 메일 40.3%, PDF 표 57.5%, 엑셀 57.2%. LoRA는 세 양식 모두 100%.
- 건당 시간은 같은 맥의 다른 작업 영향을 받는다. 제로샷 seen이 30건(12.8초)보다 전체(9.1초)에서 빠른 것도 그 차이로 보인다.

### 많이 틀린 항목
**LoRA: 없음.** 두 세트 300건에서 틀린 항목이 하나도 없다.

**제로샷(전체)**
| 항목 | test_seen | test_unseen |
|---|---|---|
| booking_no | 0.0% | 0.0% |
| package_unit | 0.0% | 0.0% |
| notify | 1.0% | 0.0% |
| pol / pod / place_of_delivery | 1.5% | 0.0% |
| vessel_voyage | 1.5% | 0.0% |
| hs_code | 2.0% | 8.0% |
| description | 4.0% | 12.0% |
| shipper / consignee | 4.5% | 2.0% / 1.0% |
| freight_term | 23.5% | 13.0% |
| measurement_cbm | 49.0% | 0.0% |
| total_packages | 49.5% | 12.0% |
| total_gross_weight_kg | 52.5% | 11.0% |
| containers[].no | 72.9% | 91.1% |
| containers[].type | 82.9% | 92.4% |
| containers[].gross_weight_kg / vgm_kg | 100.0% | 17.4% |
| containers[].packages / seal_no | 100.0% / 98.8% | 97.5% / 97.5% |

- 제로샷 오답의 대부분은 **키를 빼먹은 것**이다. 키 목록 앞쪽 항목(부킹 번호부터 포장 단위까지)을 출력하지 않는다(4절의 출력 예).
- `containers[].no`의 오답 일부는 메일의 `CNTR QXAU…`처럼 라벨까지 붙여 옮긴 것이다.
- 처음 보는 양식에서 무게(17%)와 부피(0%)가 특히 낮다. 편지 양식은 무게가 `MT` 단위라서 생기는 문제로 보이지만, 원인을 건별로 확인하지는 않았다.

## 6. 한계
- **값 목록이 작다(규약의 한계).** 세 세트가 같은 값 목록에서 뽑혀서(화주 6종, 품명 13종, 항구 25~27종 등) `test_unseen`의 이 값들도 100% train에 나온다. 모델이 값을 외워 맞힐 수 있으므로 이 항목 정확도는 실제보다 높게 나오는 상한값이다.
- **처음 보는 양식이 1종뿐이다(규약의 한계).** PDF 편지 양식 하나로 일반화를 본다. 항목 이름·레이아웃·무게 단위(MT)만 다르다.
- **이 비교로는 LoRA의 한계가 보이지 않는다.** 두 세트 모두 100%라 더 어려운 경우(값이 처음 보는 것, 레이아웃이 크게 다른 것, 스캔·OCR 잡음, 표가 여러 쪽에 걸친 것)에서 어디부터 틀리는지는 이 실험으로 알 수 없다. 처음 보는 양식이 사실상 "항목 이름과 무게 단위만 바뀐 같은 생성기 출력"이라 쉬운 편이다.
- **학습 건수를 줄여 보지 않았다.** 손실이 40건 만에 거의 0이 된 것으로 보아 500건보다 훨씬 적어도 될 가능성이 높지만, 재지 않았다.
- **하이퍼파라미터를 조정하지 않았다.** 학습 건수(500), r, 학습률은 처음 정한 값 하나로만 돌렸다. 시드도 하나라 결과의 흔들림 폭은 모른다.
- **학습 정답의 무게 표기는 이 생성기의 표기 규칙(`6,589 KGS`)에 맞춘 것이다.** 다른 표기를 쓰는 실제 서류에는 그대로 맞지 않을 수 있다.
- **시간 수치는 같은 맥의 다른 작업 영향을 받았다.** 특히 학습 시간.
