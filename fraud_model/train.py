"""Phase 3 — Train & đánh giá. So sánh 3 hướng, chia THEO THỜI GIAN, đánh giá TỪNG KỊCH BẢN.

3 model (theo note):
  1. rule_based      — baseline luật nghiệp vụ (để chứng minh ML hơn luật truyền thống).
  2. isolation_forest — unsupervised (phòng khi thực tế thiếu nhãn).
  3. lightgbm        — supervised chính, xử lý mất cân bằng bằng scale_pos_weight.

Đánh giá: PR-AUC (chính cho mất cân bằng), ROC-AUC, + precision/recall theo NGÂN SÁCH cảnh báo
(K cảnh báo/ngày, như Fraud Alert Budget), + recall theo TỪNG kịch bản gian lận.
Lưu models/metrics.json + models/model.joblib (pipeline LightGBM cho Phase 4 export).

Chạy: python -m src.train
"""
from __future__ import annotations

import json
import sys

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import average_precision_score, f1_score, precision_score, recall_score, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import RobustScaler

from fraud_model import config as C
from fraud_model.features import CATEGORICAL_FEATURES, NUMERIC_FEATURES, build_preprocessor

ALERT_BUDGET_PER_DAY = 20          # ngân sách cảnh báo (nghiệp vụ đặt)


# --------------------------------------------------------------------------- #
def time_split(df):
    """Chia theo thời gian 60/20/20 — KHÔNG random (dữ liệu giao dịch)."""
    df = df.sort_values("timestamp").reset_index(drop=True)
    n = len(df)
    i1, i2 = int(n * 0.6), int(n * 0.8)
    return df.iloc[:i1], df.iloc[i1:i2], df.iloc[i2:]


def _days(df):
    t = pd.to_datetime(df["timestamp"])
    return max((t.max() - t.min()).total_seconds() / 86400, 1e-9)


def budget_threshold(val_scores, val_days, k_per_day=ALERT_BUDGET_PER_DAY):
    n = min(len(val_scores), max(1, round(k_per_day * val_days)))
    return float(np.sort(val_scores)[::-1][n - 1])


def eval_at(y, score, thr):
    pred = (score >= thr).astype(int)
    return {
        "pr_auc": float(average_precision_score(y, score)),
        "roc_auc": float(roc_auc_score(y, score)),
        "precision": float(precision_score(y, pred, zero_division=0)),
        "recall": float(recall_score(y, pred, zero_division=0)),
        "f1": float(f1_score(y, pred, zero_division=0)),
        "alerts_per_day": float(pred.sum() / _days_test),
    }


# --------------------------------------------------------------------------- #
# 1. Rule-based baseline
# --------------------------------------------------------------------------- #
def rule_score(df):
    """Điểm = số luật kích hoạt. Chú ý R3 dùng is_new_receiver để KHÔNG bắt nhầm trả lương (fan-in quen)."""
    thr = C.STRUCTURING_THRESHOLD_VND
    r = (
        (df["amount_vs_mean"] >= 5).astype(int)
        + (df["sender_n_receivers_1h"] >= 4).astype(int)
        + ((df["recv_n_senders_24h"] >= 4) & (df["is_new_receiver"] == 1)).astype(int)
        + (df["cnt_1h"] >= 5).astype(int)
        + ((df["amount_log"] >= np.log1p(0.9 * thr)) & (df["amount_log"] < np.log1p(thr))).astype(int)
    )
    return r.to_numpy(dtype=float)


# --------------------------------------------------------------------------- #
def main():
    global _days_test
    sys.stdout.reconfigure(encoding="utf-8")
    C.ensure_dirs()
    df = pd.read_csv(C.PROCESSED_FILE)
    tr, va, te = time_split(df)
    _days_test = _days(te)
    ytr, yva, yte = tr["is_fraud"].to_numpy(), va["is_fraud"].to_numpy(), te["is_fraud"].to_numpy()
    print(f"Split theo thời gian: train {len(tr):,} / val {len(va):,} / test {len(te):,} "
          f"| fraud test {int(yte.sum())} ({yte.mean():.2%})\n")

    feats = NUMERIC_FEATURES + CATEGORICAL_FEATURES
    Xtr, Xva, Xte = tr[feats], va[feats], te[feats]
    metrics = {"split": {"train": len(tr), "val": len(va), "test": len(te),
                         "fraud_test": int(yte.sum()), "budget_per_day": ALERT_BUDGET_PER_DAY}}

    # --- 1. Rule-based ---
    s_va, s_te = rule_score(va), rule_score(te)
    thr = budget_threshold(s_va, _days(va))
    metrics["rule_based"] = eval_at(yte, s_te, thr)

    # --- 2. Isolation Forest (unsupervised, chỉ feature số) ---
    scaler = RobustScaler().fit(Xtr[NUMERIC_FEATURES])
    iforest = IsolationForest(n_estimators=200, contamination=float(ytr.mean()),
                              random_state=C.RANDOM_SEED, n_jobs=-1)
    iforest.fit(scaler.transform(Xtr[NUMERIC_FEATURES]))
    s_va = -iforest.decision_function(scaler.transform(Xva[NUMERIC_FEATURES]))
    s_te = -iforest.decision_function(scaler.transform(Xte[NUMERIC_FEATURES]))
    metrics["isolation_forest"] = eval_at(yte, s_te, budget_threshold(s_va, _days(va)))

    # --- 3. LightGBM (supervised chính) ---
    prep = build_preprocessor()
    Xtr_t = prep.fit_transform(Xtr)
    Xva_t, Xte_t = prep.transform(Xva), prep.transform(Xte)
    spw = float((ytr == 0).sum() / max((ytr == 1).sum(), 1))
    clf = lgb.LGBMClassifier(
        n_estimators=2000, learning_rate=0.03, num_leaves=31, min_child_samples=50,
        subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
        scale_pos_weight=spw, random_state=C.RANDOM_SEED, n_jobs=-1, verbose=-1,
    )
    clf.fit(Xtr_t, ytr, eval_set=[(Xva_t, yva)], eval_metric="average_precision",
            callbacks=[lgb.early_stopping(150, first_metric_only=True, verbose=False)])
    s_va = clf.predict_proba(Xva_t)[:, 1]
    s_te = clf.predict_proba(Xte_t)[:, 1]
    thr_lgb = budget_threshold(s_va, _days(va))
    metrics["lightgbm"] = eval_at(yte, s_te, thr_lgb)
    metrics["lightgbm"]["best_iteration"] = int(clf.best_iteration_ or clf.n_estimators)

    # Ngưỡng NỐI cho auto_trigger: tính từ validation (xác suất model), KHÔNG phải số đặt tay.
    #   alert  = cutoff xác suất cho ~K cảnh báo/ngày trên validation (gọi KH).
    #   review = nửa ngưỡng gọi -> dải biên, chuyển ĐTV/ZNS xem (không gọi).
    review_thr = thr_lgb * 0.5
    metrics["thresholds"] = {
        "alert_threshold": round(float(thr_lgb), 4),
        "review_threshold": round(float(review_thr), 4),
        "note": (f"alert = ngưỡng xác suất ~{ALERT_BUDGET_PER_DAY} cảnh báo/ngày trên validation; "
                 f"review = 1/2 alert. auto_trigger.py đọc 2 số này."),
    }

    # --- Recall theo TỪNG kịch bản (LightGBM, ngưỡng ngân sách) ---
    te_pred = (s_te >= thr_lgb).astype(int)
    per = {}
    for scen in C.FRAUD_SCENARIOS:
        mask = (te["fraud_scenario"] == scen).to_numpy()
        if mask.sum():
            per[scen] = {"n": int(mask.sum()), "recall": float(te_pred[mask].mean())}
    metrics["lightgbm_per_scenario_recall"] = per

    # --- Lưu ---
    best = max(["rule_based", "isolation_forest", "lightgbm"], key=lambda m: metrics[m]["pr_auc"])
    metrics["best_model"] = best
    (C.MODELS / "metrics.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    joblib.dump(Pipeline([("prep", prep), ("clf", clf)]), C.MODELS / "model.joblib")

    # --- In ---
    print(f"{'model':18s} {'PR-AUC':>8s} {'ROC-AUC':>8s} {'prec':>7s} {'recall':>7s} {'F1':>6s} {'alerts/d':>9s}")
    for m in ("rule_based", "isolation_forest", "lightgbm"):
        x = metrics[m]
        print(f"{m:18s} {x['pr_auc']:>8.3f} {x['roc_auc']:>8.3f} {x['precision']:>7.3f} "
              f"{x['recall']:>7.3f} {x['f1']:>6.3f} {x['alerts_per_day']:>9.1f}")
    print(f"\n==> Model tốt nhất (PR-AUC): {best}")
    print(f"\nLightGBM — recall theo kịch bản @ {ALERT_BUDGET_PER_DAY} cảnh báo/ngày:")
    for scen, v in per.items():
        print(f"  {scen:18s} n={v['n']:>4d}  recall={v['recall']:.3f}")
    print(f"\nĐã lưu models/metrics.json + models/model.joblib")


if __name__ == "__main__":
    main()
