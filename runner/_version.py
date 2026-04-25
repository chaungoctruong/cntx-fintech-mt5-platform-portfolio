"""Runtime version metadata for the Windows runner.

Exposes the runner build identity so the Linux control plane can:
- canary deploy by version per runner node
- block routing to runners running stale code
- correlate incidents to a specific commit / build

Values are read from environment variables set by the deployment script:
- RUNNER_VERSION:    semantic version, e.g. "0.1.3" (matches root VERSION file)
- RUNNER_GIT_SHA:    short or full git commit sha, e.g. "5221b15"
- RUNNER_BUILD_TIME: ISO8601 UTC, e.g. "2026-04-25T10:42:11Z"

If an env var is missing, the field falls back to the value declared in the
repo-root VERSION file (for RUNNER_VERSION only) or to the literal "unknown".
The runner does not call `git` at runtime; the deployment script must set
these vars (see install_cluster_watchdog_nssm.ps1).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

UNKNOWN = "unknown"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _read_version_file() -> str:
    candidate = _repo_root() / "VERSION"
    try:
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8").strip()
            return text or UNKNOWN
    except Exception:
        pass
    return UNKNOWN


def _normalize(value: str) -> str:
    text = str(value or "").strip()
    return text if text else UNKNOWN


@lru_cache(maxsize=1)
def runner_version() -> str:
    env_value = os.environ.get("RUNNER_VERSION", "").strip()
    if env_value:
        return env_value
    return _read_version_file()


@lru_cache(maxsize=1)
def runner_git_sha() -> str:
    return _normalize(os.environ.get("RUNNER_GIT_SHA", ""))


@lru_cache(maxsize=1)
def runner_build_time() -> str:
    return _normalize(os.environ.get("RUNNER_BUILD_TIME", ""))


def runner_version_info() -> dict[str, str]:
    return {
        "runner_version": runner_version(),
        "runner_git_sha": runner_git_sha(),
        "runner_build_time": runner_build_time(),
    }


def reset_cache_for_tests() -> None:
    runner_version.cache_clear()
    runner_git_sha.cache_clear()
    runner_build_time.cache_clear()
