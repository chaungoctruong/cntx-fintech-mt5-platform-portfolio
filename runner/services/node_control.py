from __future__ import annotations

import argparse
import time

from runner.app.shared.config import RunnerEnv, ensure_live_backend_env, ensure_required_env, load_env
from runner.command_channel.listener_api import CommandListenerAPI
from runner.command_channel.message_bridge import TCPMessageBridgeClient, TCPMessageBridgeServer
from runner.control_plane.client import LinuxBackendClient
from runner.control_plane.idempotency import FileBackedIdempotencyStore
from runner.control_plane.registration import RunnerRegistrationAgent
from runner.control_plane.service import BackendIntegratedEventPublisher, RunnerControlPlaneService
from runner.event_publisher.publisher import SchemaRedisEventPublisher
from runner.monitoring.runner_metrics import collect_runner_metrics
from runner.services.runner_manager import RunnerManager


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
        pass
    finally:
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


if __name__ == "__main__":
    main()
