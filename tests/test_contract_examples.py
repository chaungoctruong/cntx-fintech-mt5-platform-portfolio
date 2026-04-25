from __future__ import annotations

import unittest

from runner.schemas.commands import RunnerCommand
from runner.schemas.events import RunnerEvent
from runner.schemas.examples import contract_examples


class ContractExamplesTests(unittest.TestCase):
    def test_contract_examples_validate_against_models(self) -> None:
        examples = contract_examples()

        for payload in examples["commands"].values():
            RunnerCommand.model_validate(payload)

        for payload in examples["events"].values():
            RunnerEvent.model_validate(payload)


if __name__ == "__main__":
    unittest.main()
