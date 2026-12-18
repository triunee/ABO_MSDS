# RunPod 실행 — r1_aug 사전 등록 판정용

판정에 쓰는 교차검증(r1 · r1_s43 · r1_aug · r1_aug_s43 + base_fs · base_zs)과 변형 시험을 RunPod GPU 한 종류에서 처음부터 다시 돌린다. 왜 다시 돌리는지와 무엇을 같게 두는지는 `cv/prereg_r1_aug.md` 1.1절에 있다. 결과는 `cv/runpod/`에 쌓이고, 노트북 결과 `cv/`와 섞지 않는다.

## 0. 시작 전

- 사전 등록(`cv/prereg_r1_aug.md`)과 이 스크립트가 커밋 · push돼 있어야 한다. 그 커밋 해시를 아래 `<PREREG>`에 쓴다.
- 스크립트는 HEAD가 그 커밋 뒤인지, 사전 등록 파일과 추적 파일이 바뀌지 않았는지 확인한 뒤에만 돈다.
- test 자료는 쓰지 않는다. pod에는 공개 저장소의 train · val 텍스트 · 라벨만 들어간다.

## 1. pod 만들기

| 항목 | 값 |
|---|---|
| GPU | **RTX 4090 24GB × 1** (사전 등록에 적은 종류. 바꾸려면 첫 학습 전에 사전 등록부터 고친다) |
| CUDA | 드라이버가 **CUDA 13.0 이상**을 지원하는 머신(생성 화면의 CUDA Version 필터). torch 2.14.0+cu130을 쓴다 |
| 이미지 | Ubuntu 24.04 계열 PyTorch 템플릿. Python 3.12가 없으면 setup.sh가 uv로 받는다 |
| 볼륨 | `/workspace` 50GB 이상(모델 약 8GB + venv 약 8GB + 어댑터 · 출력). pod를 멈춰도 남는다 |

## 2. 준비 (약 20~30분)

```bash
cd /workspace && git clone -b feat/group-kfold-cv https://github.com/triunee/ABO_MSDS.git && cd ABO_MSDS
bash scripts/runpod/setup.sh <PREREG>
```

setup.sh가 하는 일:
1. GPU를 다른 프로세스가 쓰고 있지 않은지 확인한다.
2. `/workspace/venv`를 만들고 버전을 고정해 설치한 뒤, 노트북 학습 환경과 버전이 같은지 확인한다.
3. 모델 스냅샷을 받는다(r1.yaml의 `model_revision`).
4. `cv/runpod/hardware.txt`를 남긴다.
5. 테스트를 돌리고, 저장소 밖 `/workspace/smoke`에서 동작 점검을 한다(학습 2 step · 추론 2건).

## 3. 실행

```bash
nohup bash scripts/runpod/run_all.sh <PREREG> > /workspace/run_all.out 2>&1 &
```

- 순서: fold 분할 확인(`cv/folds.csv`와 바이트 비교) → r1 · r1_aug · r1_s43 · r1_aug_s43 · base_fs · base_zs를 fold마다 학습 · 추론 → `cv.py report` → `cv_rules.py` → 변형 시험(layout · value · glyph) make · run · report
- **중간 멈춤 규칙(사전 등록 3절):** seed 43 조건에 들어가기 전에 `cv.py stopcheck --recipe r1_aug`로 seed 42 짝을 본다. r1_aug − r1이 0 이하이면 r1_s43 · r1_aug_s43을 건너뛰고(학습 약 40% 절약) 나머지만 돈다. 결과는 `cv/runpod/stop_rule.txt`에 남는다.
- 진행 상황:
  ```bash
  source /workspace/venv/bin/activate && python eval/cv.py --root cv/runpod status
  ```
  `tail -f /workspace/run_all.out`, `nvidia-smi`로도 볼 수 있다.
- 끊기면 같은 명령을 다시 돌린다. 끝난 단계는 건너뛰고, 중간에 끊긴 fold의 학습만 처음부터 다시 한다.
- 일부 조건만 돌리려면 커밋 해시 뒤에 조건 이름을 붙인다. 예: `run_all.sh <PREREG> r1 r1_aug`

**시간 (추정, 첫 fold에서 실측해 고칠 것):**
- 학습: 1,644 step(r1 · r1_s43 712 + r1_aug 두 seed 932)이다. 4090에서 step당 12~16초로 보면 약 5.5~7.5시간이다.
- 추론: CV 30회 + 변형 시험 75회(회당 9건)로 약 3~4시간이다.
- 합계 약 8~12시간이다. 노트북은 step당 56~61초였다.

## 4. 결과 받기

```bash
bash scripts/runpod/collect.sh
```

- `/workspace/results_*.tar.gz`: 커밋할 파일만 들어 있다. 보고서 · 점수 · 출력 · `config.json` · `loss.csv` · `hardware.txt` · `gpu_log.csv`이다.
- `/workspace/adapters_*.tar.gz`: 어댑터 20개(약 0.9GB)다. 커밋하지 않는다.
- 받는 방법은 `runpodctl send <파일>`(받는 쪽은 `runpodctl receive <코드>`) 또는 pod의 SSH를 이용한 scp다.
- 저장소 루트에서 `tar xzf results_*.tar.gz` 한 뒤 `git add cv/runpod`로 커밋한다.
- 받은 뒤에는 pod를 멈추거나 지운다. 볼륨은 멈춰 있어도 요금이 붙는다.

## 판정 보는 곳

- `cv/runpod/report.md`: "사전 등록 판정: r1_aug vs r1" 절
- `cv/runpod/perturb/report.md`: glyph · value 세트의 "r1_aug 하락 − r1 하락 (두 seed 평균)" 행

## 새 test 평가 (`cv/prereg_newtest.md`)

학습 없이 추론 600회(문서 50건 × 단위 12개) + 채점 + 판정만 한다. `run_all.sh` 대신 `newtest.sh`를 쓴다.

1. Mac: 어댑터 10개 묶음 `newtest_adapters.tar.gz`를 만들어 pod의 `/workspace/`로 보낸다(`runpodctl send` 또는 scp).
   ```bash
   COPYFILE_DISABLE=1 tar --no-mac-metadata -czf ~/newtest_adapters.tar.gz cv/runs/r1/fold{0,1,2,3,4}/adapter cv/runs/r1_aug/fold{0,1,2,3,4}/adapter
   ```
   macOS 메타데이터(`._*`)가 들어가면 어댑터 폴더 해시가 달라져 3단계에서 멈춘다.
2. pod: clone → `bash scripts/runpod/setup.sh bb81da1` → `tar xzf /workspace/newtest_adapters.tar.gz -C /workspace/ABO_MSDS`
3. pod: `nohup bash scripts/runpod/newtest.sh <고정 커밋> > /workspace/newtest.out 2>&1 &`
   - 고정 커밋 = `cv/newtest/test_manifest.csv`를 커밋한 해시
   - 순서: 저장소 확인 → GPU(4090만) → 어댑터 해시 → 봉인 대조 4종 → `cv/newtest/hardware.txt` → 추론 · 채점 → 판정 → `/workspace/newtest_results_*.tar.gz`
   - test 자료는 `/workspace/newtest/{text,labels,subset.csv,groups.csv}`(`NT_ROOT`로 바꿀 수 있음). 출력은 `/workspace/newtest/out/`
   - `newtest.out`에는 단계 · 건수 · 판정만 나온다. 문서 이름이 있는 추론 로그는 `/workspace/newtest/out/_run.log`에만 있다. 개발 세션에 붙여 넣지 않는다.
   - 끊기면 같은 명령으로 다시 돌린다. 끝난 단위 · 문서는 건너뛴다.
4. 결과 묶음(`report.md` · `scores.csv` · `paired.csv` · `hardware.txt`)을 받아 저장소 루트에서 풀고 `git add cv/newtest`로 커밋한다.
- 시간: 4090에서 추론 약 1시간 50분~2시간 30분 + 준비 약 30분(추정). 비용은 약 $1~2다(Community Cloud $0.34/시간 기준).

## 추출 서버 측정 (개인 확장)

추출 요청을 큐와 워커로 나누기 전과 후를 같은 pod에서 이어서 잰다. 학습과 채점은 하지 않는다. 문서는 val 10건만 쓴다.

1. Mac: val PDF 10건만 담은 폴더와 어댑터를 묶어 pod의 `/workspace/`로 보낸다(`runpodctl send` 또는 scp). **test 문서가 있는 `data/raw/`를 통째로 보내지 않는다.**
   ```bash
   mkdir -p /tmp/bench/val_pdfs && awk -F, '$2=="val"{print $1}' data/splits.csv | while read -r d; do cp "data/raw/$d.pdf" /tmp/bench/val_pdfs/; done
   ```
   ```bash
   COPYFILE_DISABLE=1 tar --no-mac-metadata -czf ~/bench_input.tar.gz -C /tmp/bench val_pdfs -C "$PWD" runs/0928_r1/adapter
   ```
2. pod(위 1절과 같은 GPU · 이미지 · 볼륨):
   ```bash
   cd /workspace && git clone https://github.com/triunee/ABO_MSDS.git && tar xzf bench_input.tar.gz && mkdir -p ABO_MSDS/runs/0928_r1 && mv runs/0928_r1/adapter ABO_MSDS/runs/0928_r1/
   ```
   ```bash
   cd /workspace/ABO_MSDS && nohup bash scripts/runpod/bench.sh > /workspace/bench.out 2>&1 &
   ```
3. `/workspace/bench_*.tar.gz`를 받고 pod를 삭제한다. 안에 `summary.md`(비교표), `summary.csv`, 요청별 기록 `requests.csv`, 조건 `run.json`, 모델 출력 `raw/`가 있다.

- 시간(추정): 한쪽에 추론 약 50회다. 4090에서 문서당 11~15초로 보면 양쪽 합쳐 20~25분이고, 설치와 모델 받기가 20~30분 더 든다.
- 비교 대상은 기본으로 `f363dbb`(큐를 넣기 직전)와 지금 커밋이다. 두 커밋의 추론 코드는 같다.
- pod에 올리기 전에 Mac에서 가짜 모델로 흐름을 먼저 확인할 수 있다(`scripts/bench_extract.py` 설명 참고). 이때 나온 시간은 성능 수치가 아니다.
