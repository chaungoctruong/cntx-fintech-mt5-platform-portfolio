#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Production JSON log query/follow tool.

Reads JSON Lines log files emitted by ``runner/app/shared/logger.py`` and
outputs filtered records. Designed for incident response: filter by trace_id,
command_id, slot_id, level, phase, time range; follow live tail; or correlate
across multiple log files.

Usage examples (PowerShell):

  # Show every line tied to a single command across all logs, sorted by ts
  python tools/log_query.py --trace-id 01HSXY... --pretty

  # Follow live errors from any logger
  python tools/log_query.py --level ERROR --follow

  # All logs for a slot in the last 30 minutes
  python tools/log_query.py --slot-id slot_03 --since 30m --pretty

  # All MT5 IPC failures today
  python tools/log_query.py --logger runner.mt5_adapter.file_bridge --level WARNING --since 24h

  # Correlate across files: anything matching account_login=5205028, last 5 min
  python tools/log_query.py --account 5205028 --since 5m --pretty

Filters are AND-combined. Output is JSON Lines by default (pipe into jq), or
``--pretty`` for human-readable. ``--follow`` watches all matching files for
new lines.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIRS: tuple[Path, ...] = (
    REPO_ROOT / "runner" / "logs",
)


def _parse_since(value: str) -> datetime | None:
    """Accept formats: '5m', '2h', '1d', '2026-05-10T03:00:00Z'."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.fullmatch(r"(\d+)\s*([smhd])", text, flags=re.IGNORECASE)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        delta_seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit] * amount
        return datetime.now(timezone.utc) - timedelta(seconds=delta_seconds)
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        raise SystemExit(f"--since: cannot parse {value!r}; use '5m'/'2h'/'1d' or ISO8601")


def _parse_record_ts(record: dict[str, Any]) -> datetime | None:
    raw = record.get("ts")
    if not isinstance(raw, str):
        return None
    text = raw
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _matches(
    record: dict[str, Any],
    *,
    trace_id: str | None,
    command_id: str | None,
    request_id: str | None,
    event_id: str | None,
    slot_id: str | None,
    account: str | None,
    level_set: set[str] | None,
    phase_re: re.Pattern[str] | None,
    logger_re: re.Pattern[str] | None,
    message_re: re.Pattern[str] | None,
    component: str | None,
    since: datetime | None,
    until: datetime | None,
) -> bool:
    extra = record.get("extra") if isinstance(record.get("extra"), dict) else {}

    def _equal(field: str, expected: str | None) -> bool:
        if expected is None:
            return True
        actual = str(record.get(field) or extra.get(field) or "").strip()
        return actual == expected

    if not _equal("trace_id", trace_id):
        return False
    if not _equal("command_id", command_id):
        return False
    if not _equal("request_id", request_id):
        return False
    if not _equal("event_id", event_id):
        return False
    if not _equal("slot_id", slot_id):
        return False
    if not _equal("account_login", account):
        return False
    if not _equal("component", component):
        return False
    if level_set is not None:
        level = str(record.get("level") or "").upper()
        if level not in level_set:
            return False
    if phase_re is not None:
        phase_value = str(record.get("phase") or extra.get("phase") or "")
        if not phase_re.search(phase_value):
            return False
    if logger_re is not None:
        logger_value = str(record.get("logger") or "")
        if not logger_re.search(logger_value):
            return False
    if message_re is not None:
        message_value = str(record.get("message") or "")
        if not message_re.search(message_value):
            return False
    if since is not None or until is not None:
        ts = _parse_record_ts(record)
        if ts is None:
            return False
        if since is not None and ts < since:
            return False
        if until is not None and ts > until:
            return False
    return True


def _iter_log_lines(path: Path, *, start_offset: int = 0) -> Iterator[tuple[int, str]]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fp:
            if start_offset:
                fp.seek(start_offset)
            for line in fp:
                yield fp.tell(), line.rstrip("\n")
    except FileNotFoundError:
        return


def _resolve_target_files(
    log_dirs: Iterable[Path],
    *,
    component: str | None,
    include_rotated: bool,
) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for log_dir in log_dirs:
        if not log_dir.is_dir():
            continue
        for path in sorted(log_dir.rglob("*.log*")):
            if path.is_dir():
                continue
            name = path.name
            if not include_rotated and "." in name and not name.endswith(".log"):
                # Skip backup files like central_errors.log.2026-05-09 unless asked.
                continue
            if component:
                base = name.split(".log", 1)[0]
                if base != component and base != component + "_archive":
                    continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            out.append(resolved)
    return out


def _print_record(record: dict[str, Any], *, pretty: bool, source: Path | None) -> None:
    if not pretty:
        sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return
    ts = record.get("ts", "?")
    level = str(record.get("level") or "?").ljust(7)
    logger_name = record.get("logger") or "?"
    message = record.get("message") or ""
    color_open, color_close = _level_color(level.strip())
    extra = record.get("extra") if isinstance(record.get("extra"), dict) else {}

    pieces = []
    for key in ("trace_id", "command_id", "request_id"):
        value = record.get(key)
        if value:
            short = value if len(str(value)) <= 12 else str(value)[:9] + "..."
            pieces.append(f"{key.split('_')[0]}={short}")
    for key in ("account_login", "slot_id", "cmd_type"):
        value = record.get(key)
        if value:
            pieces.append(f"{key.split('_')[0]}={value}")
    extras_compact = []
    for key, value in extra.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            text = str(value)
            if len(text) > 80:
                text = text[:77] + "..."
            extras_compact.append(f"{key}={text}")
        else:
            try:
                text = json.dumps(value, ensure_ascii=False)
            except Exception:
                text = repr(value)
            if len(text) > 80:
                text = text[:77] + "..."
            extras_compact.append(f"{key}={text}")
    suffix = ""
    if pieces:
        suffix += " | " + " ".join(pieces)
    if extras_compact:
        suffix += " | " + " ".join(extras_compact)
    src = f"[{source.name}] " if source else ""
    line = f"{color_open}{ts} {level}{color_close} {src}{logger_name} | {message}{suffix}"
    print(line)
    if record.get("exc_traceback"):
        print(record["exc_traceback"])


def _level_color(level: str) -> tuple[str, str]:
    if not _stdout_is_tty():
        return "", ""
    table = {
        "DEBUG": "\033[2m",
        "INFO": "\033[36m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[1;31m",
    }
    code = table.get(level.upper(), "")
    if not code:
        return "", ""
    return code, "\033[0m"


_TTY_CACHE: bool | None = None


def _stdout_is_tty() -> bool:
    global _TTY_CACHE
    if _TTY_CACHE is None:
        try:
            _TTY_CACHE = bool(sys.stdout.isatty())
        except Exception:
            _TTY_CACHE = False
    return _TTY_CACHE


def _scan_once(
    files: list[Path],
    *,
    filter_kwargs: dict[str, Any],
    pretty: bool,
    show_source: bool,
    tail: int,
) -> list[tuple[datetime | None, dict[str, Any], Path]]:
    collected: list[tuple[datetime | None, dict[str, Any], Path]] = []
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if tail and len(lines) > tail:
            lines = lines[-tail:]
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if not _matches(record, **filter_kwargs):
                continue
            collected.append((_parse_record_ts(record), record, path))
    collected.sort(key=lambda item: (item[0] or datetime.min.replace(tzinfo=timezone.utc)))
    return collected


def _follow(
    files: list[Path],
    *,
    filter_kwargs: dict[str, Any],
    pretty: bool,
    show_source: bool,
    poll_sec: float,
) -> None:
    offsets: dict[Path, int] = {}
    for path in files:
        try:
            offsets[path] = path.stat().st_size
        except OSError:
            offsets[path] = 0
    print(f"# log_query: following {len(files)} file(s); Ctrl+C to stop", file=sys.stderr)
    try:
        while True:
            for path in list(files):
                pos = offsets.get(path, 0)
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size < pos:
                    # Rotated; reset.
                    pos = 0
                if size == pos:
                    continue
                with path.open("r", encoding="utf-8", errors="replace") as fp:
                    fp.seek(pos)
                    for line in fp:
                        line = line.rstrip("\n").strip()
                        if not line:
                            continue
                        try:
                            record = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(record, dict):
                            continue
                        if not _matches(record, **filter_kwargs):
                            continue
                        _print_record(record, pretty=pretty, source=path if show_source else None)
                    offsets[path] = fp.tell()
            time.sleep(poll_sec)
    except KeyboardInterrupt:
        return


def _build_argparser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--log-dir", action="append", default=[], help="extra log dir to scan (can repeat)")
    p.add_argument("--component", default=None, help="restrict to a single component (matches <component>.log)")
    p.add_argument("--include-rotated", action="store_true", help="also scan .log.2026-05-09 backup files")

    f = p.add_argument_group("filters (all AND-combined)")
    f.add_argument("--trace-id", default=None)
    f.add_argument("--command-id", default=None)
    f.add_argument("--request-id", default=None)
    f.add_argument("--event-id", default=None)
    f.add_argument("--slot-id", default=None)
    f.add_argument("--account", default=None, help="account_login")
    f.add_argument("--level", action="append", default=None, help="DEBUG/INFO/WARNING/ERROR/CRITICAL (repeatable)")
    f.add_argument("--phase", default=None, help="regex on phase field")
    f.add_argument("--logger", default=None, help="regex on logger name")
    f.add_argument("--message", default=None, help="regex on message field")
    f.add_argument("--since", default=None, help="'5m'/'2h'/'1d' or ISO8601")
    f.add_argument("--until", default=None, help="'5m'/'2h'/'1d' or ISO8601")

    o = p.add_argument_group("output")
    o.add_argument("--pretty", action="store_true", help="human-readable single-line output")
    o.add_argument("--show-source", action="store_true", help="prefix each line with source file name")
    o.add_argument("--tail", type=int, default=0, help="only consider last N lines per file (0 = all)")
    o.add_argument("--follow", action="store_true", help="tail -f all matching files until Ctrl+C")
    o.add_argument("--follow-poll-sec", type=float, default=0.5)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_argparser().parse_args(argv)

    log_dirs: list[Path] = list(DEFAULT_LOG_DIRS)
    log_dirs.extend(Path(d).expanduser().resolve() for d in args.log_dir)
    files = _resolve_target_files(log_dirs, component=args.component, include_rotated=args.include_rotated)
    if not files:
        print("# log_query: no log files found in " + " ".join(str(d) for d in log_dirs), file=sys.stderr)
        return 1

    level_set = {l.strip().upper() for l in (args.level or []) if l and l.strip()} or None
    try:
        phase_re = re.compile(args.phase) if args.phase else None
        logger_re = re.compile(args.logger) if args.logger else None
        message_re = re.compile(args.message) if args.message else None
    except re.error as exc:
        raise SystemExit(f"invalid regex: {exc}")

    filter_kwargs: dict[str, Any] = {
        "trace_id": args.trace_id,
        "command_id": args.command_id,
        "request_id": args.request_id,
        "event_id": args.event_id,
        "slot_id": args.slot_id,
        "account": args.account,
        "level_set": level_set,
        "phase_re": phase_re,
        "logger_re": logger_re,
        "message_re": message_re,
        "component": None,  # component is handled by filename filter, not record field
        "since": _parse_since(args.since) if args.since else None,
        "until": _parse_since(args.until) if args.until else None,
    }

    if args.follow:
        # Print existing matches first if --tail is given.
        if args.tail:
            for _, record, source in _scan_once(
                files,
                filter_kwargs=filter_kwargs,
                pretty=args.pretty,
                show_source=args.show_source,
                tail=args.tail,
            ):
                _print_record(record, pretty=args.pretty, source=source if args.show_source else None)
        _follow(
            files,
            filter_kwargs=filter_kwargs,
            pretty=args.pretty,
            show_source=args.show_source,
            poll_sec=max(0.05, float(args.follow_poll_sec)),
        )
        return 0

    matches = _scan_once(
        files,
        filter_kwargs=filter_kwargs,
        pretty=args.pretty,
        show_source=args.show_source,
        tail=args.tail,
    )
    for _, record, source in matches:
        _print_record(record, pretty=args.pretty, source=source if args.show_source else None)
    if not matches:
        print(f"# log_query: 0 matches across {len(files)} file(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
