"""Cấu hình chung: seed, đường dẫn, tham số sinh dữ liệu. Mọi module import từ đây."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

RANDOM_SEED = 42

# --- Đường dẫn ---
ROOT = Path(__file__).resolve().parent
DATA_RAW = ROOT / "data" / "raw"
DATA_PROCESSED = ROOT / "data" / "processed"
MODELS = ROOT / "models"
RAW_FILE = DATA_RAW / "transactions.csv"
ACCOUNTS_FILE = DATA_RAW / "accounts.csv"
PROCESSED_FILE = DATA_PROCESSED / "features.csv"

# --- Quy mô (Phase 1) ---
N_ACCOUNTS = 2_000
WINDOW_DAYS = 60
END_DATE = datetime(2026, 12, 1)       # mốc cuối (cố định để tái lập)

# Hợp lệ sinh theo hành vi; fraud + hard-negative CỘNG THÊM (additive, như SynCCFD)
LEGIT_RATE_RANGE = (0.20, 0.70)        # số giao dịch/ngày mỗi account
FRAUD_TARGET_ROWS = 1_000              # ~2% khi tổng ~50k
HARD_NEG_TARGET_ROWS = 750             # ~1.5% — giao dịch trông lạ nhưng HỢP LỆ

# --- Hạng mục ---
TX_TYPES = ["TWO", "TWFA"]
TX_TYPE_P = [0.7, 0.3]
CHANNELS = ["MOBILE_APP", "WEB", "API", "COUNTER"]
CHANNEL_P = [0.60, 0.25, 0.10, 0.05]
CURRENCIES = ["VND", "USD"]
CURRENCY_P = [0.95, 0.05]
ACCOUNT_TYPES = ["personal", "business"]
ACCOUNT_TYPE_P = [0.85, 0.15]
HOME_COUNTRY = "VN"
FOREIGN_COUNTRIES = ["US", "SG", "JP", "KR", "CN", "GB", "DE"]

STRUCTURING_THRESHOLD_VND = 20_000_000  # hạn mức cảnh báo (structuring quẹt sát dưới mức này)

# --- Nhãn (GT_* chỉ để đánh giá, KHÔNG đưa vào model) ---
SC_NORMAL = "normal"
FRAUD_SCENARIOS = ["amount_outlier", "account_takeover", "structuring", "mule_fanin", "fanout"]
HARD_NEG_SCENARIOS = ["hn_big_legit", "hn_travel", "hn_new_device", "hn_small_burst", "hn_payroll_fanin"]

RAW_COLUMNS = [
    "transaction_id", "timestamp", "tx_type", "sender_id", "receiver_id",
    "amount", "currency", "channel", "device_id", "ip_country",
    "is_fraud", "fraud_scenario", "fraud_campaign_id",
]
ACCOUNT_COLUMNS = [
    "account_id", "account_type", "open_date", "account_age_days", "home_country",
    "agent_type", "mean_log_amount", "daily_rate", "n_devices", "n_beneficiaries",
]


def ensure_dirs() -> None:
    for d in (DATA_RAW, DATA_PROCESSED, MODELS):
        d.mkdir(parents=True, exist_ok=True)
