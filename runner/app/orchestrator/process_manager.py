from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

try:
    from shared.event_contract import normalize_slot_id as _shared_normalize_slot_id
except Exception:
    from runner.app.shared.event_contract import normalize_slot_id as _shared_normalize_slot_id

try:
    from shared.slot_health import is_slot_unhealthy as _shared_is_slot_unhealthy
except Exception:
    from runner.app.shared.slot_health import is_slot_unhealthy as _shared_is_slot_unhealthy

try:
    from shared.terminal_process import kill_exact_terminal_path
except Exception:
    from runner.app.shared.terminal_process import kill_exact_terminal_path

_app = Path(__file__).resolve().parents[1]
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))


def _is_mt5_terminal_process(proc: Any) -> bool:
    try:
        name = str(proc.name() or "").strip().lower()
    except Exception:
        name = ""
    if name == "terminal64.exe":
        return True
    try:
        exe_name = Path(str(proc.exe() or "")).name.lower()
    except Exception:
        exe_name = ""
    return exe_name == "terminal64.exe"


def _process_exe_key(proc: Any) -> str:
    try:
        return str(Path(str(proc.exe() or "")).expanduser().resolve()).lower()
    except Exception:
        return ""


def terminate_worker(
    pid: int,
    *,
    kill_tree: bool = True,
    preserve_exe_paths: Iterable[str] | None = None,
) -> None:
    if not pid:
        return
    preserve_paths: set[str] = set()
    for raw_path in preserve_exe_paths or []:
        try:
            preserve_paths.add(str(Path(str(raw_path)).expanduser().resolve()).lower())
        except Exception:
            continue

    def should_preserve(proc: Any) -> bool:
        if _is_mt5_terminal_process(proc):
            return True
        exe_key = _process_exe_key(proc)
        return bool(exe_key and exe_key in preserve_paths)

    if psutil:
        try:
            proc = psutil.Process(pid)
            if should_preserve(proc):
                return
            children = []
            if kill_tree:
                children = [child for child in proc.children(recursive=True) if not should_preserve(child)]
            for child in children:
                try:
                    child.terminate()
                except Exception:
                    pass
            try:
                proc.terminate()
            except Exception:
                pass
            gone, alive = psutil.wait_procs([*children, proc], timeout=2.0)
            for p in alive:
                if _is_mt5_terminal_process(p):
                    continue
                try:
                    p.kill()
                except Exception:
                    pass
            return
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return

    if os.name == "nt":
        try:
            cmd = ["taskkill", "/F", "/PID", str(pid)]
            if kill_tree and not preserve_paths:
                cmd.insert(2, "/T")
            subprocess.run(
                cmd,
                capture_output=True,
                timeout=5,
            )
        except Exception:
            pass
        return


class ProcessManager:
    def __init__(self, env: Any, log) -> None:
        self._env = env
        self.log = log
        self._profile_to_slot_pid: dict[str, tuple[str, int]] = {}
        self._slot_to_profile: dict[str, str] = {}
        self._warm_slot_to_pid: dict[str, int] = {}
        self._account_slot_map: dict[str, str] = {}
        self._lock = threading.Lock()

    def _normalize_slot_id(self, slot_id: str | None) -> str:
        return _shared_normalize_slot_id(slot_id)

    def _slot_is_always_on(self, slot_id: str | None) -> bool:
        checker = getattr(self._env, "slot_is_always_on", None)
        if not callable(checker):
            return False
        try:
            return bool(checker(self._normalize_slot_id(slot_id)))
        except Exception:
            return False

    def _slot_terminal_path(self, slot_id: str | None) -> str:
        norm = self._normalize_slot_id(slot_id)
        if not norm:
            return ""
        root = str(getattr(self._env, "mt5_instances_dir", "") or "").strip()
        if not root:
            return ""
        try:
            return str((Path(root).expanduser().resolve() / norm / "terminal64.exe").resolve())
        except Exception:
            return ""

    def get_slot_for_account(self, profile_id: str) -> str | None:
        with self._lock:
            slot_id = self._account_slot_map.get(profile_id)
            return self._normalize_slot_id(slot_id) if slot_id else None

    def set_account_slot(self, profile_id: str, slot_id: str) -> None:
        norm = self._normalize_slot_id(slot_id)
        if not profile_id or not norm:
            return
        with self._lock:
            self._account_slot_map[profile_id] = norm

    def _is_process_running(self, pid: int) -> bool:
        if not pid:
            return False
        if not psutil:
            return True
        try:
            proc = psutil.Process(pid)
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except (psutil.NoSuchProcess, psutil.AccessDenied, Exception):
            return False

    def _forget_busy_slot_unlocked(self, slot_id: str, clear_sticky: bool = False) -> str | None:
        slot_id = self._normalize_slot_id(slot_id)
        profile_id = self._slot_to_profile.pop(slot_id, None)
        if profile_id:
            self._profile_to_slot_pid.pop(profile_id, None)
            if clear_sticky:
                self._account_slot_map.pop(profile_id, None)
        return profile_id

    def _forget_warm_slot_unlocked(self, slot_id: str) -> None:
        slot_id = self._normalize_slot_id(slot_id)
        self._warm_slot_to_pid.pop(slot_id, None)
        self._unlink_warm_registry_file(slot_id)

    def _unlink_warm_registry_file(self, norm: str) -> None:
        norm = self._normalize_slot_id(norm)
        if not norm:
            return
        try:
            (self._env.warm_registry_dir().resolve() / f"{norm}.json").unlink(missing_ok=True)
        except Exception:
            pass

    def rehydrate_warm_from_registry(self, max_slots: int) -> int:
        reg = self._env.warm_registry_dir().resolve()
        if not reg.is_dir():
            return 0
        n = 0
        with self._lock:
            for i in range(1, max(1, int(max_slots)) + 1):
                norm = f"slot_{i:02d}"
                fp = reg / f"{norm}.json"
                if not fp.is_file():
                    continue
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    pid = int(data.get("pid") or 0)
                except Exception:
                    pid = 0
                if pid <= 0 or not self._is_process_running(pid):
                    try:
                        fp.unlink(missing_ok=True)
                    except Exception:
                        pass
                    continue
                if norm in self._slot_to_profile:
                    continue
                ex = self._warm_slot_to_pid.get(norm)
                if ex and self._is_process_running(ex):
                    continue
                self._warm_slot_to_pid[norm] = pid
                n += 1
                self.log.info("Rehydrated warm from registry slot=%s pid=%s", norm, pid)
        return n

    def _slot_unhealthy_marker(self, slot_id: str) -> Path:
        norm = self._normalize_slot_id(slot_id)
        if not norm:
            return Path()
        try:
            return self._env.slot_unhealthy_dir().resolve() / f"{norm}.json"
        except Exception:
            return Path()

    def is_slot_unhealthy(self, slot_id: str) -> bool:
        return _shared_is_slot_unhealthy(self._env, slot_id)

    def _prune_stale_unhealthy_unlocked(self, norm: str) -> None:
        """slot_unhealthy blocks scheduling; remove stale markers so the pool can recover."""
        p = self._slot_unhealthy_marker(norm)
        if not p.is_file():
            return
        prune_if_live_warm = os.getenv(
            "ORCHESTRATOR_PRUNE_UNHEALTHY_IF_LIVE_WARM", "1"
        ).strip().lower() in ("1", "true", "yes", "on")
        has_busy = norm in self._slot_to_profile
        warm_pid = self._warm_slot_to_pid.get(norm)
        if warm_pid and self._is_process_running(warm_pid) and prune_if_live_warm:
            try:
                p.unlink(missing_ok=True)
                self.log.warning(
                    "Pruned slot_unhealthy (warm worker still alive) slot=%s pid=%s — pool was blocked",
                    norm,
                    warm_pid,
                )
            except Exception as e:
                self.log.debug("prune unhealthy live warm slot=%s err=%s", norm, e)
            return
        if warm_pid and not self._is_process_running(warm_pid):
            self._warm_slot_to_pid.pop(norm, None)
            self.log.info("Dropped dead warm pid mapping slot=%s", norm)
            warm_pid = None
        if has_busy or self._warm_slot_to_pid.get(norm):
            return
        try:
            p.unlink(missing_ok=True)
            self.log.warning(
                "Pruned stale slot_unhealthy (no busy/warm mapping) slot=%s — pool was blocked",
                norm,
            )
        except Exception as e:
            self.log.debug("prune unhealthy slot=%s err=%s", norm, e)

    def is_slot_free(self, slot_id: str) -> bool:
        norm = self._normalize_slot_id(slot_id)
        with self._lock:
            self._prune_stale_unhealthy_unlocked(norm)
        if self.is_slot_unhealthy(norm):
            return False
        with self._lock:
            profile_id = self._slot_to_profile.get(norm)
            if profile_id:
                pid = self._profile_to_slot_pid.get(profile_id, ("", 0))[1]
                if self._is_process_running(pid):
                    return False
                self._forget_busy_slot_unlocked(norm, clear_sticky=False)

            warm_pid = self._warm_slot_to_pid.get(norm)
            if warm_pid:
                if self._is_process_running(warm_pid):
                    return False
                self._forget_warm_slot_unlocked(norm)

        return True

    def free_slots(self, max_slots: int) -> list[str]:
        slots: list[str] = []
        for i in range(1, max_slots + 1):
            slot_id = f"slot_{i:02d}"
            if self.is_slot_free(slot_id):
                slots.append(slot_id)
        return slots

    def warm_slots_available(self) -> list[str]:
        available: list[str] = []
        with self._lock:
            for slot_id, pid in list(self._warm_slot_to_pid.items()):
                self._prune_stale_unhealthy_unlocked(slot_id)
                if self.is_slot_unhealthy(slot_id):
                    continue
                if self._is_process_running(pid):
                    available.append(slot_id)
                else:
                    self._warm_slot_to_pid.pop(slot_id, None)
                    self._unlink_warm_registry_file(slot_id)
        return sorted(available)

    def _spawn_process(
        self,
        slot_id: str,
        profile_id: str,
        cmd: list[str],
        *,
        extra_env: dict[str, str] | None = None,
    ) -> int | None:
        norm = self._normalize_slot_id(slot_id)
        if not profile_id or not norm:
            self.log.warning("spawn_process invalid args slot=%s profile_id=%s", slot_id, profile_id)
            return None

        with self._lock:
            existing = self._profile_to_slot_pid.get(profile_id)
            if existing:
                existing_slot, pid = existing
                if self._is_process_running(pid):
                    self.log.warning("spawn_process profile_id=%s already has running worker pid=%s (single-owner)", profile_id, pid)
                    return None
                self._forget_busy_slot_unlocked(existing_slot, clear_sticky=False)

        if not self.is_slot_free(norm):
            self.log.warning("spawn_process slot %s not free", norm)
            return None
        if self.is_slot_unhealthy(norm):
            self.log.warning("spawn_process skipped unhealthy slot=%s", norm)
            return None

        env = os.environ.copy()
        env["RUNNER_SLOT_ID"] = norm
        env["RUNNER_PROFILE_ID"] = profile_id
        if extra_env:
            env.update({str(k): str(v) for k, v in extra_env.items()})

        try:
            kwargs = {}
            if os.name == "nt":
                visible_console = os.getenv("START_BOT_VISIBLE_WORKER_CONSOLE", "1").strip().lower() in (
                    "1",
                    "true",
                    "yes",
                    "on",
                )
                # START_BOT owns a visible per-user bot cmd process. STOP_BOT kills this
                # worker process tree only; the existing slot MT5 terminal is preserved.
                kwargs["creationflags"] = (0x00000010 if visible_console else 0x00000008) | 0x00000200
            proc = subprocess.Popen(cmd, env=env, cwd=str(_app), stdout=None, stderr=None, **kwargs)
            with self._lock:
                self._profile_to_slot_pid[profile_id] = (norm, proc.pid)
                self._slot_to_profile[norm] = profile_id
                self._account_slot_map[profile_id] = norm
            cmd_str = " ".join(cmd)
            self.log.info("Spawned worker slot=%s profile_id=%s pid=%s cmd=%s", norm, profile_id, proc.pid, cmd_str)
            return proc.pid
        except Exception as e:
            self.log.exception("spawn_process failed slot=%s profile_id=%s: %s", norm, profile_id, e)
            return None

    def spawn_worker(
        self,
        slot_id: str,
        profile_id: str,
        *,
        extra_env: dict[str, str] | None = None,
    ) -> int | None:
        python = str(getattr(self._env, "worker_python", "") or sys.executable)
        cmd = [python, "-m", "worker.bootstrap", self._normalize_slot_id(slot_id), profile_id]
        return self._spawn_process(slot_id, profile_id, cmd, extra_env=extra_env)

    def adopt_worker(self, slot_id: str, profile_id: str, pid: int) -> bool:
        norm = self._normalize_slot_id(slot_id)
        try:
            pid_int = int(pid or 0)
        except (TypeError, ValueError):
            pid_int = 0
        if not profile_id or not norm or pid_int <= 0:
            return False
        if not self._is_process_running(pid_int):
            self.log.warning("adopt_worker refused dead pid slot=%s profile_id=%s pid=%s", norm, profile_id, pid_int)
            return False
        with self._lock:
            existing = self._profile_to_slot_pid.get(profile_id)
            if existing:
                existing_slot, existing_pid = existing
                if existing_pid != pid_int and self._is_process_running(existing_pid):
                    self.log.warning(
                        "adopt_worker refused profile already running profile_id=%s existing_slot=%s existing_pid=%s new_slot=%s new_pid=%s",
                        profile_id,
                        existing_slot,
                        existing_pid,
                        norm,
                        pid_int,
                    )
                    return False
            existing_profile = self._slot_to_profile.get(norm)
            if existing_profile and existing_profile != profile_id:
                existing_pid = self._profile_to_slot_pid.get(existing_profile, ("", 0))[1]
                if existing_pid and self._is_process_running(existing_pid):
                    self.log.warning(
                        "adopt_worker refused slot already owned slot=%s existing_profile=%s existing_pid=%s new_profile=%s new_pid=%s",
                        norm,
                        existing_profile,
                        existing_pid,
                        profile_id,
                        pid_int,
                    )
                    return False
            self._profile_to_slot_pid[profile_id] = (norm, pid_int)
            self._slot_to_profile[norm] = profile_id
            self._account_slot_map[profile_id] = norm
            self._warm_slot_to_pid.pop(norm, None)
        self.log.info("Adopted interactive worker slot=%s profile_id=%s pid=%s", norm, profile_id, pid_int)
        return True

    def spawn_external_worker(
        self,
        slot_id: str,
        profile_id: str,
        command: list[str],
        *,
        extra_env: dict[str, str] | None = None,
    ) -> int | None:
        if not command:
            return None
        return self._spawn_process(slot_id, profile_id, command, extra_env=extra_env)

    def spawn_sidecar_worker(
        self,
        slot_id: str,
        sidecar_name: str,
        command: list[str],
        *,
        cwd: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> int | None:
        norm = self._normalize_slot_id(slot_id)
        if not norm or not command:
            return None

        env = os.environ.copy()
        env["RUNNER_SLOT_ID"] = norm
        env["RUNNER_SIDECAR_NAME"] = str(sidecar_name or "sidecar").strip() or "sidecar"
        if extra_env:
            env.update({str(k): str(v) for k, v in extra_env.items()})

        try:
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            proc = subprocess.Popen(
                command,
                env=env,
                cwd=str(cwd or _app),
                stdout=None,
                stderr=None,
                **kwargs,
            )
            self.log.info(
                "Spawned sidecar slot=%s sidecar=%s pid=%s cmd=%s",
                norm,
                env["RUNNER_SIDECAR_NAME"],
                proc.pid,
                " ".join(command),
            )
            return proc.pid
        except Exception as e:
            self.log.exception("spawn_sidecar_worker failed slot=%s sidecar=%s err=%s", norm, sidecar_name, e)
            return None

    def spawn_warm_worker(self, slot_id: str) -> int | None:
        norm = self._normalize_slot_id(slot_id)
        if not norm:
            return None

        if not self.is_slot_free(norm):
            self.log.warning("spawn_warm_worker slot %s not free", norm)
            return None
        if self.is_slot_unhealthy(norm):
            self.log.warning("spawn_warm_worker skipped unhealthy slot=%s", norm)
            return None

        python = str(getattr(self._env, "worker_python", "") or sys.executable)
        cmd = [python, "-m", "worker.bootstrap", "--warm", norm]
        env = os.environ.copy()
        env["RUNNER_SLOT_ID"] = norm

        try:
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            proc = subprocess.Popen(cmd, env=env, cwd=str(_app), stdout=None, stderr=None, **kwargs)
            with self._lock:
                self._warm_slot_to_pid[norm] = proc.pid
            self.log.info("Spawned WARM worker slot=%s pid=%s", norm, proc.pid)
            return proc.pid
        except Exception as e:
            self.log.exception("spawn_warm_worker failed slot=%s: %s", norm, e)
            return None

    def assign_job_to_warm_slot(self, slot_id: str, profile_id: str) -> bool:
        norm = self._normalize_slot_id(slot_id)
        if not profile_id or not norm:
            return False

        with self._lock:
            self._prune_stale_unhealthy_unlocked(norm)
            if self.is_slot_unhealthy(norm):
                self.log.warning("assign_job_to_warm_slot refused unhealthy slot=%s", norm)
                return False
            pid = self._warm_slot_to_pid.pop(norm, None)
            if not pid:
                return False
            if not self._is_process_running(pid):
                return False
            self._profile_to_slot_pid[profile_id] = (norm, pid)
            self._slot_to_profile[norm] = profile_id
            self._account_slot_map[profile_id] = norm

        self.log.info("Assigned profile_id=%s to warm slot=%s pid=%s", profile_id, norm, pid)
        return True

    def release_busy_slot_to_warm(self, profile_id: str, slot_id: str, pid: int) -> bool:
        """After soft_detach: same worker+MT5 stay alive; slot returns to warm pool (no taskkill)."""
        norm = self._normalize_slot_id(slot_id)
        if not profile_id or not norm or not pid:
            return False
        with self._lock:
            self._prune_stale_unhealthy_unlocked(norm)
            binding = self._profile_to_slot_pid.get(profile_id)
            if binding:
                bound_slot, bound_pid = binding
                if self._normalize_slot_id(bound_slot) != norm:
                    self.log.warning(
                        "release_busy_slot_to_warm slot mismatch profile_id=%s bound=%s arg=%s",
                        profile_id,
                        bound_slot,
                        norm,
                    )
                if bound_pid != pid:
                    self.log.warning(
                        "release_busy_slot_to_warm pid mismatch profile_id=%s bound=%s arg=%s",
                        profile_id,
                        bound_pid,
                        pid,
                    )
            self._profile_to_slot_pid.pop(profile_id, None)
            self._slot_to_profile.pop(norm, None)
            self._account_slot_map.pop(profile_id, None)
            self._warm_slot_to_pid[norm] = pid
        self.log.info("release_busy_slot_to_warm profile_id=%s slot=%s pid=%s", profile_id, norm, pid)
        return True

    def release_busy_slot_to_free(self, profile_id: str, slot_id: str, pid: int | None) -> bool:
        """After terminal-killed detach: clear busy + warm; slot is cold-idle (no warm pid)."""
        norm = self._normalize_slot_id(slot_id)
        if not profile_id or not norm:
            return False
        with self._lock:
            self._profile_to_slot_pid.pop(profile_id, None)
            self._slot_to_profile.pop(norm, None)
            self._account_slot_map.pop(profile_id, None)
            self._warm_slot_to_pid.pop(norm, None)
        self._unlink_warm_registry_file(norm)
        self.log.info(
            "[SLOT_RELEASE] release_busy_slot_to_free profile_id=%s slot=%s pid=%s",
            profile_id,
            norm,
            pid,
        )
        return True

    def forget_busy_slot_after_failed_detach(self, profile_id: str, slot_id: str, pid: int) -> None:
        """Detach cleanup failed: clear busy mapping; do not return slot to warm pool."""
        norm = self._normalize_slot_id(slot_id)
        if not profile_id or not norm:
            return
        with self._lock:
            self._profile_to_slot_pid.pop(profile_id, None)
            self._slot_to_profile.pop(norm, None)
            self._account_slot_map.pop(profile_id, None)
        self.log.info(
            "forget_busy_slot_after_failed_detach profile_id=%s slot=%s pid=%s",
            profile_id,
            norm,
            pid,
        )


    def stop_by_profile(
        self,
        profile_id: str,
        slot_id_override: str | None = None,
        pid_override: int | None = None,
        *,
        clear_sticky: bool = True,
    ) -> bool:
        pid_to_kill: int | None = None
        slot_id_log: str = ""

        with self._lock:
            binding = self._profile_to_slot_pid.get(profile_id)
            if binding:
                slot_id_log, pid_to_kill = binding
                self._forget_busy_slot_unlocked(slot_id_log, clear_sticky=clear_sticky)
            elif pid_override:
                pid_to_kill = pid_override
                slot_id_log = str(slot_id_override or "")
                if slot_id_log:
                    self._forget_busy_slot_unlocked(
                        self._normalize_slot_id(slot_id_log), clear_sticky=clear_sticky
                    )

        if not pid_to_kill:
            return False
        preserve_slot_terminal = self._slot_is_always_on(slot_id_log or slot_id_override) or not bool(
            getattr(self._env, "kill_terminal_on_stop", False)
        )
        preserve_paths = []
        if preserve_slot_terminal:
            terminal_path = self._slot_terminal_path(slot_id_log or slot_id_override)
            if terminal_path:
                preserve_paths.append(terminal_path)
        terminate_worker(
            pid_to_kill,
            kill_tree=True,
            preserve_exe_paths=preserve_paths or None,
        )
        if bool(getattr(self._env, "kill_terminal_on_stop", False)) and not self._slot_is_always_on(
            slot_id_log or slot_id_override
        ):
            terminal_path = self._slot_terminal_path(slot_id_log or slot_id_override)
            killed_pids = kill_exact_terminal_path(terminal_path) if terminal_path else []
            self.log.info(
                "[SLOT_TERMINAL_KILL] reason=stop_bot slot=%s path=%s killed_pids=%s",
                self._normalize_slot_id(slot_id_log or slot_id_override),
                terminal_path,
                killed_pids,
            )
        self.log.info(
            "Stopped worker profile_id=%s slot=%s pid=%s (recovered=%s preserve_slot_terminal=%s preserve_paths=%s)",
            profile_id,
            slot_id_log or slot_id_override,
            pid_to_kill,
            bool(pid_override),
            preserve_slot_terminal,
            preserve_paths,
        )
        return True

    def is_process_running(self, pid: int) -> bool:
        """Public liveness check for pid (e.g. from active_job)."""
        return self._is_process_running(pid)

    def stop_pid(self, pid: int) -> None:
        terminate_worker(int(pid or 0))

    def forget_profile(self, profile_id: str) -> None:
        """Remove profile from slot/pid maps so it can be assigned again. Call after cleaning stale active_job."""
        with self._lock:
            existing = self._profile_to_slot_pid.pop(profile_id, None)
            if existing:
                slot_id, _ = existing
                self._slot_to_profile.pop(self._normalize_slot_id(slot_id), None)
            self._account_slot_map.pop(profile_id, None)

    def pid_for_profile(self, profile_id: str) -> int | None:
        with self._lock:
            binding = self._profile_to_slot_pid.get(profile_id)
            return binding[1] if binding else None

    def is_warm_slot(self, slot_id: str) -> bool:
        norm = self._normalize_slot_id(slot_id)
        with self._lock:
            pid = self._warm_slot_to_pid.get(norm)
            return bool(pid and self._is_process_running(pid))

    def reap_exited(self) -> tuple[list[str], list[str]]:
        reaped_warm: list[str] = []
        reaped_profiles: list[str] = []

        with self._lock:
            for profile_id, (slot_id, pid) in list(self._profile_to_slot_pid.items()):
                if not self._is_process_running(pid):
                    self._forget_busy_slot_unlocked(slot_id, clear_sticky=False)
                    reaped_profiles.append(profile_id)
                    self.log.info("Reaped exited worker profile_id=%s slot=%s pid=%s (cleanup active_jobs)", profile_id, slot_id, pid)

            for slot_id, pid in list(self._warm_slot_to_pid.items()):
                if not self._is_process_running(pid):
                    self._warm_slot_to_pid.pop(slot_id, None)
                    self._unlink_warm_registry_file(slot_id)
                    reaped_warm.append(slot_id)
                    self.log.info("Reaped exited WARM worker slot=%s pid=%s", slot_id, pid)

        return (sorted(reaped_warm), reaped_profiles)
