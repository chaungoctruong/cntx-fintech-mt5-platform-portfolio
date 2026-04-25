from __future__ import annotations

import unittest

from runner.command_channel.local_queue import AccountCommandQueue
from tests.test_support import build_command


class LocalQueueTests(unittest.TestCase):
    def test_serializes_per_account_but_allows_other_accounts_through(self) -> None:
        queue = AccountCommandQueue()
        cmd_a1 = build_command(account_id="acc-01", deployment_id="dep-a1")
        cmd_a2 = build_command(account_id="acc-01", deployment_id="dep-a2")
        cmd_b1 = build_command(account_id="acc-02", deployment_id="dep-b1")

        queue.put(cmd_a1)
        queue.put(cmd_a2)
        queue.put(cmd_b1)

        lease1 = queue.get(timeout=1.0)
        lease2 = queue.get(timeout=1.0)

        self.assertEqual(lease1.command.account_id, "acc-01")
        self.assertEqual(lease2.command.account_id, "acc-02")

        lease1.ack()
        lease2.ack()

        lease3 = queue.get(timeout=1.0)
        self.assertEqual(lease3.command.deployment_id, "dep-a2")
        lease3.ack()


if __name__ == "__main__":
    unittest.main()
