from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


MT5_CREDENTIAL_CLEAN = "clean"
MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD = "dirty_login_without_password"
MT5_CREDENTIAL_DIRTY_CACHED_ACCOUNT_STATE = "dirty_cached_account_state"
MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS = "dirty_runtime_autologin_credentials"
MT5_CREDENTIAL_NEEDS_REVIEW = "needs_review"

DIRTY_MT5_CREDENTIAL_STATUSES = frozenset(
    {
        MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD,
        MT5_CREDENTIAL_DIRTY_CACHED_ACCOUNT_STATE,
        MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS,
    }
)


@dataclass(frozen=True)
class MT5CredentialState:
    status: str
    reason: str = ""
    source_path: str = ""
    login_masked: str = ""
    server_present: bool = False
    password_present: bool = False
    autoconnect_enabled: bool = False
    accounts_dat_count: int = 0
    servers_dat_count: int = 0

    @property
    def is_dirty(self) -> bool:
        return self.status in DIRTY_MT5_CREDENTIAL_STATUSES

    @property
    def is_clean(self) -> bool:
        return self.status == MT5_CREDENTIAL_CLEAN


def mask_login(login: object | None) -> str:
    text = str(login or "").strip()
    if not text or text == "0":
        return ""
    if len(text) <= 4:
        return "***"
    return f"{text[:2]}***{text[-2:]}"


def _read_text_auto(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16le", errors="ignore")
    sample = raw[:200]
    if sample and sample[1::2].count(0) > max(4, len(sample) // 6):
        return raw.decode("utf-16le", errors="ignore")
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def _ini_value(text: str, key: str) -> str | None:
    match = re.search(rf"(?im)^[ \t]*{re.escape(key)}[ \t]*=[ \t]*([^\r\n]*)", text or "")
    if not match:
        return None
    return match.group(1).strip()


def _coerce_login(login: str | None) -> int:
    if not login:
        return 0
    try:
        return int(str(login).strip())
    except (TypeError, ValueError):
        return 0


def _autoconnect_enabled(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _resolve_slot_dir(path: str | Path) -> Path:
    candidate = Path(path).expanduser()
    name = candidate.name.lower()
    if candidate.is_file() or candidate.suffix:
        if name == "terminal64.exe":
            return candidate.parent
        if name in {"common.ini", "config.ini", "terminal.ini"}:
            parent = candidate.parent
            if parent.name.lower() == "config":
                return parent.parent
            return parent
        return candidate.parent
    if name == "config":
        return candidate.parent
    return candidate


def _candidate_ini_paths(slot_dir: Path, original: Path) -> list[Path]:
    paths: list[Path] = []
    if original.suffix.lower() == ".ini":
        paths.append(original)
    for rel in (
        ("config", "common.ini"),
        ("config", "config.ini"),
        ("Config", "common.ini"),
        ("Config", "config.ini"),
        ("config", "terminal.ini"),
        ("Config", "terminal.ini"),
    ):
        paths.append(slot_dir.joinpath(*rel))
    seen: set[str] = set()
    unique: list[Path] = []
    for item in paths:
        try:
            key = str(item.resolve()).lower()
        except Exception:
            key = str(item).lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _count_files(slot_dir: Path, name: str) -> int:
    count = 0
    seen: set[str] = set()
    for folder in (slot_dir / "config", slot_dir / "Config"):
        try:
            path = (folder / name).resolve()
            key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            if path.is_file():
                count += 1
        except OSError:
            continue
    return count


def detect_dirty_mt5_credential_state(
    config_path_or_slot_path: str | Path,
    *,
    clean_template: bool = False,
    runtime_slot: bool = True,
) -> MT5CredentialState:
    """Detect MT5 account state that can make a slot unsafe for runtime use.

    This intentionally reports only sanitized metadata. It never returns the
    password or the full login.
    """

    original = Path(config_path_or_slot_path).expanduser()
    slot_dir = _resolve_slot_dir(original)
    accounts_dat_count = _count_files(slot_dir, "accounts.dat")
    servers_dat_count = _count_files(slot_dir, "servers.dat")
    review_state = MT5CredentialState(
        status=MT5_CREDENTIAL_NEEDS_REVIEW,
        reason="path_missing",
        source_path=str(original),
        accounts_dat_count=accounts_dat_count,
        servers_dat_count=servers_dat_count,
    )

    saw_readable_ini = False
    saw_login_state = False
    saw_malformed_server = False
    for ini_path in _candidate_ini_paths(slot_dir, original):
        if not ini_path.is_file():
            continue
        try:
            text = _read_text_auto(ini_path)
        except OSError:
            continue
        saw_readable_ini = True
        login_raw = _ini_value(text, "Login")
        password_raw = _ini_value(text, "Password")
        server_raw = _ini_value(text, "Server")
        autoconnect_raw = _ini_value(text, "AutoConnect")
        login = _coerce_login(login_raw)
        password_present = bool(str(password_raw or "").strip())
        server_present = bool(str(server_raw or "").strip())
        autoconnect = _autoconnect_enabled(autoconnect_raw)
        if server_raw and "AutoConnect" in server_raw:
            saw_malformed_server = True
        if login > 0 or password_present or server_present:
            saw_login_state = True
        if login > 0 and server_present and not password_present and autoconnect:
            return MT5CredentialState(
                status=MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD,
                reason="login_server_without_password_autoconnect",
                source_path=str(ini_path),
                login_masked=mask_login(login_raw),
                server_present=True,
                password_present=False,
                autoconnect_enabled=True,
                accounts_dat_count=accounts_dat_count,
                servers_dat_count=servers_dat_count,
            )
        if runtime_slot and login > 0 and server_present and password_present and autoconnect:
            # START_BOT must use the hydrated runtime credential, not an
            # auto-login credential cached in the MT5 slot folder. This state
            # can attach the terminal to a stale user before the worker gets a
            # chance to prove account_info.login == expected_login.
            return MT5CredentialState(
                status=MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS,
                reason="runtime_slot_contains_autologin_credentials",
                source_path=str(ini_path),
                login_masked=mask_login(login_raw),
                server_present=True,
                password_present=True,
                autoconnect_enabled=True,
                accounts_dat_count=accounts_dat_count,
                servers_dat_count=servers_dat_count,
            )
        if clean_template and login > 0:
            return MT5CredentialState(
                status=MT5_CREDENTIAL_DIRTY_CACHED_ACCOUNT_STATE,
                reason="clean_template_contains_login_state",
                source_path=str(ini_path),
                login_masked=mask_login(login_raw),
                server_present=server_present,
                password_present=password_present,
                autoconnect_enabled=autoconnect,
                accounts_dat_count=accounts_dat_count,
                servers_dat_count=servers_dat_count,
            )
        if clean_template and password_present:
            return MT5CredentialState(
                status=MT5_CREDENTIAL_DIRTY_CACHED_ACCOUNT_STATE,
                reason="clean_template_contains_password_state",
                source_path=str(ini_path),
                login_masked=mask_login(login_raw),
                server_present=server_present,
                password_present=True,
                autoconnect_enabled=autoconnect,
                accounts_dat_count=accounts_dat_count,
                servers_dat_count=servers_dat_count,
            )

    if clean_template and accounts_dat_count > 0:
        return MT5CredentialState(
            status=MT5_CREDENTIAL_NEEDS_REVIEW,
            reason="clean_template_contains_accounts_dat",
            source_path=str(slot_dir),
            accounts_dat_count=accounts_dat_count,
            servers_dat_count=servers_dat_count,
        )
    if saw_malformed_server:
        return MT5CredentialState(
            status=MT5_CREDENTIAL_NEEDS_REVIEW,
            reason="malformed_server_value",
            source_path=str(slot_dir),
            accounts_dat_count=accounts_dat_count,
            servers_dat_count=servers_dat_count,
        )
    if not saw_readable_ini:
        return review_state
    if saw_login_state and accounts_dat_count > 0 and clean_template:
        return MT5CredentialState(
            status=MT5_CREDENTIAL_NEEDS_REVIEW,
            reason="template_login_state_with_accounts_dat",
            source_path=str(slot_dir),
            accounts_dat_count=accounts_dat_count,
            servers_dat_count=servers_dat_count,
        )
    return MT5CredentialState(
        status=MT5_CREDENTIAL_CLEAN,
        source_path=str(slot_dir),
        accounts_dat_count=accounts_dat_count,
        servers_dat_count=servers_dat_count,
    )


def is_dirty_mt5_credential_state(config_path_or_slot_path: str | Path) -> bool:
    return detect_dirty_mt5_credential_state(config_path_or_slot_path).is_dirty
