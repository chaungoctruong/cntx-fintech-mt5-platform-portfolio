from __future__ import annotations

import unittest

from runner.command_channel.local_queue import AccountCommandQueue
from runner.schemas.commands import AccountCredentials, CommandType, RunnerCommand


def _cmd(command_type: CommandType, command_id: str) -> RunnerCommand:
    return RunnerCommand(
        command_type=command_type,
        account=AccountCredentials(account_id="account-1"),
        deployment_id="deployment-1",
        command_id=command_id,
    )


class AccountCommandQueueTests(unittest.TestCase):
    def test_trade_command_skips_queued_sync_state_for_same_account(self) -> None:
        q = AccountCommandQueue()
        q.put(_cmd(CommandType.SYNC_STATE, "sync-1"))
        q.put(_cmd(CommandType.PLACE_ORDER, "order-1"))

        first = q.get(timeout=0.1)
        self.assertEqual(first.command.command_id, "order-1")
        first.ack()

        second = q.get(timeout=0.1)
        self.assertEqual(second.command.command_id, "sync-1")

    def test_lifecycle_command_still_stays_before_later_trade_command(self) -> None:
        q = AccountCommandQueue()
        q.put(_cmd(CommandType.RESERVE_OR_LOGIN_SLOT, "reserve-1"))
        q.put(_cmd(CommandType.PLACE_ORDER, "order-1"))

        first = q.get(timeout=0.1)
        self.assertEqual(first.command.command_id, "reserve-1")
        first.ack()

        second = q.get(timeout=0.1)
        self.assertEqual(second.command.command_id, "order-1")


if __name__ == "__main__":
    unittest.main()
