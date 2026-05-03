from __future__ import annotations

from pathlib import Path


def test_safe_release_push_excludes_runtime_artifacts() -> None:
    root = Path(__file__).resolve().parents[1]
    gitignore_lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    release_script = (root / "runner" / "tools" / "safe_release_push.ps1").read_text(encoding="utf-8")

    required_gitignore = {
        "runner/logs/",
        "runner/app/storage/active_jobs/",
        "runner/app/storage/active_jobs/**",
        "runner/app/storage/runtime_snapshots/",
        "runner/app/storage/runtime_snapshots/**",
        "runner/app/storage/execution_snapshots/",
        "runner/app/storage/execution_snapshots/**",
        "runner/app/storage/detach_signals/",
        "runner/app/storage/detach_signals/**",
        "runner/app/storage/control_plane/verifications/",
        "runner/app/storage/control_plane/verifications/**",
        "*.lock",
        "*.ready",
    }
    assert required_gitignore.issubset(set(gitignore_lines))

    required_script_patterns = (
        "^runner/logs/",
        "^runner/app/storage/active_jobs/",
        "^runner/app/storage/runtime_snapshots/",
        "^runner/app/storage/execution_snapshots/",
        "^runner/app/storage/detach_signals/",
        "^runner/app/storage/control_plane/verifications/",
        "\\.lock$",
        "\\.ready$",
    )
    for pattern in required_script_patterns:
        assert pattern in release_script
