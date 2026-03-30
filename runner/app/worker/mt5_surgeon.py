from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import time
import logging
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

log = logging.getLogger("Surgeon")


import threading
from typing import Callable


def _prepare_files_runtime_log(
    runtime_log: logging.Logger | None,
    phase: str,
    profile_id: str,
    slot_id: str,
    *,
    step: str = "",
    result: str = "ok",
    elapsed_ms: int | None = None,
    reason: str = "",
) -> None:
    if runtime_log is None:
        return
    parts = [
        "[RUNTIME]",
        f"phase={phase}",
        f"result={result}",
        f"profile_id={profile_id or '-'}",
        f"slot_id={slot_id or '-'}",
        f"pid={os.getpid()}",
    ]
    if step:
        parts.append(f"step={step}")
    if elapsed_ms is not None:
        parts.append(f"elapsed_ms={elapsed_ms}")
    if reason:
        parts.append(f"reason={reason}")
    runtime_log.info(" ".join(parts))


def _prepare_files_timed_block(
    runtime_log: logging.Logger | None,
    profile_id: str,
    slot_id: str,
    begin_phase: str,
    end_phase: str,
    timeout_sec: float,
    fn: Callable[[], None],
    *,
    step: str = "",
) -> None:
    t0 = time.monotonic()
    _prepare_files_runtime_log(runtime_log, begin_phase, profile_id, slot_id, step=step)
    if timeout_sec <= 0:
        try:
            fn()
        except BaseException as e:
            _prepare_files_runtime_log(
                runtime_log,
                end_phase,
                profile_id,
                slot_id,
                step=step,
                result="fail",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                reason="%s:%s" % (type(e).__name__, e),
            )
            raise
        _prepare_files_runtime_log(
            runtime_log,
            end_phase,
            profile_id,
            slot_id,
            step=step,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
        return

    err: list[BaseException | None] = [None]

    def _run() -> None:
        try:
            fn()
        except BaseException as e:
            err[0] = e

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    th.join(timeout=timeout_sec)
    elapsed = int((time.monotonic() - t0) * 1000)
    if th.is_alive():
        _prepare_files_runtime_log(
            runtime_log,
            end_phase,
            profile_id,
            slot_id,
            step=step,
            result="fail",
            elapsed_ms=elapsed,
            reason="timeout",
        )
        raise TimeoutError("%s exceeded %.1fs" % (begin_phase, timeout_sec))
    if err[0] is not None:
        _prepare_files_runtime_log(
            runtime_log,
            end_phase,
            profile_id,
            slot_id,
            step=step,
            result="fail",
            elapsed_ms=elapsed,
            reason=type(err[0]).__name__,
        )
        raise err[0]
    _prepare_files_runtime_log(
        runtime_log, end_phase, profile_id, slot_id, step=step, elapsed_ms=elapsed
    )


def _slot_dir(terminal_path: str) -> Path:
    return Path(terminal_path).resolve().parent if terminal_path else Path()


def _config_dir(terminal_path: str) -> Path:
    return _slot_dir(terminal_path) / "config"


def kill_terminal_in_slot(terminal_path: str) -> None:
    if not terminal_path:
        return

    target_path = Path(terminal_path).resolve()
    if not target_path.is_file():
        return

    target_path_str = str(target_path).lower()

    if psutil:
        for proc in psutil.process_iter(attrs=["pid", "exe"]):
            try:
                exe = proc.info.get("exe")
                if not exe:
                    continue

                if exe.lower() == target_path_str:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except psutil.TimeoutExpired:
                        proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                try:
                    pid = proc.info.get("pid")
                    if pid:
                        subprocess.run(
                            ["taskkill", "/F", "/PID", str(pid)],
                            capture_output=True,
                            timeout=2,
                        )
                except Exception:
                    pass


def kill_existing_terminal(slot_dir: str | Path) -> None:
    sp = Path(slot_dir).resolve() if slot_dir else Path()
    if sp.is_dir():
        kill_terminal_in_slot(str(sp / "terminal64.exe"))


def _clear_readonly_path(p: Path) -> None:
    try:
        os.chmod(p, stat.S_IWRITE)
    except OSError:
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x80)
            except Exception:
                pass


def _clear_slot_terminal_ini_readonly(slot_dir: Path) -> None:
    sp = Path(slot_dir).resolve()
    if not sp.is_dir():
        return
    for root, dirs, files in os.walk(sp, topdown=False):
        for name in files:
            _clear_readonly_path(Path(root) / name)
        for name in dirs:
            _clear_readonly_path(Path(root) / name)
    _clear_readonly_path(sp)


def _sync_templates(slot_dir: Path, templates_root: Path) -> None:
    if not templates_root or not templates_root.exists():
        log.warning("Templates root không tồn tại hoặc bị bỏ qua: %s", templates_root)
        return

    slot_dir = Path(slot_dir).resolve()
    _clear_slot_terminal_ini_readonly(slot_dir)

    for name in ("config", "Config"):
        ini_path = slot_dir / name / "terminal.ini"
        if ini_path.exists():
            try:
                ini_path.unlink()
            except OSError:
                pass

    for attempt in range(2):
        try:
            shutil.copytree(templates_root, slot_dir, dirs_exist_ok=True)
            log.debug("Đã đồng bộ Template từ %s sang %s", templates_root, slot_dir)
            break
        except OSError as e:
            if getattr(e, "errno", None) == 13 and attempt == 0:
                for name in ("config", "Config"):
                    cfg = slot_dir / name
                    if cfg.is_dir():
                        try:
                            shutil.rmtree(cfg)
                        except OSError:
                            pass
                _clear_slot_terminal_ini_readonly(slot_dir)
                continue
            log.error("Lỗi khi đồng bộ Template sang slot %s: %s", slot_dir.name, e)
            break
        except Exception as e:
            log.error("Lỗi khi đồng bộ Template sang slot %s: %s", slot_dir.name, e)
            break


def _cleanup_bases_dat(slot_dir: Path) -> None:
    bases = Path(slot_dir).resolve() / "bases"
    if not bases.is_dir():
        return
    for name in ("origin.dat", "news.dat"):
        f = bases / name
        try:
            if f.is_file():
                f.unlink()
                log.debug("Removed %s", f)
        except OSError as e:
            log.debug("Could not remove %s: %s", f, e)


def _clear_slot_mql5_defaults(slot_dir: Path) -> None:
    for subdir in ("Experts", "Indicators"):
        d = Path(slot_dir).resolve() / "MQL5" / subdir
        if not d.is_dir():
            continue
        for item in list(d.iterdir()):
            try:
                if item.is_file():
                    item.unlink()
                    log.debug("Removed %s", item)
                elif item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                    log.debug("Removed dir %s", item)
            except OSError as e:
                log.debug("Could not remove %s: %s", item, e)


def write_config_ini(
    terminal_path: str,
    login: int | None = None,
    password: str | None = None,
    server: str | None = None,
    traded_symbols: list[str] | None = None,
    warm_mode: bool = False,
    warm_server: str | None = None,
) -> str:
    config_dir = _config_dir(terminal_path)
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "config.ini"

    if warm_mode:
        no_park = os.getenv("NO_PARKING_MODE", "").strip().lower() in ("1", "true", "yes", "on")
        if no_park:
            # NO_PARKING_MODE: never inject parking/ghost credentials into warm template config.ini.
            login_val = 0
            pass_val = ""
            server_val = str((warm_server or os.getenv("MT5_WARM_SERVER") or server or "Exness-MT5Trial6")).strip()
            autoconnect_val = 0
        else:
            # Warm pool: never leave Login=0 + empty password (causes Login popup / wrong cached account).
            # Prefer PARKING_* so terminal auto-connects to parking account after template clone.
            park_en = os.getenv("PARKING_ACCOUNT_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
            try:
                pl = int(os.getenv("PARKING_LOGIN", "0") or 0)
            except ValueError:
                pl = 0
            pp = str(os.getenv("PARKING_PASSWORD", "") or "").strip()
            ps = str(os.getenv("PARKING_SERVER", "") or "").strip()
            if not ps:
                ps = str((warm_server or os.getenv("MT5_WARM_SERVER") or server or "Exness-MT5Trial6")).strip()
            if park_en and pl > 0 and pp:
                login_val = pl
                pass_val = pp
                server_val = ps
                autoconnect_val = 1
            else:
                login_val = 0
                pass_val = ""
                server_val = str((warm_server or os.getenv("MT5_WARM_SERVER") or server or "Exness-MT5Trial6")).strip()
                autoconnect_val = 0
    else:
        login_val = int(login) if login is not None and int(login) > 0 else 0
        pass_val = str(password).strip() if password else ""
        server_val = str(server).strip() if server else ""
        autoconnect_val = 1

    # Default ON for SaaS Python trading bots.
    # Set CONFIG_INI_EXPERTS_ENABLE=0 only for detach/parking/maintenance cases.
    _exp = os.getenv("CONFIG_INI_EXPERTS_ENABLE", "1").strip().lower() in ("1", "true", "yes", "on")
    if _exp:
        _experts = [
            "[Experts]",
            "AllowLiveTrading=1",
            "AllowDllImport=1",
            "AllowConfirms=0",
            "ExpertsEnable=1",
            "Enabled=1",
        ]
    else:
        _experts = [
            "[Experts]",
            "AllowLiveTrading=0",
            "AllowDllImport=0",
            "AllowConfirms=0",
            "ExpertsEnable=0",
            "Enabled=0",
        ]

    lines = [
        "[Common]",
        f"Login={login_val}",
        f"Password={pass_val}",
        f"Server={server_val}",
        f"AutoConnect={autoconnect_val}",
        "ProxyEnable=0",
        "ProxyType=0",
        "CertInstall=1",
        "CertConfirm=0",
        "NewsEnable=0",
        "SoundEnable=0",
        "NotificationsEnable=0",
        "EnableOpenCL=0",
        "",
        "[Charts]",
        "MaxBars=10",
        "ChartHistory=0",
        "ChartData=0",
        "AutoScroll=0",
        "PreloadCharts=0",
        "",
        *_experts,
    ]

    if traded_symbols:
        lines.extend(["", "[Symbols]", f"Keep={','.join(traded_symbols)}"])

    content = "\r\n".join(lines) + "\r\n"
    tmp = path.with_suffix(".tmp")

    try:
        with open(tmp, "w", encoding="utf-16le", newline="") as f:
            f.write(content)
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise

    return str(path)


def patch_terminal_ini(terminal_path: str) -> None:
    slot_dir = _slot_dir(terminal_path)
    patched = False
    experts_on = os.getenv("CONFIG_INI_EXPERTS_ENABLE", "1").strip().lower() in ("1", "true", "yes", "on")

    for name in ("config", "Config"):
        ini_path = slot_dir / name / "terminal.ini"
        if not ini_path.exists():
            continue

        try:
            os.chmod(ini_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass

        try:
            raw = ini_path.read_bytes()
            try:
                text = raw.decode("utf-16le", errors="ignore")
            except Exception:
                text = raw.decode("utf-8", errors="ignore")
        except Exception:
            try:
                text = ini_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue

        text = (text or "").rstrip() + "\r\n"

        # experts_on set at start of patch_terminal_ini — must match write_config.ini (Python API bots).
        if experts_on:
            if "[Experts]" not in text:
                text += "\r\n[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nAllowDLLImport=1\r\n"
            else:
                text = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=1", text)
                text = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=1", text)
                text = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDLLImport=1", text)
                if not re.search(r"(?im)^Enabled\s*=", text):
                    text += "Enabled=1\r\n"
                if not re.search(r"(?im)^AllowLiveTrading\s*=", text):
                    text += "AllowLiveTrading=1\r\n"
                if not re.search(r"(?im)^AllowDllImport\s*=", text):
                    text += "AllowDLLImport=1\r\n"
        else:
            if "[Experts]" not in text:
                text += "\r\n[Experts]\r\nEnabled=0\r\nAllowLiveTrading=0\r\nExpertsEnable=0\r\nAllowDllImport=0\r\n"
            else:
                text = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=0", text)
                text = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=0", text)
                text = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=0", text)
                text = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=0", text)
                if not re.search(r"(?im)^Enabled\s*=", text):
                    text += "Enabled=0\r\n"
                if not re.search(r"(?im)^ExpertsEnable\s*=", text):
                    text += "ExpertsEnable=0\r\n"
                if not re.search(r"(?im)^AllowLiveTrading\s*=", text):
                    text += "AllowLiveTrading=0\r\n"
                if not re.search(r"(?im)^AllowDllImport\s*=", text):
                    text += "AllowDllImport=0\r\n"

        if "[Graphics]" not in text:
            text += "\r\n[Graphics]\r\nOpenCL=0\r\n"
        else:
            text = re.sub(r"(?im)^OpenCL\s*=\s*\d+\s*$", "OpenCL=0", text)
            if not re.search(r"(?im)^OpenCL\s*=", text):
                text += "OpenCL=0\r\n"

        if "[Charts]" not in text:
            text += "\r\n[Charts]\r\nMaxBars=10\r\nChartHistory=0\r\nChartData=0\r\nAutoScroll=0\r\n"
        else:
            text = re.sub(r"(?im)^MaxBars\s*=\s*\d+\s*$", "MaxBars=10", text)
            text = re.sub(r"(?im)^ChartHistory\s*=\s*\d+\s*$", "ChartHistory=0", text)
            text = re.sub(r"(?im)^ChartData\s*=\s*\d+\s*$", "ChartData=0", text)
            text = re.sub(r"(?im)^AutoScroll\s*=\s*\d+\s*$", "AutoScroll=0", text)
            if not re.search(r"(?im)^MaxBars\s*=", text):
                text += "MaxBars=10\r\n"
            if not re.search(r"(?im)^ChartHistory\s*=", text):
                text += "ChartHistory=0\r\n"
            if not re.search(r"(?im)^ChartData\s*=", text):
                text += "ChartData=0\r\n"
            if not re.search(r"(?im)^AutoScroll\s*=", text):
                text += "AutoScroll=0\r\n"

        if "[Common]" in text:
            text = re.sub(r"(?im)^SoundEnable\s*=\s*\d+\s*$", "SoundEnable=0", text)
            text = re.sub(r"(?im)^NewsEnable\s*=\s*\d+\s*$", "NewsEnable=0", text)
            if not re.search(r"(?im)^SoundEnable\s*=", text):
                text += "SoundEnable=0\r\n"
            if not re.search(r"(?im)^NewsEnable\s*=", text):
                text += "NewsEnable=0\r\n"

        if "[Tester]" not in text:
            text += "\r\n[Tester]\r\nCloud=0\r\n"
        else:
            text = re.sub(r"(?im)^Cloud\s*=\s*\d+\s*$", "Cloud=0", text)
            if not re.search(r"(?im)^Cloud\s*=", text):
                text += "Cloud=0\r\n"

        with open(ini_path, "w", encoding="utf-16le", newline="") as f:
            f.write(text)

        try:
            os.chmod(ini_path, stat.S_IREAD)
        except OSError:
            pass

        patched = True
        break

    if not patched:
        config_dir = _config_dir(terminal_path)
        config_dir.mkdir(parents=True, exist_ok=True)
        fallback = config_dir / "terminal.ini"

        try:
            os.chmod(fallback, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass

        with open(fallback, "w", encoding="utf-16le", newline="") as f:
            if experts_on:
                f.write("[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nAllowDLLImport=1\r\n")
            else:
                f.write("[Experts]\r\nEnabled=0\r\nAllowLiveTrading=0\r\nExpertsEnable=0\r\nAllowDllImport=0\r\n")

        try:
            os.chmod(fallback, stat.S_IREAD)
        except OSError:
            pass


def set_experts_disabled_for_detach(terminal_path: str, runtime_log: logging.Logger | None = None) -> None:
    """Algo Trading OFF: disable Experts/EAs in terminal.ini and config.ini (UTF-16LE)."""
    slot_dir = _slot_dir(terminal_path)
    for name in ("config", "Config"):
        ini_path = slot_dir / name / "terminal.ini"
        if not ini_path.exists():
            continue
        try:
            os.chmod(ini_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
        try:
            raw = ini_path.read_bytes()
            text = raw.decode("utf-16le", errors="ignore")
        except Exception:
            try:
                text = ini_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
        text = (text or "").rstrip() + "\r\n"
        if "[Experts]" not in text:
            text += "\r\n[Experts]\r\nEnabled=0\r\nAllowLiveTrading=0\r\nExpertsEnable=0\r\nAllowDllImport=0\r\n"
        else:
            text = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=0", text)
            text = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=0", text)
            text = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=0", text)
            text = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=0", text)
            if not re.search(r"(?im)^Enabled\s*=", text):
                text += "Enabled=0\r\n"
            if not re.search(r"(?im)^ExpertsEnable\s*=", text):
                text += "ExpertsEnable=0\r\n"
        with open(ini_path, "w", encoding="utf-16le", newline="") as f:
            f.write(text)
        try:
            os.chmod(ini_path, stat.S_IREAD)
        except OSError:
            pass
        _prepare_files_runtime_log(runtime_log, "experts_disabled", "", "", step="terminal.ini")
        break
    cfg_path = _config_dir(terminal_path) / "config.ini"
    if cfg_path.exists():
        try:
            os.chmod(cfg_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
        try:
            raw = cfg_path.read_bytes()
            t2 = raw.decode("utf-16le", errors="ignore")
        except Exception:
            try:
                t2 = cfg_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                t2 = ""
        t2 = (t2 or "").rstrip() + "\r\n"
        if "[Experts]" not in t2:
            t2 += "\r\n[Experts]\r\nExpertsEnable=0\r\nEnabled=0\r\nAllowLiveTrading=0\r\n"
        else:
            t2 = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=0", t2)
            t2 = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=0", t2)
            t2 = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=0", t2)
            if not re.search(r"(?im)^ExpertsEnable\s*=", t2):
                t2 += "ExpertsEnable=0\r\n"
        tmp = cfg_path.with_suffix(".ini.tmp")
        with open(tmp, "w", encoding="utf-16le", newline="") as f:
            f.write(t2)
        os.replace(tmp, cfg_path)
        _prepare_files_runtime_log(runtime_log, "experts_disabled", "", "", step="config.ini")


def prepare_files(
    slot_dir: str | Path,
    login: int | None = None,
    password: str | None = None,
    server: str | None = None,
    templates_root: str | Path | None = None,
    traded_symbols: list[str] | None = None,
    kill_first: bool = False,
    warm_mode: bool = False,
    runtime_log: logging.Logger | None = None,
    profile_id: str = "",
    slot_id: str = "",
    skip_bases_cleanup: bool = False,
    hot_swap_skip_terminal_patch: bool = False,
    hot_swap_skip_config_write: bool = False,
    hot_swap_diskless: bool = False,
) -> None:
    step_to = float(os.getenv("PREPARE_FILES_STEP_TIMEOUT_SEC", "0") or 0)
    t_all = time.monotonic()
    _outer_exc: BaseException | None = None
    sp = Path(slot_dir).resolve() if slot_dir else Path()
    terminal_path = str(sp / "terminal64.exe")

    try:
        _prepare_files_runtime_log(runtime_log, "prepare_files_enter", profile_id, slot_id)
        te0 = (sp / "terminal64.exe").is_file()
        _prepare_files_runtime_log(
            runtime_log,
            "check_terminal_path",
            profile_id,
            slot_id,
            step="slot=%s terminal64_exists=%s" % (sp.name, te0),
        )

        if kill_first:

            def _kill_and_wait() -> None:
                kill_existing_terminal(sp)
                time.sleep(0.5)

            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "cleanup_begin",
                "cleanup_end",
                step_to,
                _kill_and_wait,
                step="kill_terminal",
            )

        if templates_root:
            tr = Path(templates_root).resolve()
            if not (tr / "terminal64.exe").exists():
                raise FileNotFoundError("TEMPLATES_ROOT thieu terminal64.exe: %s" % tr)
            if not (tr / "config" / "servers.dat").exists():
                raise RuntimeError("Missing servers.dat → MT5 wizard will break automation")

            def _copy_and_trim() -> None:
                _sync_templates(sp, tr)
                _clear_slot_mql5_defaults(sp)

            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "copy_template_begin",
                "copy_template_end",
                step_to,
                _copy_and_trim,
            )
        elif not (sp / "terminal64.exe").exists():
            raise FileNotFoundError(
                "Slot thieu terminal64.exe (TEMPLATES_ROOT chua set hoac slot chua duoc prepare): %s" % sp
            )

        def _write_cfg_and_creds() -> None:
            _prepare_files_runtime_log(runtime_log, "write_credentials_begin", profile_id, slot_id)
            write_config_ini(
                terminal_path=terminal_path,
                login=login,
                password=password,
                server=server,
                traded_symbols=traded_symbols,
                warm_mode=warm_mode,
                warm_server=os.getenv("MT5_WARM_SERVER"),
            )
            _prepare_files_runtime_log(runtime_log, "write_credentials_end", profile_id, slot_id)

        if hot_swap_diskless:
            _prepare_files_runtime_log(
                runtime_log,
                "hot_swap_diskless_skipped",
                profile_id,
                slot_id,
                step="no_config_ini_no_terminal_ini",
            )
        elif hot_swap_skip_config_write:
            _prepare_files_runtime_log(
                runtime_log,
                "write_config_skipped",
                profile_id,
                slot_id,
                step="hot_swap_deferred_post_login",
            )
        else:
            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "write_config_begin",
                "write_config_end",
                step_to,
                _write_cfg_and_creds,
            )

        def _bases_and_patch() -> None:
            _cleanup_bases_dat(sp)
            patch_terminal_ini(terminal_path)

        def _patch_only() -> None:
            patch_terminal_ini(terminal_path)

        if not hot_swap_diskless:
            # Hot swap: avoid touching terminal.ini while MT5 holds it (UI wait cursor / hang).
            if skip_bases_cleanup and hot_swap_skip_terminal_patch:
                _prepare_files_runtime_log(
                    runtime_log,
                    "cleanup_skipped",
                    profile_id,
                    slot_id,
                    step="hot_swap_config_only",
                )
            else:
                _cleanup_step = (
                    "patch_terminal_ini_only" if skip_bases_cleanup else "bases_patch_terminal_ini"
                )
                _cleanup_fn = _patch_only if skip_bases_cleanup else _bases_and_patch

                _prepare_files_timed_block(
                    runtime_log,
                    profile_id,
                    slot_id,
                    "cleanup_begin",
                    "cleanup_end",
                    step_to,
                    _cleanup_fn,
                    step=_cleanup_step,
                )
    except BaseException as e:
        _outer_exc = e
        raise
    finally:
        _reason = ""
        if _outer_exc is not None:
            _reason = "%s:%s" % (type(_outer_exc).__name__, _outer_exc)
        _prepare_files_runtime_log(
            runtime_log,
            "prepare_files_exit",
            profile_id,
            slot_id,
            result="fail" if _outer_exc else "ok",
            elapsed_ms=int((time.monotonic() - t_all) * 1000),
            reason=_reason,
        )