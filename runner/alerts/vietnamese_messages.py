# -*- coding: utf-8 -*-
from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from runner.schemas.events import EventType, RunnerEvent


ALERT_TEXT_TOKENS = (
    "error",
    "failed",
    "failure",
    "fatal",
    "broken",
    "degraded",
    "rejected",
    "timeout",
    "exception",
    "unavailable",
    "unreachable",
    "exhausted",
    "restart_budget",
    "recovery_budget",
    "backend_state",
    "store_candle",
    "candle_skipped",
    "http_502",
    "502 bad gateway",
    "worker_process_missing",
    "worker missing",
    "process missing",
    "gsalgo exited",
    "mt5_terminal_not_running",
    "terminal64.exe missing",
    "missing_terminal",
    "active_job_missing",
    "active_job_missing_for_target",
    "identity_mismatch",
    "account_identity_mismatch",
    "deployment_identity_mismatch",
    "ea_bridge_heartbeat_stale",
    "ea_bridge_heartbeat_missing",
    "ea_bridge_unavailable",
    "duplicate_account",
    "duplicate active",
    "duplicate deployment",
    "orphan",
    "ipc",
    "-10003",
    "-10005",
    "-10001",
)

SECRET_FIELD_NAMES = frozenset(
    {
        "password",
        "account_password",
        "token",
        "bot_token",
        "api_key",
        "backend_api_key",
        "authorization",
        "credential_ref",
        "telegram_id",
        "chat_id",
    }
)

_SECRET_PAIR_RE = re.compile(
    r"(?i)\b(password|token|api[_-]?key|authorization|chat_id|telegram_id)\s*[:=]\s*[^,\s}\]]+"
)


@dataclass(frozen=True)
class AlertCopy:
    title: str
    summary: str
    action: str
    severity: str = "Cao"


def contains_alert_text(*parts: Any) -> bool:
    text = _joined_text(*parts).lower()
    return any(token in text for token in ALERT_TEXT_TOKENS)


def should_alert_log_record(record: logging.LogRecord) -> bool:
    level_no = int(getattr(record, "levelno", 0) or 0)
    if level_no >= logging.ERROR:
        return True
    return contains_alert_text(
        getattr(record, "levelname", ""),
        getattr(record, "name", ""),
        getattr(record, "component", ""),
        record.getMessage(),
    )


def render_event_alert(event: RunnerEvent, *, source: str = "runner_event", runner_id: str = "") -> str:
    payload = dict(event.payload or {})
    event_type = _event_type_value(event.event_type)
    combined = _joined_text(
        event_type,
        event.state,
        event.status,
        event.reason,
        event.error,
        event.message,
        payload,
    )
    copy = _classify(combined, event_type=event_type)
    detail = _first_non_empty(
        event.reason,
        event.error,
        event.status,
        _find_first_key(
            payload,
            (
                "reason",
                "error",
                "last_error",
                "mt5_liveness_reason",
                "mt5_last_recovery_error",
                "status",
            ),
        ),
    )
    return _build_message(
        copy,
        source=_source_label(source),
        account_id=event.account_id,
        deployment_id=event.deployment_id,
        slot_id=event.slot_id,
        runner_id=event.runner_id or runner_id,
        detail=detail,
    )


def render_backend_delivery_failure_alert(event: RunnerEvent, error: Any, *, runner_id: str = "") -> str:
    copy = AlertCopy(
        title="Lỗi gửi trạng thái lên backend",
        summary="Windows runner không gửi được trạng thái bot về backend.",
        action="Kiểm tra backend/API key/mạng VPS; nếu còn lặp lại thì tạm chưa go-live.",
        severity="Cao",
    )
    return _build_message(
        copy,
        source="Gửi trạng thái lên backend",
        account_id=event.account_id,
        deployment_id=event.deployment_id,
        slot_id=event.slot_id,
        runner_id=event.runner_id or runner_id,
        detail=error,
    )


def render_log_record_alert(
    record: logging.LogRecord,
    *,
    source: str = "central_error_log",
    runner_id: str = "",
) -> str:
    message = record.getMessage()
    combined = _joined_text(
        getattr(record, "levelname", ""),
        getattr(record, "name", ""),
        getattr(record, "component", ""),
        message,
    )
    copy = _classify(combined, event_type="")
    account_id = _first_non_empty(getattr(record, "account_login", ""), getattr(record, "profile_id", ""))
    return _build_message(
        copy,
        source=_source_label(source),
        account_id=account_id,
        deployment_id=getattr(record, "deployment_id", ""),
        slot_id=getattr(record, "slot_id", ""),
        runner_id=runner_id,
        detail=message,
    )


def _classify(text: str, *, event_type: str = "") -> AlertCopy:
    lowered = str(text or "").lower()
    event = str(event_type or "").upper()

    if _has_any(lowered, ("duplicate_account", "duplicate active", "duplicate deployment", "orphan")):
        return AlertCopy(
            title="Có nguy cơ bot chạy trùng",
            summary="Phát hiện dấu hiệu nhiều phiên bot cùng account.",
            action="Giữ lại 1 phiên đúng nhất, dừng phiên cũ rồi kiểm tra deployment trên backend.",
            severity="Rất cao",
        )
    if _has_any(lowered, ("backend_state", "store_candle", "candle_skipped", "502 bad gateway", "http_502")):
        return AlertCopy(
            title="Backend lưu trạng thái đang lỗi",
            summary="Bot vẫn có thể chạy, nhưng candle/trạng thái chưa lưu được lên backend.",
            action="Kiểm tra endpoint bot-state và nginx/backend trước khi giao dịch live.",
            severity="Cao",
        )
    if _has_any(lowered, ("recovery_budget_exhausted", "restart_budget", "watchdog_restart_budget_exhausted")):
        return AlertCopy(
            title="Tự khôi phục đã thất bại",
            summary="Runner đã thử tự sửa nhiều lần nhưng chưa đưa bot về trạng thái ổn.",
            action="Kiểm tra worker/MT5 rồi restart có kiểm soát; tránh start thêm phiên mới.",
            severity="Rất cao",
        )
    if _has_any(lowered, ("worker_process_missing", "worker missing", "process missing", "gsalgo exited")):
        return AlertCopy(
            title="Worker bot đã dừng",
            summary="Tiến trình bot không còn chạy hoặc đã thoát bất thường.",
            action="Kiểm tra slot hiện tại; nếu không tự khôi phục thì STOP/START lại một lần.",
            severity="Cao",
        )
    if _has_any(lowered, ("ea_bridge_heartbeat_stale", "ea_bridge_heartbeat_missing", "ea_bridge_unavailable")):
        return AlertCopy(
            title="EA Bridge khong con san sang",
            summary="MT5 con chay nhung EA Bridge khong cap nhat heartbeat hoac khong san sang nhan lenh.",
            action="De runner tu recovery slot; neu lap lai, kiem tra EA da gan chart va AutoTrading dang bat.",
            severity="Cao",
        )
    if _has_any(lowered, ("mt5_terminal_not_running", "terminal64.exe missing", "missing_terminal")):
        return AlertCopy(
            title="MT5 không còn sẵn sàng",
            summary="Terminal MT5 bị tắt hoặc thiếu file cần thiết.",
            action="Kiểm tra MT5 trên VPS, slot tương ứng và quyền chạy terminal.",
            severity="Cao",
        )
    if _has_any(lowered, ("active_job_missing", "active_job_missing_for_target", "identity_mismatch")):
        return AlertCopy(
            title="Sai hoặc mất phiên bot",
            summary="Runner thấy thông tin account/deployment không khớp với tiến trình đang chạy.",
            action="Kiểm tra active job và chỉ giữ đúng một deployment cho account này.",
            severity="Rất cao",
        )
    if event == EventType.COMMAND_REJECTED.value or "command_rejected" in lowered:
        return AlertCopy(
            title="Lệnh điều khiển bị từ chối",
            summary="Runner không nhận lệnh từ backend vì trạng thái hiện tại chưa hợp lệ.",
            action="Kiểm tra account, deployment, slot và gửi lại lệnh sau khi trạng thái ổn.",
            severity="Cao",
        )
    if event == EventType.ORDER_REJECTED.value or "order_rejected" in lowered:
        return AlertCopy(
            title="Lệnh trade bị từ chối",
            summary="MT5 hoặc lớp risk không chấp nhận lệnh giao dịch.",
            action="Kiểm tra margin, volume, spread, SL/TP và trạng thái thị trường.",
            severity="Cao",
        )
    if _has_any(lowered, ("login", "auth", "authorization", "401", "403")):
        return AlertCopy(
            title="Lỗi đăng nhập hoặc quyền truy cập",
            summary="Tài khoản/khóa truy cập không được chấp nhận.",
            action="Kiểm tra tài khoản MT5, server, mật khẩu và API key backend.",
            severity="Cao",
        )
    if _has_any(lowered, ("timeout", "unreachable", "unavailable", "connection")):
        return AlertCopy(
            title="Mất kết nối hoặc quá thời gian chờ",
            summary="Một dịch vụ cần thiết phản hồi chậm hoặc không kết nối được.",
            action="Kiểm tra mạng VPS, Redis/backend và trạng thái MT5.",
            severity="Cao",
        )
    if _has_any(lowered, ("ipc", "-10003", "-10005", "-10001")):
        return AlertCopy(
            title="Kết nối MT5 bị lỗi",
            summary="Python runner không nói chuyện được ổn định với MT5.",
            action="Kiểm tra terminal, account đang đăng nhập và thử recovery slot.",
            severity="Cao",
        )
    if event == EventType.SLOT_BROKEN.value:
        return AlertCopy(
            title="Slot bị lỗi nặng",
            summary="Slot không còn đủ an toàn để chạy bot.",
            action="Kiểm tra MT5/worker của slot rồi rebuild hoặc chuyển account sang slot sạch.",
            severity="Rất cao",
        )
    if event == EventType.SLOT_DEGRADED.value:
        return AlertCopy(
            title="Slot đang không ổn định",
            summary="Slot còn chạy nhưng đã có dấu hiệu lỗi.",
            action="Theo dõi recovery; nếu lỗi lặp lại thì restart slot có kiểm soát.",
            severity="Cao",
        )
    return AlertCopy(
        title="Bot cần kiểm tra",
        summary="Runner báo lỗi trong quá trình vận hành.",
        action="Mở log gần thời điểm này và kiểm tra account/deployment liên quan.",
        severity="Cao",
    )


def _build_message(
    copy: AlertCopy,
    *,
    source: str = "",
    account_id: Any = "",
    deployment_id: Any = "",
    slot_id: Any = "",
    runner_id: Any = "",
    detail: Any = "",
) -> str:
    lines = [
        f"<b>{_escape(copy.title)}</b>",
        f"Mức: {_escape(copy.severity)}",
        f"Lỗi: {_escape(copy.summary)}",
    ]
    account_line = _join_parts(("Tài khoản", account_id), ("Phiên", deployment_id))
    if account_line:
        lines.append(account_line)
    runtime_line = _join_parts(("Slot", slot_id), ("VPS", runner_id))
    if runtime_line:
        lines.append(runtime_line)
    if source:
        lines.append(f"Nơi báo: {_escape(source)}")
    cleaned_detail = _clean_detail(detail)
    if cleaned_detail:
        lines.append(f"Mã: {_escape(cleaned_detail)}")
    if copy.action:
        lines.append(f"Nên làm: {_escape(copy.action)}")
    return "\n".join(lines)


def _source_label(source: str) -> str:
    raw = str(source or "").strip()
    mapping = {
        "runner_event": "Windows runner",
        "redis_event_publisher": "Gửi event qua Redis",
        "backend_event_delivery": "Gửi trạng thái lên backend",
        "central_error_log": "Log Windows runner",
        "watchdog": "Watchdog runner",
    }
    return mapping.get(raw, raw.replace("_", " ") if raw else "Windows runner")


def _joined_text(*parts: Any) -> str:
    result: list[str] = []
    for part in parts:
        if part is None:
            continue
        if isinstance(part, (dict, list, tuple)):
            safe = _scrub(part)
            try:
                result.append(json.dumps(safe, ensure_ascii=False, sort_keys=True, default=str))
            except Exception:
                result.append(str(safe))
        else:
            result.append(str(part))
    return " ".join(item for item in result if item)


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in SECRET_FIELD_NAMES:
                continue
            cleaned[str(key)] = _scrub(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    if isinstance(value, str):
        return _SECRET_PAIR_RE.sub(lambda match: f"{match.group(1)}=<ẩn>", value)
    return value


def _find_first_key(value: Any, names: tuple[str, ...]) -> str:
    wanted = {name.lower() for name in names}
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in wanted:
                text = _clean_detail(item)
                if text:
                    return text
        for item in value.values():
            found = _find_first_key(item, names)
            if found:
                return found
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _find_first_key(item, names)
            if found:
                return found
    return ""


def _clean_detail(value: Any, *, limit: int = 180) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        value = _joined_text(value)
    text = str(_scrub(str(value))).strip()
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text)
    if len(text) > limit:
        return text[: max(0, limit - 3)] + "..."
    return text


def _join_parts(*pairs: tuple[str, Any]) -> str:
    chunks: list[str] = []
    for label, value in pairs:
        text = _clean_detail(value, limit=80)
        if text and text != "-":
            chunks.append(f"{label}: {_escape(text)}")
    return " | ".join(chunks)


def _first_non_empty(*values: Any) -> str:
    for value in values:
        text = _clean_detail(value)
        if text and text != "-":
            return text
    return ""


def _has_any(text: str, tokens: tuple[str, ...]) -> bool:
    return any(token in text for token in tokens)


def _event_type_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip()


def _escape(value: Any) -> str:
    return html.escape(str(value or ""), quote=False)
