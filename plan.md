# Plan: Nối code & Deploy chuẩn — Voicebot Callback

Tài liệu này mô tả (A) cách các khối code nối với nhau end-to-end, (B) những phần **còn thiếu** phải thêm để chạy thật (không chỉ demo), và (C) các bước deploy theo thứ tự.

Trạng thái hiện tại: hệ thống chạy được ở mức **demo** (`docker compose up` → seed data giả → dashboard http://localhost:5000). Chưa chạy được ở mức **production** vì các lý do nêu ở Mục B.

---

## A. Luồng nối code end-to-end

```
                 ┌─────────────────── NGUỒN TRIGGER ───────────────────┐
  TWO/TWFA  ──►  POST /api/alerts          (cảnh báo thẻ gian lận)
  CSV/cron  ──►  triggers/pull_job.py      (nhắc nợ / sao kê đến hạn)
                 └──────────────────────────┬──────────────────────────┘
                                            ▼
                        callback/  (rule engine, thuần hàm)
                 ingest_alert → compute_urgency → decide → schedule
                                            │  ghi DB (Postgres)
                                            ▼
                 ┌──────────────── WORKER (vòng lặp) ───────────────┐
                 │ scheduler.Scheduler.run_forever()                │
                 │   • lấy schedule tới hạn                         │
                 │   • pre_dial_check (guard, cửa sổ giờ, cap ĐTV)  │
                 │   • XẾP ƯU TIÊN gọi ai trước (model priority_rf) │
                 │   • gọi StreamingDialer                          │
                 └───────────────────────┬──────────────────────────┘
                                         ▼
        dialer/streaming_dialer.py  ──────┐ 2 điểm nối, khóa theo call_id
            (1) POST ngữ cảnh ───────────►│  AGENT (pipeline hội thoại của Hiếu)
            (2) đọc call_outcomes ◄───────┤  STT → agent → TTS → FreeSWITCH
                                         │  agent POST kết quả về
                                         ▼  /internal/calls/{id}/outcome
                        decide(outcome) → cập nhật case → outbox
                   (PUSH_IPAY / ZNS / DTV_HANDOFF / CASE_FINAL)
```

### Các điểm nối đã có sẵn trong code
| Điểm nối | File | Trạng thái |
|---|---|---|
| Nhận cảnh báo thẻ | `app.py` `POST /api/alerts` | ✅ xong |
| Pull nhắc nợ/sao kê | `triggers/pull_job.py` | ✅ xong (đọc CSV) |
| Rule engine | `callback/` (decide, urgency, merge) | ✅ xong + test |
| Vòng lặp worker | `scheduler.py` `run_forever()` | ⚠️ có hàm, **chưa có entrypoint chạy** |
| Bấm số + nhận kết quả | `dialer/streaming_dialer.py` | ✅ orchestration xong (ESL cần server thật) |
| Nhận kết quả từ agent | `app.py` `POST /internal/calls/<id>/outcome` | ✅ xong |
| Xếp ưu tiên bằng AI | `app.py` `/api/priority`, `models/priority_rf.pkl` | ⚠️ mới có dạng **1 ca/lần qua web**, chưa nối vào worker |

---

## B. Những phần CÒN THIẾU phải thêm (chặn deploy thật)

### B1. 🔴 `requirements.txt` thiếu thư viện ML → image crash
`app.py` `import numpy` ở đầu file, nhưng `requirements.txt` **không có** numpy. Image Docker hiện tại sẽ **lỗi ngay khi khởi động `app.py`**.

**Cách làm:** tách rõ deps runtime vs training.
```text
# requirements.txt  (runtime — image sản phẩm)
PyYAML>=6.0
psycopg[binary]>=3.1
Flask>=3.0
openai>=1.0
numpy>=1.26            # app.py cần để infer
scikit-learn>=1.4      # load priority_rf.pkl (RandomForest)
greenlet; gevent>=24.0 # chỉ worker gọi ESL thật mới cần
```
```text
# requirements-train.txt  (chỉ khi train lại model, KHÔNG vào image sản phẩm)
-r requirements.txt
pandas>=2.0
xgboost>=2.0
openpyxl>=3.1          # đọc Excel ticket
```
> Lưu ý phiên bản scikit-learn khi **load** `.pkl` nên khớp phiên bản lúc **train**, nếu không có thể cảnh báo/lỗi unpickle. Ghi rõ version đã train vào `models/priority_info.json`.

### B2. 🔴 Chưa có entrypoint chạy worker + chưa có service worker trong compose
`scheduler.run_forever()` tồn tại nhưng không ai gọi. Cần thêm `worker.py`:
```python
# worker.py — vòng lặp gọi điện, chạy ở process riêng với app.py
import os
from db import connect
from callback.config import load_config
from scheduler import Scheduler
from dialer.streaming_dialer import make_streaming_dialer
from db.service import CallbackService

def main():
    conn = connect(os.environ["CALLBACK_DB_URL"])
    svc = CallbackService(conn, load_config())
    dialer = make_streaming_dialer(svc)       # ESL + outcome store + context sink
    Scheduler(svc, dialer).run_forever()

if __name__ == "__main__":
    main()
```
Thêm service vào `docker-compose.yml`:
```yaml
  worker:
    build: .
    command: ["python", "worker.py"]
    environment:
      CALLBACK_DB_URL: postgresql://postgres:cb@127.0.0.1:5432/callback
      AGENT_CONTEXT_URL: ${AGENT_CONTEXT_URL}   # URL pipeline của Hiếu
    network_mode: host
    depends_on:
      postgres: { condition: service_healthy }
```
Và **sửa `CMD` của app** để không seed ở prod (xem B4).

### B3. 🟠 Nối model ưu tiên vào worker (hiện chỉ có web form)
Hiện `/api/priority` chấm **1 ca/lần**. Để worker "gọi ai trước" cần một hàm **xếp hạng cả danh sách** schedule tới hạn:
```python
# dùng trong Scheduler.tick(): sắp xếp các schedule theo xác suất nghe máy giảm dần
scored = sorted(due, key=lambda s: priority_score(s), reverse=True)
```
`priority_score` tái dùng đúng logic ở `/api/priority` (8 feature, cùng thứ tự). → tách logic feature ra một hàm chung để web và worker dùng chung, tránh lệch.

### B4. 🟠 Tách dev (seed) khỏi prod (migration thật)
`Dockerfile` đang `CMD python seed_demo.py && python app.py` — **seed data giả mỗi lần khởi động**, không được phép ở prod.
- Prod `app` CMD: chỉ `python app.py`.
- Áp schema bằng migration một lần: `psql < db/schema_postgres.sql` (hoặc entrypoint init của Postgres), **không** seed.
- Giữ `seed_demo.py` cho môi trường demo/staging qua một compose override riêng (`docker-compose.demo.yml`).

### B5. 🟠 Outbox senders (gửi ra ngoài thật)
Rule engine ghi sự kiện vào bảng `outbox` (PUSH_IPAY / ZNS / DTV_HANDOFF / CASE_FINAL) nhưng **chưa có bộ gửi thật**. Cần worker nhỏ đọc outbox → gọi API iPay / ZNS gateway / đẩy ĐTV. Mỗi sự kiện gửi xong đánh dấu `sent`, lỗi thì retry (pattern outbox đã sẵn, chỉ thiếu phần "tay" gửi đi).

---

## C. Thứ tự deploy chuẩn

### Giai đoạn 0 — Chuẩn bị (local)
1. Sửa `requirements.txt` + tạo `requirements-train.txt` (B1).
2. Thêm `worker.py` (B2).
3. `python -m unittest discover -s tests -t .` → phải xanh toàn bộ (148 test).

### Giai đoạn 1 — Cấu hình & bí mật (không hardcode)
Đưa ra biến môi trường, **không commit secrets**:
| Biến | Dùng cho |
|---|---|
| `CALLBACK_DB_URL` | kết nối Postgres |
| `ALERT_API_KEY` | bảo vệ `POST /api/alerts` (header `X-Api-Key`) |
| `AGENT_CONTEXT_URL` | URL pipeline hội thoại của Hiếu |
| `OPENAI_API_KEY` | chỉ khi dùng LLM thật |
| `ESL_HOST/PORT/PASSWORD` | FreeSWITCH (worker) |

### Giai đoạn 2 — Hạ tầng
4. **Postgres** chạy riêng (managed hoặc container có volume bền), áp `db/schema_postgres.sql` một lần.
5. **Mạng:** `network_mode: host` chỉ hợp Linux/Codespaces. Trên Docker Desktop hoặc prod thật → bỏ host network, dùng service name + mạng bridge, sửa `CALLBACK_DB_URL` trỏ `postgres:5432`.
6. **Vùng DMZ vs Private (phối hợp Hiếu):**
   - DMZ (voice-dmz): FreeSWITCH, media adapter — tiếp xúc mạng viễn thông.
   - Private (voice-private): rule engine + worker + DB — không lộ ra ngoài.
   - Nối 2 vùng qua Tailscale/VPN; chỉ mở đúng cổng điểm nối (1) và (2).

### Giai đoạn 3 — Chạy dịch vụ
7. 3 process tách biệt:
   - `app` (Flask dashboard + API nhận trigger/outcome) — sau reverse proxy, bật HTTPS.
   - `worker` (vòng gọi điện + xếp ưu tiên).
   - `outbox-sender` (B5) — có thể gộp vào worker giai đoạn đầu.
8. Mỗi service có healthcheck + restart policy; app sau nginx/traefik.

### Giai đoạn 4 — Vận hành model
9. **Retrain định kỳ:** cron chạy `python -I train_priority.py --data <tickets mới>` → sinh `.pkl` mới → so F1 với bản cũ → chỉ thay nếu tốt hơn (giữ model cũ để rollback).
10. **Chống leakage khi retrain** (xem phần đã bàn): chia theo thời gian, `TimeSeriesSplit`, assert kiểm tra, rà feature biết-sau-cuộc-gọi.

### Giai đoạn 5 — Quan sát & an toàn
11. Log có `call_id` xuyên suốt để truy vết 1 cuộc gọi qua mọi service.
12. Dashboard đã soi được case/outbox/schedule — giữ làm công cụ vận hành.
13. Lưới an toàn của dialer (chốt theo cái tới trước: outcome / khách cúp / timeout) đảm bảo **không case nào treo** kể cả khi pipeline Hiếu lỗi.

---

## D. Checklist ngắn (dán vào PR/báo cáo)

- [ ] `requirements.txt` đủ numpy + scikit-learn (B1)
- [ ] `worker.py` + service `worker` trong compose (B2)
- [ ] Hàm xếp hạng priority dùng chung web/worker (B3)
- [ ] Prod bỏ `seed_demo.py` khỏi CMD, áp schema bằng migration (B4)
- [ ] Bộ gửi outbox (PUSH/ZNS/ĐTV) (B5)
- [ ] Secrets qua env, không commit
- [ ] Bỏ `network_mode: host` ở prod, dùng bridge + service name
- [ ] HTTPS cho app, 2 điểm nối DMZ↔private khóa cổng
- [ ] Cron retrain + quy trình chống leakage
- [ ] Test suite xanh trước mỗi lần deploy

---

## E. Cần chốt với Hiếu / mentor
1. **Ai bấm số (ESL originate)** — worker của mình, hay container FreeSWITCH của Hiếu? Quyết định này đổi phần `GreenswitchEsl`.
2. **URL thật của pipeline** (`AGENT_CONTEXT_URL`) và danh sách `label` agent trả về (khớp `AGENT_OUTCOME_MAP`).
3. **Hạ tầng prod**: managed Postgres? Kubernetes hay docker compose? Có sẵn DMZ/Tailscale chưa?
