"""Signals only acknowledge persisted changes; they cannot supply a decision."""

import pytest

from email_agent.purchase.waits import next_event


@pytest.mark.parametrize(
    "version,decision,expected",
    [
        (2, None, None),
        (2, "approved", "approved"),
        (2, "rejected", "rejected"),
        (3, "approved", "version_changed"),
        (3, None, "version_changed"),
    ],
)
def test_wake_uses_the_bound_version(version, decision, expected):
    assert next_event(dict(version=2, current_version=version, decision=decision)) == expected


@pytest.mark.parametrize("version,decision", [(1, None), (2, "forged")])
def test_bad_wake_source_fails_closed(version, decision):
    with pytest.raises(ValueError):
        next_event(dict(version=2, current_version=version, decision=decision))
