"""Phase 2 — Feature engineering. Biến giao dịch thô thành đặc trưng cho model.

Chống data leakage: mọi đặc trưng hành vi chỉ nhìn QUÁ KHỨ của chính sender đó —
rolling theo cửa sổ thời gian lùi, mức chi lịch sử dùng expanding().mean().shift(1),
cờ new_receiver/new_device tính theo thứ tự thời gian (lần đầu xuất hiện).

Chạy: python -m src.features        (đọc data/raw -> ghi data/processed)
"""
from __future__ import annotations

import sys
from collections import defaultdict, deque

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import OneHotEncoder, RobustScaler

from fraud_model import config as C

# Đặc trưng đưa vào model (Phase 3 dùng đúng 2 danh sách này)
NUMERIC_FEATURES = [
    "amount_log", "hour_sin", "hour_cos", "dayofweek", "is_night", "is_weekend",
    "is_foreign", "is_new_receiver", "is_new_device",
    "cnt_1h", "cnt_24h", "cnt_7d", "sum_1h_log", "sum_24h_log", "sum_7d_log",
    "amount_vs_mean", "time_since_last_min",
    # Quan hệ gửi/nhận (bắt mule_fanin / fanout) — chỉ dùng quá khứ (compute-then-commit)
    "recv_n_senders_1h", "recv_n_senders_24h", "recv_cnt_24h", "recv_sum_24h_log",
    "sender_n_receivers_1h",
]
CATEGORICAL_FEATURES = ["tx_type", "channel", "currency"]
KEEP_COLS = ["transaction_id", "timestamp", "sender_id", "receiver_id",
             "is_fraud", "fraud_scenario", "fraud_campaign_id"]


# --------------------------------------------------------------------------- #
def add_time_features(df: pd.DataFrame) -> pd.DataFrame:
    h = df["timestamp"].dt.hour
    df["hour_sin"] = np.sin(2 * np.pi * h / 24)
    df["hour_cos"] = np.cos(2 * np.pi * h / 24)
    df["dayofweek"] = df["timestamp"].dt.dayofweek.astype(float)
    df["is_night"] = h.between(0, 5).astype(int)              # 0h-5h
    df["is_weekend"] = (df["timestamp"].dt.dayofweek >= 5).astype(int)
    return df


def add_rolling_features(df: pd.DataFrame) -> pd.DataFrame:
    """Rolling theo sender — chỉ dùng quá khứ (cửa sổ thời gian lùi tới hiện tại)."""
    df = df.sort_values(["sender_id", "timestamp"]).reset_index(drop=True)
    idx = df.set_index("timestamp")
    grp = idx.groupby("sender_id")["amount"]
    for win, label in [("1h", "1h"), ("24h", "24h"), ("7D", "7d")]:
        roll = grp.rolling(win)
        df[f"cnt_{label}"] = roll.count().to_numpy()         # order khớp vì đã sort sender+timestamp
        df[f"sum_{label}"] = roll.sum().to_numpy()
    # Mức chi lịch sử: trung bình các giao dịch TRƯỚC đó của sender (shift(1) -> không dùng dòng hiện tại)
    prev_mean = grp.apply(lambda s: s.expanding().mean().shift(1)).to_numpy()
    df["amount_vs_mean"] = (df["amount"] / prev_mean)
    df["amount_vs_mean"] = df["amount_vs_mean"].replace([np.inf, -np.inf], np.nan).fillna(1.0)
    # Thời gian từ giao dịch trước của sender (phút)
    tsl = df.groupby("sender_id")["timestamp"].diff().dt.total_seconds().div(60)
    df["time_since_last_min"] = tsl.fillna(7 * 24 * 60).clip(upper=7 * 24 * 60)
    return df


def add_entity_features(df: pd.DataFrame) -> pd.DataFrame:
    """Lần ĐẦU sender chuyển cho người nhận / dùng thiết bị này (theo thứ tự thời gian)."""
    df = df.sort_values(["sender_id", "timestamp"]).reset_index(drop=True)
    df["is_new_receiver"] = (df.groupby(["sender_id", "receiver_id"]).cumcount() == 0).astype(int)
    df["is_new_device"] = (df.groupby(["sender_id", "device_id"]).cumcount() == 0).astype(int)
    return df


def add_network_features(df: pd.DataFrame) -> pd.DataFrame:
    """Quan hệ người gửi/người nhận theo thời gian — chống leakage kiểu compute-then-commit:
    với mỗi giao dịch, tính từ các giao dịch TRƯỚC đó rồi mới ghi giao dịch hiện tại vào lịch sử.

    - recv_n_senders_{1h,24h}: số người GỬI khác nhau tới cùng receiver trong cửa sổ (bắt mule_fanin)
    - recv_cnt_24h / recv_sum_24h: lưu lượng tiền vào receiver trong 24h
    - sender_n_receivers_1h: số người NHẬN khác nhau của 1 sender trong 1h (bắt fanout)
    """
    df = df.sort_values("timestamp").reset_index(drop=True)
    ts = (df["timestamp"].astype("int64") // 10**9).to_numpy()
    snd = df["sender_id"].to_numpy(); rcv = df["receiver_id"].to_numpy()
    amt = df["amount"].to_numpy(dtype=float)
    n = len(df); H1, H24 = 3600, 86400
    recv_hist: dict = defaultdict(deque)   # receiver -> deque[(ts, sender, amount)]
    send_hist: dict = defaultdict(deque)   # sender   -> deque[(ts, receiver)]
    r_ns1 = np.empty(n); r_ns24 = np.empty(n); r_cnt = np.empty(n); r_sum = np.empty(n); s_nr1 = np.empty(n)
    for i in range(n):
        t = int(ts[i]); s = snd[i]; r = rcv[i]; a = amt[i]
        dr = recv_hist[r]
        while dr and dr[0][0] < t - H24:
            dr.popleft()
        set24, set1, cnt, tot = set(), set(), 0, 0.0
        for tt, ss, aa in dr:
            cnt += 1; tot += aa; set24.add(ss)
            if tt >= t - H1:
                set1.add(ss)
        set24.add(s); set1.add(s)                 # tính cả giao dịch hiện tại (như device_n_cards của repo)
        r_ns24[i] = len(set24); r_ns1[i] = len(set1); r_cnt[i] = cnt + 1; r_sum[i] = tot + a
        ds = send_hist[s]
        while ds and ds[0][0] < t - H1:
            ds.popleft()
        rset = {rr for _, rr in ds}; rset.add(r)
        s_nr1[i] = len(rset)
        dr.append((t, s, a)); ds.append((t, r))   # commit SAU khi đã tính
    df["recv_n_senders_1h"] = r_ns1
    df["recv_n_senders_24h"] = r_ns24
    df["recv_cnt_24h"] = r_cnt
    df["recv_sum_24h_log"] = np.log1p(r_sum)
    df["sender_n_receivers_1h"] = s_nr1
    return df


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df["amount_log"] = np.log1p(df["amount"].astype(float))
    df["is_foreign"] = (df["ip_country"] != C.HOME_COUNTRY).astype(int)
    df = add_rolling_features(df)
    df = add_entity_features(df)
    df = add_time_features(df)
    df = add_network_features(df)
    for w in ("1h", "24h", "7d"):
        df[f"sum_{w}_log"] = np.log1p(df[f"sum_{w}"].fillna(0.0))
    df = df.sort_values("timestamp").reset_index(drop=True)   # theo thời gian cho time-split (Phase 3)
    return df[KEEP_COLS + NUMERIC_FEATURES + CATEGORICAL_FEATURES]


def build_preprocessor() -> ColumnTransformer:
    """Khối tiền xử lý để gói vào Pipeline model (fit trên train -> không leakage).

    RobustScaler (median/IQR) giữ outlier gian lận vẫn 'lồi' sau chuẩn hoá; OneHot cho hạng mục.
    """
    return ColumnTransformer([
        ("num", RobustScaler(), NUMERIC_FEATURES),
        ("cat", OneHotEncoder(handle_unknown="ignore"), CATEGORICAL_FEATURES),
    ])


def _sanity(df: pd.DataFrame) -> None:
    """In vài kiểm chứng: đặc trưng có tách được normal vs anomaly không + check leakage cơ bản."""
    assert df[NUMERIC_FEATURES].isna().sum().sum() == 0, "Còn NaN trong đặc trưng số"
    assert (df["time_since_last_min"] >= 0).all(), "time_since_last âm (sai thứ tự thời gian)"
    print("\nKiểm chứng đặc trưng (trung bình hợp lệ vs gian lận):")
    print(f"{'feature':20s} {'legit':>12s} {'fraud':>12s}")
    g = df.groupby("is_fraud")
    for f in ["amount_vs_mean", "cnt_1h", "is_new_device",
              "recv_n_senders_24h", "sender_n_receivers_1h"]:
        m = g[f].mean()
        print(f"{f:20s} {m.get(0, float('nan')):>12.3f} {m.get(1, float('nan')):>12.3f}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    C.ensure_dirs()
    raw = pd.read_csv(C.RAW_FILE)
    print(f"Đọc {len(raw):,} giao dịch thô từ {C.RAW_FILE.name}")
    df = build_features(raw)
    df.to_csv(C.PROCESSED_FILE, index=False, encoding="utf-8")
    print(f"Đã tạo {len(NUMERIC_FEATURES) + len(CATEGORICAL_FEATURES)} đặc trưng "
          f"({len(NUMERIC_FEATURES)} số + {len(CATEGORICAL_FEATURES)} hạng mục) "
          f"-> {C.PROCESSED_FILE}")
    _sanity(df)


if __name__ == "__main__":
    main()
