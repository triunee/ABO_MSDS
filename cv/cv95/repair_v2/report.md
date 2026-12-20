# Case A 95건 5-fold CV 결과 (출력 보정 v2)

- 문서 95건 · 제조사 그룹 52개 · 서식별 구서식 12 · 수입품 국문판 18 · 현행 65
- 주지표 `doc_exact_ext`, 제조사 그룹 부트스트랩 10000회(seed 42) 95% 구간
- 생성 시각: 2026-12-19T20:47:34+00:00 (문서 ID · 제조사명 없는 집계)

## 주 판정 (doc_exact_ext)

- **r4_bf16 vs base_fs**: +0.053 `[-0.049, +0.159]` (승 13 · 패 8 · 무 74) → **개선을 확인하지 못했다** (사유: 구간 하한이 0 이하)
- **r4_bf16_guided vs base_fs**: +0.053 `[-0.049, +0.159]` (승 13 · 패 8 · 무 74) → **개선을 확인하지 못했다** (사유: 구간 하한이 0 이하)
- **r4_bf16_guided vs r4_bf16**: +0.000 `[+0.000, +0.000]` (승 0 · 패 0 · 무 95) → **개선을 확인하지 못했다** (사유: 구간 하한이 0 이하)

## 지표 — all (95건)

| 지표 | base_fs | r4_bf16 | r4_bf16_guided |
|---|---|---|---|
| n_docs | 95 | 95 | 95 |
| parse_rate | 0.979 | 0.989 | 1.000 |
| schema_rate | 0.811 | 0.926 | 0.926 |
| product_name_acc | 0.958 | 0.958 | 0.958 |
| signal_word_acc | 0.916 | 0.916 | 0.926 |
| ghs_f1 | 0.928 | 0.926 | 0.929 |
| hcode_f1 | 0.994 | 0.989 | 0.992 |
| cas_f1 | 0.987 | 0.992 | 0.994 |
| pair_f1 | 0.979 | 0.985 | 0.987 |
| nocas_f1 | 0.613 | 0.818 | 0.818 |
| doc_exact_rate | 0.579 | 0.632 | 0.632 |
| doc_exact_ext_rate | 0.558 | 0.611 | 0.611 |
| fab_any_docs | 3 | 2 | 2 |
| misplace_ke_n | 8 | 4 | 4 |
| input_tokens_mean | 4098.726 | 1750.326 | 1750.326 |
| gen_time_mean_s | 6.025 | 5.633 | 5.555 |

## 지표 — form:구서식 (12건)

| 지표 | base_fs | r4_bf16 | r4_bf16_guided |
|---|---|---|---|
| n_docs | 12 | 12 | 12 |
| parse_rate | 1.000 | 1.000 | 1.000 |
| schema_rate | 0.833 | 1.000 | 1.000 |
| product_name_acc | 1.000 | 0.917 | 0.917 |
| signal_word_acc | 1.000 | 0.917 | 0.917 |
| ghs_f1 | 0.966 | 0.940 | 0.940 |
| hcode_f1 | 0.989 | 0.989 | 0.989 |
| cas_f1 | 1.000 | 0.982 | 0.982 |
| pair_f1 | 1.000 | 0.982 | 0.982 |
| nocas_f1 | 0.545 | 0.824 | 0.824 |
| doc_exact_rate | 0.500 | 0.167 | 0.167 |
| doc_exact_ext_rate | 0.417 | 0.167 | 0.167 |
| fab_any_docs | 0 | 0 | 0 |
| misplace_ke_n | 0 | 0 | 0 |
| input_tokens_mean | 4005.333 | 1691.750 | 1691.750 |
| gen_time_mean_s | 6.783 | 6.221 | 6.070 |

## 지표 — form:수입품 국문판 (18건)

| 지표 | base_fs | r4_bf16 | r4_bf16_guided |
|---|---|---|---|
| n_docs | 18 | 18 | 18 |
| parse_rate | 0.889 | 0.944 | 1.000 |
| schema_rate | 0.667 | 0.778 | 0.778 |
| product_name_acc | 0.889 | 0.944 | 1.000 |
| signal_word_acc | 0.833 | 0.833 | 0.889 |
| ghs_f1 | 0.909 | 0.919 | 0.938 |
| hcode_f1 | 0.981 | 0.962 | 0.981 |
| cas_f1 | 0.926 | 0.980 | 0.990 |
| pair_f1 | 0.905 | 0.960 | 0.970 |
| nocas_f1 | 0.000 | 0.000 | 0.000 |
| doc_exact_rate | 0.389 | 0.556 | 0.556 |
| doc_exact_ext_rate | 0.333 | 0.500 | 0.500 |
| fab_any_docs | 1 | 0 | 0 |
| misplace_ke_n | 4 | 2 | 2 |
| input_tokens_mean | 4203.944 | 1854.611 | 1854.611 |
| gen_time_mean_s | 6.042 | 5.602 | 5.579 |

## 지표 — form:현행 (65건)

| 지표 | base_fs | r4_bf16 | r4_bf16_guided |
|---|---|---|---|
| n_docs | 65 | 65 | 65 |
| parse_rate | 1.000 | 1.000 | 1.000 |
| schema_rate | 0.846 | 0.954 | 0.954 |
| product_name_acc | 0.969 | 0.969 | 0.954 |
| signal_word_acc | 0.923 | 0.938 | 0.938 |
| ghs_f1 | 0.923 | 0.923 | 0.923 |
| hcode_f1 | 0.998 | 0.995 | 0.995 |
| cas_f1 | 1.000 | 0.997 | 0.997 |
| pair_f1 | 0.995 | 0.992 | 0.992 |
| nocas_f1 | 0.929 | 0.846 | 0.846 |
| doc_exact_rate | 0.646 | 0.738 | 0.738 |
| doc_exact_ext_rate | 0.646 | 0.723 | 0.723 |
| fab_any_docs | 2 | 2 | 2 |
| misplace_ke_n | 4 | 2 | 2 |
| input_tokens_mean | 4086.831 | 1732.262 | 1732.262 |
| gen_time_mean_s | 5.881 | 5.533 | 5.454 |

## 지표 — source:public (45건)

| 지표 | base_fs | r4_bf16 | r4_bf16_guided |
|---|---|---|---|
| n_docs | 45 | 45 | 45 |
| parse_rate | 1.000 | 1.000 | 1.000 |
| schema_rate | 0.867 | 0.933 | 0.933 |
| product_name_acc | 0.978 | 0.978 | 0.956 |
| signal_word_acc | 0.889 | 0.889 | 0.889 |
| ghs_f1 | 0.924 | 0.942 | 0.942 |
| hcode_f1 | 0.992 | 0.992 | 0.992 |
| cas_f1 | 0.985 | 0.996 | 0.996 |
| pair_f1 | 0.985 | 0.996 | 0.996 |
| nocas_f1 | 0.604 | 0.895 | 0.895 |
| doc_exact_rate | 0.600 | 0.600 | 0.600 |
| doc_exact_ext_rate | 0.556 | 0.578 | 0.578 |
| fab_any_docs | 1 | 1 | 1 |
| misplace_ke_n | 4 | 2 | 2 |
| input_tokens_mean | 4114.911 | 1757.600 | 1757.600 |
| gen_time_mean_s | 6.086 | 5.670 | 5.577 |

## 지표 — source:extra (50건)

| 지표 | base_fs | r4_bf16 | r4_bf16_guided |
|---|---|---|---|
| n_docs | 50 | 50 | 50 |
| parse_rate | 0.960 | 0.980 | 1.000 |
| schema_rate | 0.760 | 0.920 | 0.920 |
| product_name_acc | 0.940 | 0.940 | 0.960 |
| signal_word_acc | 0.940 | 0.940 | 0.960 |
| ghs_f1 | 0.932 | 0.913 | 0.919 |
| hcode_f1 | 0.995 | 0.987 | 0.992 |
| cas_f1 | 0.988 | 0.988 | 0.992 |
| pair_f1 | 0.973 | 0.973 | 0.977 |
| nocas_f1 | 0.667 | 0.333 | 0.333 |
| doc_exact_rate | 0.560 | 0.660 | 0.660 |
| doc_exact_ext_rate | 0.560 | 0.640 | 0.640 |
| fab_any_docs | 2 | 1 | 1 |
| misplace_ke_n | 4 | 2 | 2 |
| input_tokens_mean | 4084.160 | 1743.780 | 1743.780 |
| gen_time_mean_s | 5.970 | 5.601 | 5.536 |
