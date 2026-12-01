"""Trigger RA voicebot — dựng đúng body `POST /calls` và gửi đi.

API thật của team: POST {VOICEBOT_URL}/calls (mặc định http://192.168.98.229:8690/calls).
AN TOÀN: mặc định DRY-RUN (chỉ in request). Thêm --send mới gọi thật -> KÍCH HOẠT GỌI ĐIỆN.
Header auth (nếu cần): đặt qua env VOICEBOT_AUTH (-> Authorization) hoặc VOICEBOT_API_KEY (-> X-Api-Key).

Input là record PHẲNG (model gian lận cho biết giao dịch đáng ngờ; thông tin khách/thẻ/merchant
phải enrich sẵn vào record vì /calls cần chúng). Bỏ --input = dùng record mẫu.

Chạy (đứng ở gốc voicebot_callback):
  python trigger_voicebot.py                     # in request mẫu (dry-run)
  python trigger_voicebot.py --input tx.json     # dry-run từ file (1 record hoặc list)
  VOICEBOT_AUTH="Bearer xxx" python trigger_voicebot.py --input tx.json --send
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_URL = "http://192.168.98.229:8690/calls"

# Record mẫu 
SAMPLE = {
    "case_id": "CASE-LAN-001",
    "name": "Nguyễn Văn Test", "cccd": "031205009876", "gender": "Anh",
    "phone_number": "1001", "phone_sms": "1001",
    "card_id": "CARD_9876", "card_masked_number": "356780******9876",
    "tx_type": "POS", "tx_time": "2026-12-01T09:58:00+07:00", "amount": 3500000, "currency": "VND",
    "merchant_id": "MID002", "merchant_name": "Tiki", "merchant_nation": "VN",
}

_REQUIRED = ("case_id", "phone_number", "card_id", "tx_type", "tx_time", "amount")


def build_payload(tx: dict) -> dict:
    """Map 1 record phẳng -> đúng cấu trúc body /calls (customer{...}, transaction{...merchant_info})."""
    missing = [k for k in _REQUIRED if tx.get(k) in (None, "")]
    if missing:
        raise ValueError("record thiếu trường: " + ", ".join(missing))
    return {
        "case_id": tx["case_id"],
        "customer": {
            "name": tx.get("name", ""),
            "id": tx.get("cccd", ""),
            "gender": tx.get("gender", ""),
            "phone_number": tx["phone_number"],
            "phone_sms": tx.get("phone_sms") or tx["phone_number"],
            "card_id": tx["card_id"],
            "card_masked_number": tx.get("card_masked_number", ""),
        },
        "transaction": {
            "type": tx["tx_type"],
            "time": tx["tx_time"],
            "amount": int(tx["amount"]),
            "currency": tx.get("currency", "VND"),
            "merchant_info": {
                "id": tx.get("merchant_id", ""),
                "name": tx.get("merchant_name", ""),
                "nation_id": tx.get("merchant_nation", ""),
            },
        },
    }


def _headers() -> dict:
    h = {"Content-Type": "application/json; charset=utf-8"}
    if os.environ.get("VOICEBOT_AUTH"):
        h["Authorization"] = os.environ["VOICEBOT_AUTH"]
    if os.environ.get("VOICEBOT_API_KEY"):
        h["X-Api-Key"] = os.environ["VOICEBOT_API_KEY"]
    return h


def send(payload: dict, url: str, dry_run: bool = True):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")   # UTF-8 như PowerShell gốc
    headers = _headers()
    if dry_run:
        print(f"[DRY-RUN] POST {url}")
        for k, v in headers.items():
            print(f"  {k}: {v}")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return None
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            out = r.read().decode("utf-8")
            print(f"HTTP {r.status}\n{out}")
            return out
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        hint = "  -> đặt $env:VOICEBOT_API_KEY=\"<key>\" rồi chạy lại" if e.code == 401 else ""
        raise SystemExit(f"HTTP {e.code}: {detail}{hint}")
    except urllib.error.URLError as e:
        raise SystemExit(f"Không kết nối được {url}: {e}")


def _load(path: str) -> list[dict]:
    if not os.path.exists(path):
        raise SystemExit(f"Không thấy file '{path}'. Tạo file JSON record, hoặc bỏ --input để dùng record mẫu.")
    data = json.load(open(path, encoding="utf-8"))
    return data if isinstance(data, list) else [data]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", help="file JSON: 1 record hoặc list record. Bỏ trống = record mẫu")
    ap.add_argument("--url", default=os.environ.get("VOICEBOT_URL", DEFAULT_URL))
    ap.add_argument("--send", action="store_true", help="GỬI THẬT (mặc định dry-run, chỉ in)")
    args = ap.parse_args()

    records = _load(args.input) if args.input else [SAMPLE]
    if not args.send:
        print("# DRY-RUN — thêm --send để gọi thật (sẽ kích hoạt voicebot gọi điện)\n")
    for tx in records:
        send(build_payload(tx), args.url, dry_run=not args.send)
        print()


if __name__ == "__main__":
    main()
