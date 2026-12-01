# TWO/TWFA Fraud Detection

Hệ thống ML end-to-end phát hiện giao dịch bất thường/gian lận nhóm nghiệp vụ **TWO/TWFA**.
Giai đoạn MVP: dùng **mock data** mô phỏng sát giao dịch tài chính, xuất model chuẩn production
(`.onnx` + `.joblib`) kèm script suy luận real-time.

## Cấu trúc
```
src/config.py          # seed, đường dẫn, tham số
src/data_generator.py  # Phase 1 (V2) — sinh theo hành vi tài khoản + fraud campaign + hard negatives
src/features.py        # Phase 2 — feature engineering + ColumnTransformer
data/raw/accounts.csv  # hồ sơ tài khoản (profile) sinh kèm
src/train.py           # Phase 3 — train + tuning + đánh giá (chưa làm)
src/export_model.py    # Phase 4 — xuất .onnx + .joblib (chưa làm)
src/inference.py       # Phase 5 — FraudDetector chạy ONNX (chưa làm)
tests/test_inference.py# Phase 5 — so khớp model gốc vs ONNX (chưa làm)
data/raw/              # dữ liệu mock
models/                # model + metrics.json
```

## Tiến độ
- [x] **Phase 1 — Sinh dữ liệu** (`src/data_generator.py`)
- [x] **Phase 2 — Feature engineering** (`src/features.py`)
- [x] **Phase 3 — Train & đánh giá** (`src/train.py`) — rule-based + IsolationForest + LightGBM
- [ ] Phase 4 — Export ONNX + joblib
- [ ] Phase 5 — Inference + unit test

## Chạy
```bash
pip install -r requirements.txt
python -m fraud_model.data_generator      # Phase 1: sinh data/raw/transactions.csv
python -m fraud_model.features            # Phase 2: tạo data/processed/features.csv
python -m fraud_model.train               # Phase 3: train 3 model, lưu models/metrics.json + model.joblib
```

## Phase 1 (V2) — sinh theo hành vi, bám SynCCFD + Fraud Detection Simulator
**Đơn vị mô phỏng là TÀI KHOẢN** (profile: mức chi, tần suất, thiết bị, người nhận quen, static/traveler)
→ mỗi account tự sinh chuỗi giao dịch hợp lệ. Gian lận là **campaign CỘNG THÊM** (không sửa lịch sử hợp lệ,
như SynCCFD), mỗi vụ có `fraud_campaign_id`. Có **hard negatives** để model không học sai.

~56k giao dịch, **1.79% gian lận**, 169 campaign, seed 42.

| Kịch bản gian lận (chuyển khoản) | Mô tả |
|---|---|
| amount_outlier | gửi 5–20× mức quen tới người nhận lạ |
| account_takeover | chiếm quyền → burst nhiều lệnh, thiết bị/IP lạ, đêm |
| structuring | chia nhỏ sát dưới ngưỡng 20M |
| mule_fanin | **nhiều người gửi → 1 tài khoản nhận** (mule) |
| fanout | **1 người gửi → nhiều người nhận** nhanh (phát tán) |

**Hard negatives (hợp lệ nhưng trông lạ):** `hn_big_legit` (lệnh lớn tới người nhận quen),
`hn_travel` (IP nước ngoài), `hn_new_device` (đổi máy), `hn_small_burst` (nhiều lệnh nhỏ hợp lệ),
`hn_payroll_fanin` (**nhiều người gửi → 1 công ty, trả lương** — fan-in NHƯNG hợp lệ).

Nhãn (CHỈ để đánh giá): `is_fraud` · `fraud_scenario` · `fraud_campaign_id` — gộp 3 tầng kiểu SynCCFD.
Schema: `transaction_id, timestamp, tx_type, sender_id, receiver_id, amount, currency, channel,
device_id, ip_country, is_fraud, fraud_scenario, fraud_campaign_id`.

> Nhờ hard negatives, tín hiệu "máy lạ" giờ gần như nhau giữa hợp lệ/gian lận (0.056 vs 0.084) —
> model buộc phải học hành vi thật, không dựa luật rẻ tiền.

## Phase 2 — kết quả
**25 đặc trưng** (22 số + 3 hạng mục), **chống data leakage** (chỉ nhìn quá khứ).
- Time: `hour_sin/cos`, `dayofweek`, `is_night`, `is_weekend`
- Lịch sử sender (Fraud Alert Budget): `cnt/sum_{1h,24h,7d}`, `amount_vs_mean` (`shift(1)`), `time_since_last_min`
- Entity: `is_new_receiver`, `is_new_device`, `is_foreign`
- **Quan hệ gửi/nhận (Fraud Detection System):** `recv_n_senders_{1h,24h}` (bắt mule_fanin),
  `sender_n_receivers_1h` (bắt fanout), `recv_cnt_24h`, `recv_sum_24h_log` — tính **compute-then-commit**
- Hạng mục: `tx_type`, `channel`, `currency` → OneHot; số → RobustScaler (`build_preprocessor()`)

**Mỗi kịch bản bị bắt bởi một feature khác nhau** (trung bình theo kịch bản):

| Kịch bản | recv_n_senders_24h | sender_n_receivers_1h | amount_vs_mean |
|---|---|---|---|
| normal | 1.43 | 1.02 | 0.98 |
| mule_fanin (fraud) | **4.16** | 1.02 | 2.24 |
| hn_payroll_fanin (hợp lệ) | **4.85** | 1.02 | 3.55 |
| fanout (fraud) | 1.00 | **4.04** | 2.11 |
| account_takeover | 1.00 | **4.19** | 2.92 |
| structuring | 1.00 | 1.00 | **11.50** |
| amount_outlier | 1.00 | 1.00 | **8.89** |

> **Điểm quan trọng:** mule_fanin (4.16) và trả lương hợp lệ (4.85) **đều fan-in cao** → feature receiver
> một mình KHÔNG phân biệt được, model phải kết hợp `is_new_receiver` (mule→tài khoản lạ, lương→công ty quen).
> Đây chính là tác dụng của hard negative: không có luật rẻ tiền nào tách được, buộc model học hành vi.

## Phase 3 — train & đánh giá (split theo thời gian 60/20/20)
So 3 hướng; **LightGBM thắng xa** (chứng minh ML hơn luật truyền thống):

| Model | PR-AUC | ROC-AUC | Precision | Recall | F1 |
|---|---|---|---|---|---|
| rule_based | 0.575 | 0.849 | 0.63 | 0.70 | 0.66 |
| isolation_forest | 0.670 | 0.981 | 0.60 | 0.72 | 0.65 |
| **lightgbm** | **0.965** | **0.999** | **0.81** | **0.94** | **0.87** |

Đánh giá theo **ngân sách cảnh báo** (20 cảnh báo/ngày, như Fraud Alert Budget), và **recall từng kịch bản**
(LightGBM) — không chỉ 1 chỉ số tổng:

| Kịch bản | recall |
|---|---|
| account_takeover | 1.00 |
| structuring | 1.00 |
| fanout | 0.93 |
| amount_outlier | 0.90 |
| **mule_fanin** | **0.74** ← khó nhất, chồng lấn với trả lương hợp lệ |

LightGBM: `scale_pos_weight` xử lý mất cân bằng, early-stop trên PR-AUC (val). Lưu `models/metrics.json`
+ `models/model.joblib` (pipeline `preprocessor + LightGBM` — Phase 4 sẽ export sang ONNX).

> Quy tắc: làm **từng Phase một**, chạy thử sau mỗi Phase (seed 42 để tái lập).
