from __future__ import annotations

import argparse
import os
import time

from pathlib import Path

from runner.app.shared.config import RunnerEnv, ensure_live_backend_env, ensure_required_env, load_env
from runner.app.shared.logger import LogContext, bootstrap_logging, close_logger_handlers, get_slot_logger
from runner.command_channel.listener_api import CommandListenerAPI
from runner.command_channel.message_bridge import TCPMessageBridgeClient, TCPMessageBridgeServer
from runner.control_plane.client import LinuxBackendClient
from runner.control_plane.idempotency import FileBackedIdempotencyStore
from runner.control_plane.registration import RunnerRegistrationAgent
from runner.control_plane.service import BackendIntegratedEventPublisher, RunnerControlPlaneService
from runner.event_publisher.publisher import SchemaRedisEventPublisher
from runner.monitoring.runner_metrics import collect_runner_metrics
from runner.services.runner_manager import RunnerManager


def _warm_create_slot_log_files(logs_dir: Path, log) -> None:
    """Pre-create empty ``slot_NN.log`` files for every physical slot dir.

    Reads ``engineer/slots/`` directly (the runtime source of truth) so we
    don't depend on the slot manifest being perfectly synced. Files are 0
    bytes until a worker emits — they're placeholders for operators.
    """
    repo_root = Path(__file__).resolve().parents[2]
    slots_root = repo_root / "engineer" / "slots"
    if not slots_root.is_dir():
        log.warning(
            "warm-create slot logs skipped: engineer/slots dir missing",
            extra={"phase": "node_control_startup", "slots_root": str(slots_root)},
        )
        return
    slot_dirs = sorted(p.name for p in slots_root.iterdir() if p.is_dir() and p.name.startswith("slot_"))
    if not slot_dirs:
        log.warning(
            "warm-create slot logs skipped: no slot_NN dirs found",
            extra={"phase": "node_control_startup", "slots_root": str(slots_root)},
        )
        return
    created: list[str] = []
    for slot_id in slot_dirs:
        slot_log = get_slot_logger(slot_id, logs_dir)
        # Detach handlers immediately so the actual spawn path can re-create
        # them with its own context. The on-disk file remains for tailing.
        close_logger_handlers(slot_log)
        created.append(slot_id)
    log.info(
        "warm-create slot log files complete",
        extra={
            "phase": "node_control_startup",
            "slot_count": len(created),
            "slot_ids": created,
        },
    )


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Windows Runner Cluster node control service")
    ap.add_argument("--api-host", default="127.0.0.1")
    ap.add_argument("--api-port", type=int, default=8811)
    ap.add_argument("--bridge-host", default="127.0.0.1")
    ap.add_argument("--bridge-port", type=int, default=18811)
    ap.add_argument("--runner-profile", choices=["light", "normal", "heavy"], default="normal")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    load_env()
    ensure_required_env()
    ensure_live_backend_env()
    env = RunnerEnv()

    # Self-bootstrap logging the moment env is ready. Detached process must NOT
    # rely on inherited stdout/stderr — that orphaned the previous err.log into
    # a 22MB null-byte file. See docs/LOGGING_CONVENTION.md §12 FAQ.
    log = bootstrap_logging(component="node_control", log_dir=env.logs_dir)
    LogContext.set(component="node_control")
    log.info(
        "node_control starting",
        extra={
            "pid": os.getpid(),
            "api_host": args.api_host,
            "api_port": args.api_port,
            "bridge_host": args.bridge_host,
            "bridge_port": args.bridge_port,
            "runner_profile": args.runner_profile,
            "node_id": getattr(env, "node_id", None),
        },
    )
    log.info(
        "broker routing capability runner_pool=%s supported_brokers=%s supported_mt5_servers=%s",
        getattr(env, "runner_pool", ""),
        getattr(env, "supported_brokers", []),
        getattr(env, "supported_mt5_servers", []),
    )

    # Warm-create per-slot log files for every physical slot directory so
    # operators can `tail -f runner/logs/slots/slot_NN.log` from the moment the
    # node boots. Without this, a slot file appears only the first time a
    # worker spawns there, which surprised onboarding (slot_01 / slot_10
    # missing from the listing). We open + immediately close the handlers so
    # they don't keep file descriptors held — the worker spawn path will
    # re-create live handlers when it actually needs them.
    _warm_create_slot_log_files(env.logs_dir, log)

    backend_client = LinuxBackendClient(env)
    publisher = BackendIntegratedEventPublisher(
        env,
        backend_client,
        stream_publisher=SchemaRedisEventPublisher(env) if env.publish_backend_stream_mirror else None,
        event_store=FileBackedIdempotencyStore(env.storage_dir / "control_plane", "events"),
    )
    manager = None
    control_plane = None
    registration = None
    bridge = None
    listener = None

    try:
        publisher.start()
        manager = RunnerManager(env=env, publisher=publisher, runner_profile=args.runner_profile)
        manager.start()
        control_plane = RunnerControlPlaneService(env, manager, backend_client=backend_client, publisher=publisher)
        control_plane.start()
        registration = RunnerRegistrationAgent(
            env,
            backend_client,
            manager.slot_manager,
            runner_id=env.node_id,
            runner_profile=args.runner_profile,
        )
        registration.start()

        bridge = TCPMessageBridgeServer(args.bridge_host, args.bridge_port, sink=manager.submit_command)
        bridge.start()
        listener = CommandListenerAPI(
            args.api_host,
            args.api_port,
            bridge_client=TCPMessageBridgeClient(args.bridge_host, args.bridge_port),
            metrics_provider=lambda: collect_runner_metrics(slot_summary=manager.slot_manager.metrics_snapshot()),
        )
        listener.start()

        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        log.info("node_control received KeyboardInterrupt; shutting down")
    except Exception:
        log.exception("node_control crashed; shutting down")
        raise
    finally:
        log.info("node_control stopping components")
        if listener is not None:
            listener.stop()
        if bridge is not None:
            bridge.stop()
        if registration is not None:
            registration.stop()
        if control_plane is not None:
            control_plane.stop()
        if manager is not None:
            manager.stop()
        publisher.stop()
        log.info("node_control stopped")


if __name__ == "__main__":
    main()
