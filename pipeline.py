"""MỘT LỆNH: model phát hiện gian lận -> tự trigger gọi voicebot.

Luồng khép kín trong 1 lệnh:
  đọc lô giao dịch (field cho model + field cho /calls)
   -> fraud_model: feature engineering -> model.joblib chấm fraud_score
   -> quyết định 3 mức (ngưỡng ĐỌC TỪ metrics.json): ALERT (gọi) / REVIEW (chuyển người) / SKIP
   -> ALERT thì POST /calls (gọi KH).

AN TOÀN: mặc định DRY-RUN. Thêm --send mới gọi thật. Key qua env VOICEBOT_API_KEY.

Chạy (ở gốc voicebot_callback):
  python pipeline.py --input demo_transactions.csv
  $env:VOICEBOT_API_KEY="<key>"; python pipeline.py --input demo_transactions.csv --send
"""
from __future__ import annotations

import argparse
import os
import sys

import joblib
import pandas as pd

from fraud_model import config as C
from fraud_model.features import CATEGORICAL_FEATURES, NUMERIC_FEATURES, build_features
from trigger_voicebot import DEFAULT_URL, build_payload, send
from auto_trigger import decide, load_thresholds

MODEL = C.MODELS / "model.joblib"

# Field lấy từ mỗi dòng để dựng body /calls (phần còn lại dùng cho model)
CALL_FIELDS = ["case_id", "name", "cccd", "gender", "phone_number", "phone_sms",
               "card_id", "card_masked_number", "tx_type", "amount", "currency",
               "merchant_id", "merchant_name", "merchant_nation"]


def score_all(df: pd.DataFrame) -> dict:
    """fraud_model chấm điểm cho cả lô, trả {case_id: fraud_score}."""
    d = df.copy()
    d["amount"] = pd.to_numeric(d["amount"])       # model cần số; các cột khác giữ chuỗi (phone/cccd còn số 0 đầu)
    d["transaction_id"] = d["case_id"]
    for c, default in (("is_fraud", 0), ("fraud_scenario", ""), ("fraud_campaign_id", "")):
        if c not in d.columns:
            d[c] = default
    feats = build_features(d)
    model = joblib.load(MODEL)
    scores = model.predict_proba(feats[NUMERIC_FEATURES + CATEGORICAL_FEATURES])[:, 1]
    return dict(zip(feats["transaction_id"], scores))


def call_record(row: pd.Series) -> dict:
    r = {k: row[k] for k in CALL_FIELDS if k in row}
    r["tx_time"] = pd.to_datetime(row["timestamp"]).strftime("%Y-%m-%dT%H:%M:%S+07:00")  # ISO + múi giờ
    return r


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="CSV giao dịch (field model + field /calls)")
    ap.add_argument("--url", default=os.environ.get("VOICEBOT_URL", DEFAULT_URL))
    ap.add_argument("--send", action="store_true", help="GỌI THẬT (mặc định dry-run)")
    args = ap.parse_args()

    alert_thr, review_thr = load_thresholds()
    df = pd.read_csv(args.input, dtype=str)         # giữ nguyên phone/cccd/card (không mất số 0 đầu)
    score_by_id = score_all(df)
    print(f"Model chấm {len(df)} giao dịch | ngưỡng gọi {alert_thr}, xem {review_thr}")
    if not args.send:
        print("# DRY-RUN — thêm --send để gọi thật\n")

    n_alert = n_review = 0
    for _, row in df.iterrows():
        score = float(score_by_id[row["case_id"]])
        action, _ = decide({"fraud_score": score}, alert_thr, review_thr)
        if action == "ALERT":
            n_alert += 1
            print(f"→ ALERT  {row['case_id']}  score={score:.3f}  -> GỌI")
            send(build_payload(call_record(row)), args.url, dry_run=not args.send)
            print()
        elif action == "REVIEW":
            n_review += 1
            print(f"· REVIEW {row['case_id']}  score={score:.3f}  -> chuyển ĐTV/ZNS")
    print(f"Tổng: ALERT {n_alert} (gọi) · REVIEW {n_review} (chuyển người) · "
          f"SKIP {len(df) - n_alert - n_review}")


if __name__ == "__main__":
    main()
