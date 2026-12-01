"""Auto-trigger: đọc LÔ giao dịch, quyết định KHI NÀO GỌI voicebot theo mức rủi ro của model.

Mỗi record = field /calls (như tx.json) + điểm model: `fraud_score` (0..1) hoặc `is_fraud`.
Quyết định 3 mức (chỉ mức cao mới gọi KH, tránh làm phiền ở mức rủi ro trung bình):

    fraud_score >= alert_threshold  (mặc định 0.70)  -> ALERT   -> GỌI voicebot
    review_threshold <= score < alert (mặc định 0.40)-> REVIEW  -> KHÔNG gọi, chuyển ĐTV/ZNS xem
    score < review_threshold                          -> SKIP    -> bỏ qua
    (không có score) is_fraud=true -> ALERT, is_fraud=false -> SKIP

Luồng: detection (model ra fraud_score) -> auto_trigger quyết định -> POST /calls cho ALERT.
AN TOÀN: mặc định DRY-RUN. Thêm --send mới gọi thật. Key qua env VOICEBOT_API_KEY.

Chạy (ở gốc voicebot_callback):
  python auto_trigger.py --input transactions.json
  python auto_trigger.py --input transactions.json --alert-threshold 0.8 --review-threshold 0.5
  $env:VOICEBOT_API_KEY="<key>"; python auto_trigger.py --input transactions.json --send
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from trigger_voicebot import DEFAULT_URL, _load, build_payload, send

# Ngưỡng NỐI từ model: train.py tính trên validation (theo ngân sách cảnh báo) rồi ghi vào metrics.json.
METRICS = Path(__file__).resolve().parent / "fraud_model" / "models" / "metrics.json"


def load_thresholds() -> tuple[float, float]:
    """Đọc alert/review threshold do model sinh. Thiếu file -> fallback 0.70/0.40."""
    try:
        t = json.loads(METRICS.read_text(encoding="utf-8"))["thresholds"]
        return float(t["alert_threshold"]), float(t["review_threshold"])
    except Exception:
        return 0.70, 0.40


ALERT_DEFAULT, REVIEW_DEFAULT = load_thresholds()


def decide(rec: dict, alert_thr: float, review_thr: float) -> tuple[str, float | None]:
    """Mức xử lý cho 1 giao dịch: ALERT (gọi) / REVIEW (chuyển người) / SKIP (bỏ qua)."""
    score = rec.get("fraud_score")
    if score is None:                                  # không có điểm -> dựa cờ is_fraud
        return ("ALERT" if rec.get("is_fraud") else "SKIP"), None
    score = float(score)
    if score >= alert_thr:
        return "ALERT", score
    if score >= review_thr:
        return "REVIEW", score
    return "SKIP", score


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="file JSON: list record giao dịch (kèm fraud_score)")
    ap.add_argument("--alert-threshold", type=float, default=ALERT_DEFAULT,
                    help=f"ngưỡng GỌI (mặc định {ALERT_DEFAULT} — lấy từ model/metrics.json)")
    ap.add_argument("--review-threshold", type=float, default=REVIEW_DEFAULT,
                    help=f"ngưỡng chuyển người xem (mặc định {REVIEW_DEFAULT} — từ model)")
    ap.add_argument("--url", default=os.environ.get("VOICEBOT_URL", DEFAULT_URL))
    ap.add_argument("--send", action="store_true", help="GỌI THẬT (mặc định dry-run)")
    args = ap.parse_args()

    records = _load(args.input)
    graded = [(r, *decide(r, args.alert_threshold, args.review_threshold)) for r in records]
    n_alert = sum(1 for _, a, _ in graded if a == "ALERT")
    n_review = sum(1 for _, a, _ in graded if a == "REVIEW")
    n_skip = sum(1 for _, a, _ in graded if a == "SKIP")
    print(f"Quét {len(records)} giao dịch -> ALERT {n_alert} (gọi) · REVIEW {n_review} (chuyển người) · "
          f"SKIP {n_skip} | ngưỡng gọi {args.alert_threshold}, xem {args.review_threshold}")
    if not args.send:
        print("# DRY-RUN — thêm --send để gọi thật\n")

    for rec, action, score in graded:
        cid = rec.get("case_id", "?")
        if action == "ALERT":
            print(f"→ ALERT  {cid}  score={score}  -> GỌI")
            send(build_payload(rec), args.url, dry_run=not args.send)
            print()
        elif action == "REVIEW":
            print(f"· REVIEW {cid}  score={score}  -> không gọi, chuyển ĐTV/ZNS")
    # SKIP không in để đỡ nhiễu


if __name__ == "__main__":
    main()
