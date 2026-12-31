"""Checks that every Step Functions definition is wired correctly."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted((ROOT / "step_functions").glob("*.json"))


def scopes(machine):
    """Yield each block that has its own StartAt / States pair."""
    yield machine
    for state in machine["States"].values():
        nested = [state.get("Iterator"), state.get("ItemProcessor")]
        for child in nested + state.get("Branches", []):
            if child:
                yield from scopes(child)


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_transitions_point_at_real_states(path):
    for scope in scopes(json.loads(path.read_text())):
        states = scope["States"]
        assert scope["StartAt"] in states
        for name, state in states.items():
            targets = [state.get("Next"), state.get("Default")]
            for rule in state.get("Catch", []) + state.get("Choices", []):
                targets.append(rule.get("Next"))
            for target in filter(None, targets):
                assert target in states, f"{name} points at missing state {target}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_no_real_account_id(path):
    text = path.read_text()
    assert "123456789012" in text or "arn:aws" not in text
