"""Auto-trigger: đọc LÔ giao dịch, tự động gọi voicebot CHỈ cho giao dịch bị gắn cờ gian lận.

Mỗi record = các field /calls (như tx.json) + điểm từ model: `fraud_score` (0..1) hoặc `is_fraud`.
Gọi khi fraud_score >= --threshold (mặc định 0.5) hoặc is_fraud=true. Số còn lại bỏ qua.

Luồng: detection (model ra fraud_score)  ->  auto_trigger lọc ngưỡng  ->  POST /calls.
AN TOÀN: mặc định DRY-RUN. Thêm --send mới gọi thật. Key qua env VOICEBOT_API_KEY.

Chạy (ở gốc voicebot_callback):
  python auto_trigger.py --input transactions.json                 # dry-run
  python auto_trigger.py --input transactions.json --threshold 0.6
  $env:VOICEBOT_API_KEY="<key>"; python auto_trigger.py --input transactions.json --send
"""
from __future__ import annotations

import argparse
import os
import sys

from trigger_voicebot import DEFAULT_URL, _load, build_payload, send


def is_flagged(rec: dict, threshold: float) -> bool:
    """Gắn cờ gian lận: ưu tiên fraud_score, nếu không có thì dùng is_fraud."""
    score = rec.get("fraud_score")
    if score is not None:
        return float(score) >= threshold
    return bool(rec.get("is_fraud"))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="file JSON: list record giao dịch (kèm fraud_score)")
    ap.add_argument("--threshold", type=float, default=0.5, help="ngưỡng fraud_score để gọi (mặc định 0.5)")
    ap.add_argument("--url", default=os.environ.get("VOICEBOT_URL", DEFAULT_URL))
    ap.add_argument("--send", action="store_true", help="GỌI THẬT (mặc định dry-run)")
    args = ap.parse_args()

    records = _load(args.input)
    flagged = [r for r in records if is_flagged(r, args.threshold)]
    print(f"Quét {len(records)} giao dịch -> {len(flagged)} bị gắn cờ (ngưỡng {args.threshold}) -> gọi voicebot")
    if not args.send:
        print("# DRY-RUN — thêm --send để gọi thật\n")

    for r in flagged:
        sc = r.get("fraud_score", r.get("is_fraud"))
        print(f"→ {r.get('case_id', '?')}  score={sc}")
        send(build_payload(r), args.url, dry_run=not args.send)
        print()


if __name__ == "__main__":
    main()
