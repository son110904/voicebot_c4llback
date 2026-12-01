"""StreamingDialer — Controller cho mô hình pipeline streaming (nhận kết quả hội thoại).

Hội thoại nằm trong pipeline của bên gọi (FreeSWITCH -> STT -> agent -> TTS); Controller lo:

    1. Điểm bàn giao 1 — originate: sinh call_id, POST ngữ cảnh sang agent, quay số (qua EslClient inject).
    2. Vòng đời cuộc gọi: chờ kết quả, cúp máy.
    3. Điểm bàn giao 2 — nhận kết quả: agent POST về Flask -> ghi call_outcomes -> dialer đọc ra.

Lưới an toàn (vì không chắc agent luôn gọi ngược): dialer chốt theo cái nào tới trước -
kết quả agent POST, sự kiện hangup từ ESL, hay hết call_timeout - nên case không bao giờ kẹt.

Toàn bộ là hàm thuần, test được không cần DB/mạng: phần chạm hệ thống (ESL, DB, HTTP) tách sau
protocol (EslClient/OutcomeStore/ContextSink) để inject fake khi test.

Lưu ý: luồng gọi THẬT hiện tại đi qua API HTTP /calls của bên voicebot (xem trigger_voicebot.py),
nên module này giữ phần orchestration nhận-kết-quả; không còn bản ESL thật (greenswitch) đi kèm.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Protocol

from callback.models import Outcome
from db.service import LlmLabel
from scheduler import DialResult, new_call_id

log = logging.getLogger("streaming_dialer")


# ---------------------------------------------------------------- map nhãn agent -> Outcome

# Nhãn agent trả về -> Outcome rule engine hiểu. Nhãn lạ / rỗng -> UNCLEAR (an toàn, ra ĐTV).
# Đổi tên nhãn thì chỉ sửa bảng này, rule engine và DB không đụng tới.
AGENT_OUTCOME_MAP = {
    "verified_confirmed": Outcome.VERIFIED_CONFIRMED,
    "verified_denied": Outcome.VERIFIED_DENIED,
    "wrong_number": Outcome.WRONG_NUMBER,
    "relative_answered": Outcome.RELATIVE_ANSWERED,
    "callback": Outcome.CALLBACK_REQUESTED,
    "callback_requested": Outcome.CALLBACK_REQUESTED,
    "verify_failed": Outcome.VERIFY_FAILED,
    "angry": Outcome.ANGRY,
    "do_not_call": Outcome.DO_NOT_CALL,
    "other_number_requested": Outcome.OTHER_NUMBER_REQUESTED,
    "scam_suspected_hangup": Outcome.SCAM_SUSPECTED_HANGUP,
    "need_human": Outcome.NEED_HUMAN,
    "customer_unsure": Outcome.CUSTOMER_UNSURE,
    "transferred": Outcome.TRANSFERRED,
}


def map_label(label: str | None) -> Outcome:
    if not label:
        return Outcome.UNCLEAR
    return AGENT_OUTCOME_MAP.get(str(label).strip().lower(), Outcome.UNCLEAR)


# ---------------------------------------------------------------- config + kiểu trả về

@dataclass(frozen=True)
class StreamingDialerConfig:
    call_timeout: int = 300          # tối đa một cuộc kể cả hội thoại
    poll_interval_s: float = 0.5     # nhịp đọc call_outcomes + kiểm tra hangup
    hangup_grace_s: float = 3.0      # KH cúp trước -> chờ thêm chừng này cho outcome POST muộn


@dataclass(frozen=True)
class OriginateResult:
    answered: bool
    uuid: str | None = None
    status: str = "Failed"           # khi answered=False: No Answer / Busy / Failed
    sip_code: int | None = None


# ---------------------------------------------------------------- protocol cho phần chạm hệ thống

class EslClient(Protocol):
    def originate(self, call_id: str, phone: str, cfg: StreamingDialerConfig) -> OriginateResult: ...
    def is_hungup(self, uuid: str) -> tuple[bool, float | None, int | None]: ...  # hungup?, billsec, sip_code
    def kill(self, uuid: str) -> None: ...


class OutcomeStore(Protocol):
    def read(self, call_id: str) -> dict | None: ...


class ContextSink(Protocol):
    def register(self, call_id: str, context: dict) -> None: ...


# ---------------------------------------------------------------- orchestration (hàm thuần, test được)

class StreamingDialer:
    """Dùng trong scheduler.Scheduler(dialer=StreamingDialer(...)). Thỏa protocol Dialer."""

    def __init__(self, cfg: StreamingDialerConfig, esl: EslClient, outcome_store: OutcomeStore,
                 context_sink: ContextSink, context_provider: Callable[[str], dict],
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.cfg = cfg
        self.esl = esl
        self.outcome_store = outcome_store
        self.context_sink = context_sink
        self.context_provider = context_provider
        self._now = clock
        self._sleep = sleep

    def __call__(self, call, decision) -> DialResult:
        call_id = new_call_id()
        phone = decision.target_phone or call.phone

        # Điểm bàn giao 1: đăng ký ngữ cảnh với agent (lỗi thì vẫn gọi; agent có thể hỏi lại / fallback)
        try:
            ctx = dict(self.context_provider(call.case_id))
        except Exception:
            log.exception("Lấy ngữ cảnh lỗi case=%s", call.case_id)
            ctx = {"case_id": call.case_id}
        ctx["call_id"] = call_id
        try:
            self.context_sink.register(call_id, ctx)
        except Exception:
            log.exception("POST ngữ cảnh lỗi call_id=%s -> vẫn originate", call_id)

        res = self.esl.originate(call_id, phone, self.cfg)
        if not res.answered:
            # Không nghe / bận / lỗi: không tốn pipeline, map thẳng
            return DialResult(call_id, res.status, sip_code=res.sip_code)

        return self._wait_result(call_id, res.uuid)

    def _wait_result(self, call_id: str, uuid: str) -> DialResult:
        deadline = self._now() + self.cfg.call_timeout
        while self._now() < deadline:
            row = self.outcome_store.read(call_id)
            if row is not None:                          # agent đã báo kết quả
                self._safe_kill(uuid)                    # Controller cúp máy (câu 3)
                return self._from_outcome(call_id, row)

            hung, billsec, _sip = self.esl.is_hungup(uuid)
            if hung:                                     # KH tự cúp trước khi agent báo
                row = self._await_grace(call_id)         # chờ outcome POST muộn vài giây
                if row is not None:
                    return self._from_outcome(call_id, row)
                return self._lost(call_id, billsec)

            self._sleep(self.cfg.poll_interval_s)

        self._safe_kill(uuid)
        log.warning("call_timeout call_id=%s -> system_error", call_id)
        return DialResult(call_id, "Failed")             # không có mã SIP -> system_error (không tính lượt)

    def _await_grace(self, call_id: str) -> dict | None:
        end = self._now() + self.cfg.hangup_grace_s
        while self._now() < end:
            row = self.outcome_store.read(call_id)
            if row is not None:
                return row
            self._sleep(self.cfg.poll_interval_s)
        return self.outcome_store.read(call_id)

    def _from_outcome(self, call_id: str, row: dict) -> DialResult:
        status = str(row.get("status", "completed")).lower()
        pbx = {"completed": "Completed", "incomplete": "Incomplete",
               "transferred": "Transferred"}.get(status, "Completed")
        llm = LlmLabel(
            label=map_label(row.get("label")),
            confidence=_as_float(row.get("confidence")),
            callback_at=_parse_dt(row.get("callback_at")),
            model="agent", prompt_version=row.get("prompt_version"),
            raw_output=json.dumps(row, ensure_ascii=False),
        )
        return DialResult(call_id, pbx, answered_seconds=_as_float(row.get("answered_seconds"), None),
                          verified=bool(row.get("verified")), llm=llm)

    def _lost(self, call_id: str, billsec: float | None) -> DialResult:
        """KH cúp trước, agent chưa báo gì. Trả 'Completed' không kèm nhãn -> rule engine map:
        <5 giây = short_hangup (gọi lại + ZNS), còn lại = unclear -> ĐTV nghe lại ghi âm.
        Không đoán là đã xong, vì có thể hội thoại dở dang."""
        log.info("Mất kết quả call_id=%s (KH cúp trước, agent chưa báo), billsec=%s", call_id, billsec)
        return DialResult(call_id, "Completed", answered_seconds=billsec)

    def _safe_kill(self, uuid: str) -> None:
        try:
            self.esl.kill(uuid)
        except Exception:
            log.exception("uuid_kill lỗi uuid=%s", uuid)


def _as_float(v, default: float = 0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _parse_dt(v) -> datetime | None:
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.utcoffset() is not None else None


# ---------------------------------------------------------------- phần chạm hệ thống thật

class DbOutcomeStore:
    """Đọc call_outcomes. Phải dùng CONNECTION RIÊNG (không chung với svc), và commit sau mỗi lần đọc
    để kết thúc transaction -> lần đọc sau mới thấy row Flask (tiến trình khác) vừa commit."""

    def __init__(self, conn):
        self.conn = conn

    def read(self, call_id: str) -> dict | None:
        from db import repo
        try:
            return repo.read_call_outcome(self.conn, call_id)
        finally:
            self.conn.commit()


class HttpContextSink:
    """POST ngữ cảnh sang agent: POST <base>/<call_id>/context."""

    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")

    def register(self, call_id: str, context: dict) -> None:
        import urllib.request
        if not self.base:
            log.warning("agent_context_url trống -> bỏ qua POST ngữ cảnh call_id=%s", call_id)
            return
        body = json.dumps(context, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{self.base}/{call_id}/context", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
