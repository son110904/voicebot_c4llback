"""Phase 1 (V2) — Sinh dữ liệu TWO/TWFA theo HÀNH VI tài khoản, bám SynCCFD + Fraud Detection Simulator.

Nguyên tắc:
- Đơn vị mô phỏng là TÀI KHOẢN: mỗi account có hồ sơ (mức chi, tần suất, thiết bị, người nhận quen,
  static/traveler) rồi tự sinh chuỗi giao dịch hợp lệ của nó (Fraud Detection Simulator).
- Gian lận là CAMPAIGN CỘNG THÊM, không sửa/gán lại lịch sử hợp lệ (SynCCFD). Mỗi vụ có fraud_campaign_id.
- Có HARD NEGATIVES: giao dịch trông lạ nhưng HỢP LỆ (mua nhà, đi nước ngoài, đổi máy) để model không
  học sai 'to/đêm/máy lạ = gian lận'.
- Nhãn: is_fraud (nhị phân) + fraud_scenario (loại) + fraud_campaign_id. 3 cột này CHỈ để đánh giá.

Chạy: python -m src.data_generator
"""
from __future__ import annotations

import sys
from datetime import timedelta

import numpy as np
import pandas as pd

from fraud_model import config as C


# --------------------------------------------------------------------------- #
# Hồ sơ tài khoản
# --------------------------------------------------------------------------- #
def make_accounts(rng: np.random.Generator):
    ids = np.array([f"ACC-{i:05d}" for i in range(C.N_ACCOUNTS)])
    acc: dict[str, dict] = {}
    for a in ids:
        age = int(rng.integers(30, 365 * 5))
        acc[a] = {
            "account_id": a,
            "account_type": str(rng.choice(C.ACCOUNT_TYPES, p=C.ACCOUNT_TYPE_P)),
            "open_date": str((C.END_DATE - timedelta(days=age)).date()),
            "account_age_days": age,
            "home_country": C.HOME_COUNTRY,
            "agent_type": "traveler" if rng.random() < 0.15 else "static",
            "mean_log": float(rng.normal(13.0, 0.6)),          # ln(số tiền) điển hình
            "daily_rate": float(rng.uniform(*C.LEGIT_RATE_RANGE)),
            "devices": [f"DEV-{int(rng.integers(0, 10**6)):06d}" for _ in range(int(rng.integers(1, 3)))],
            "beneficiaries": [str(rng.choice(ids)) for _ in range(int(rng.integers(2, 8)))],
        }
    return ids, acc


# --------------------------------------------------------------------------- #
# Helper
# --------------------------------------------------------------------------- #
def _rand_time(rng, night: bool = False):
    start = C.END_DATE - timedelta(days=C.WINDOW_DAYS)
    day = start + timedelta(seconds=float(rng.random() * C.WINDOW_DAYS * 86400))
    w = np.ones(24)
    if night:
        w[1:5] = 10.0
    else:
        w[8:22] = 6.0
    hour = int(rng.choice(24, p=w / w.sum()))
    return day.replace(hour=hour, minute=int(rng.integers(0, 60)), second=int(rng.integers(0, 60)),
                       microsecond=0)


def _known_receiver(rng, prof) -> str:
    if rng.random() < 0.9:
        return str(rng.choice(prof["beneficiaries"]))
    return f"ACC-{int(rng.integers(0, C.N_ACCOUNTS)):05d}"


def _new_receiver(rng) -> str:
    return f"EXT-{int(rng.integers(0, 10**6)):06d}"


def _tx(rng, prof, *, is_fraud=0, scenario=C.SC_NORMAL, campaign="", **ovr) -> dict:
    base = {
        "timestamp": ovr.pop("timestamp", _rand_time(rng)),
        "tx_type": str(rng.choice(C.TX_TYPES, p=C.TX_TYPE_P)),
        "sender_id": prof["account_id"],
        "receiver_id": ovr.pop("receiver_id", _known_receiver(rng, prof)),
        "amount": ovr.pop("amount", int(round(np.exp(rng.normal(prof["mean_log"], 0.35))))),
        "currency": str(rng.choice(C.CURRENCIES, p=C.CURRENCY_P)),
        "channel": str(rng.choice(C.CHANNELS, p=C.CHANNEL_P)),
        "device_id": ovr.pop("device_id", str(rng.choice(prof["devices"]))),
        "ip_country": ovr.pop("ip_country", C.HOME_COUNTRY),
        "is_fraud": is_fraud, "fraud_scenario": scenario, "fraud_campaign_id": campaign,
    }
    base.update(ovr)
    return base


# --------------------------------------------------------------------------- #
# Hợp lệ (theo hành vi từng account)
# --------------------------------------------------------------------------- #
def gen_legit(rng, ids, acc) -> list[dict]:
    rows = []
    for a in ids:
        prof = acc[a]
        for _ in range(int(rng.poisson(prof["daily_rate"] * C.WINDOW_DAYS))):
            ip = C.HOME_COUNTRY
            if prof["agent_type"] == "traveler" and rng.random() < 0.08:
                ip = str(rng.choice(C.FOREIGN_COUNTRIES))          # traveler đi nước ngoài: vẫn hợp lệ
            rows.append(_tx(rng, prof, ip_country=ip))
    return rows


# --------------------------------------------------------------------------- #
# Hard negatives (trông lạ nhưng HỢP LỆ, is_fraud=0)
# --------------------------------------------------------------------------- #
def gen_hard_negatives(rng, ids, acc, n_rows) -> list[dict]:
    rows = []
    while len(rows) < n_rows:
        prof = acc[str(rng.choice(ids))]
        kind = str(rng.choice(C.HARD_NEG_SCENARIOS))
        if kind == "hn_big_legit":           # lệnh rất lớn nhưng tới người nhận QUEN (mua nhà/xe)
            rows.append(_tx(rng, prof, amount=int(np.exp(prof["mean_log"]) * rng.uniform(8, 20)),
                            receiver_id=str(rng.choice(prof["beneficiaries"])), scenario=kind))
        elif kind == "hn_travel":            # IP nước ngoài do đi công tác
            rows.append(_tx(rng, prof, ip_country=str(rng.choice(C.FOREIGN_COUNTRIES)), scenario=kind))
        elif kind == "hn_new_device":        # đổi điện thoại -> thiết bị mới, tới người nhận quen
            rows.append(_tx(rng, prof, device_id=f"DEV-{int(rng.integers(0, 10**6)):06d}",
                            receiver_id=str(rng.choice(prof["beneficiaries"])), scenario=kind))
        elif kind == "hn_small_burst":       # nhiều lệnh nhỏ hợp lệ trong thời gian ngắn
            base = _rand_time(rng)
            for _ in range(int(rng.integers(3, 6))):
                rows.append(_tx(rng, prof, timestamp=base + timedelta(minutes=float(rng.uniform(0, 30))),
                                amount=int(np.exp(prof["mean_log"]) * rng.uniform(0.2, 0.6)),
                                receiver_id=str(rng.choice(prof["beneficiaries"])), scenario=kind))
        else:                                # hn_payroll_fanin: NHIỀU người gửi -> 1 receiver HỢP LỆ (trả lương)
            employer = str(rng.choice(ids))                   # tài khoản công ty (người nhận quen, hợp lệ)
            base = _rand_time(rng)
            for s in rng.choice(ids, size=int(rng.integers(5, 12)), replace=False):
                p2 = acc[str(s)]
                rows.append(_tx(rng, p2, timestamp=base + timedelta(minutes=float(rng.uniform(0, 480))),
                                amount=int(np.exp(p2["mean_log"]) * rng.uniform(2, 6)),
                                receiver_id=employer, scenario=kind))
    return rows


# --------------------------------------------------------------------------- #
# Fraud campaigns (CỘNG THÊM, mỗi vụ 1 fraud_campaign_id)
# --------------------------------------------------------------------------- #
def gen_fraud(rng, ids, acc, target_rows) -> list[dict]:
    rows, cid = [], 0
    while len(rows) < target_rows:
        cid += 1
        c = f"CMP-{cid:05d}"
        scen = str(rng.choice(C.FRAUD_SCENARIOS))

        if scen == "amount_outlier":                 # gửi 5-20x mức quen tới người nhận LẠ
            prof = acc[str(rng.choice(ids))]
            for _ in range(int(rng.integers(1, 3))):
                rows.append(_tx(rng, prof, amount=int(np.exp(prof["mean_log"]) * rng.uniform(5, 20)),
                                receiver_id=_new_receiver(rng), is_fraud=1, scenario=scen, campaign=c))

        elif scen == "account_takeover":             # chiếm quyền: burst nhiều lệnh tới nhiều người nhận mới
            prof = acc[str(rng.choice(ids))]
            dev = f"DEV-NEW-{int(rng.integers(0, 10**6)):06d}"
            ip = str(rng.choice(C.FOREIGN_COUNTRIES))
            base = _rand_time(rng, night=True)
            for _ in range(int(rng.integers(5, 10))):
                rows.append(_tx(rng, prof, timestamp=base + timedelta(minutes=float(rng.uniform(0, 15))),
                                amount=int(np.exp(prof["mean_log"]) * rng.uniform(2, 8)),
                                device_id=dev, ip_country=ip, channel=str(rng.choice(["WEB", "API"])),
                                receiver_id=_new_receiver(rng), is_fraud=1, scenario=scen, campaign=c))

        elif scen == "structuring":                  # chia nhỏ sát dưới ngưỡng cảnh báo
            prof = acc[str(rng.choice(ids))]
            base = _rand_time(rng); rcv = _new_receiver(rng)
            for _ in range(int(rng.integers(4, 8))):
                rows.append(_tx(rng, prof, timestamp=base + timedelta(minutes=float(rng.uniform(0, 180))),
                                amount=int(C.STRUCTURING_THRESHOLD_VND * rng.uniform(0.90, 0.999)),
                                receiver_id=rcv, is_fraud=1, scenario=scen, campaign=c))

        elif scen == "mule_fanin":                   # NHIỀU người gửi -> 1 tài khoản nhận (mule)
            mule = f"MULE-{int(rng.integers(0, 10**6)):06d}"
            base = _rand_time(rng)
            for s in rng.choice(ids, size=int(rng.integers(5, 10)), replace=False):
                prof = acc[str(s)]
                rows.append(_tx(rng, prof, timestamp=base + timedelta(minutes=float(rng.uniform(0, 1440))),
                                amount=int(np.exp(prof["mean_log"]) * rng.uniform(1, 4)),
                                receiver_id=mule, is_fraud=1, scenario=scen, campaign=c))

        else:                                        # fanout: 1 người gửi -> NHIỀU người nhận nhanh
            prof = acc[str(rng.choice(ids))]
            dev = f"DEV-NEW-{int(rng.integers(0, 10**6)):06d}"; base = _rand_time(rng)
            for _ in range(int(rng.integers(5, 10))):
                rows.append(_tx(rng, prof, timestamp=base + timedelta(minutes=float(rng.uniform(0, 60))),
                                amount=int(np.exp(prof["mean_log"]) * rng.uniform(1, 5)),
                                device_id=dev, receiver_id=_new_receiver(rng),
                                is_fraud=1, scenario=scen, campaign=c))
    return rows


# --------------------------------------------------------------------------- #
# Lắp ráp
# --------------------------------------------------------------------------- #
def generate():
    ss = np.random.SeedSequence(C.RANDOM_SEED)
    r_acc, r_legit, r_fraud, r_hn = (np.random.default_rng(s) for s in ss.spawn(4))  # luồng RNG tách biệt

    ids, acc = make_accounts(r_acc)
    rows = (gen_legit(r_legit, ids, acc)
            + gen_hard_negatives(r_hn, ids, acc, C.HARD_NEG_TARGET_ROWS)
            + gen_fraud(r_fraud, ids, acc, C.FRAUD_TARGET_ROWS))

    df = pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)
    df["transaction_id"] = [f"TX-{i:07d}" for i in range(len(df))]
    df["timestamp"] = df["timestamp"].astype(str)

    acc_df = pd.DataFrame([{
        "account_id": p["account_id"], "account_type": p["account_type"], "open_date": p["open_date"],
        "account_age_days": p["account_age_days"], "home_country": p["home_country"],
        "agent_type": p["agent_type"], "mean_log_amount": round(p["mean_log"], 3),
        "daily_rate": round(p["daily_rate"], 3), "n_devices": len(p["devices"]),
        "n_beneficiaries": len(p["beneficiaries"]),
    } for p in acc.values()])
    return df[C.RAW_COLUMNS], acc_df[C.ACCOUNT_COLUMNS]


def print_stats(df: pd.DataFrame) -> None:
    n, nf = len(df), int(df["is_fraud"].sum())
    nhn = int((df["fraud_scenario"].isin(C.HARD_NEG_SCENARIOS)).sum())
    print(f"Tổng giao dịch: {n:,}")
    print(f"  Hợp lệ (fraud=0): {n - nf:,} ({1 - nf / n:.2%})  — trong đó hard-negative: {nhn:,}")
    print(f"  Gian lận (fraud=1): {nf:,} ({nf / n:.2%})")
    print(f"  Số campaign gian lận: {df.loc[df.is_fraud == 1, 'fraud_campaign_id'].nunique():,}")
    print("\nTheo kịch bản gian lận:")
    for t, c in df[df.is_fraud == 1]["fraud_scenario"].value_counts().items():
        print(f"  {t:18s} {c:,}")
    print("\nHard negatives (hợp lệ nhưng trông lạ):")
    for t, c in df[df.fraud_scenario.isin(C.HARD_NEG_SCENARIOS)]["fraud_scenario"].value_counts().items():
        print(f"  {t:18s} {c:,}")
    print(f"\nSố tiền (VND): trung vị {int(df.amount.median()):,} | max {df.amount.max():,}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    C.ensure_dirs()
    df, acc_df = generate()
    df.to_csv(C.RAW_FILE, index=False, encoding="utf-8")
    acc_df.to_csv(C.ACCOUNTS_FILE, index=False, encoding="utf-8")
    print(f"Đã sinh -> {C.RAW_FILE} + {C.ACCOUNTS_FILE.name}\n")
    print_stats(df)


if __name__ == "__main__":
    main()
