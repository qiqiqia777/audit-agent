"""Validate observation inputs before opening a database connection."""
import pytest

from email_agent.procurement_queue_metrics import queue_metrics


@pytest.mark.parametrize('limit', [0, -1, 1001, True, 1.5])
def test_metrics_reject_unbounded_or_invalid_sample_before_connect(limit):
    with pytest.raises(ValueError, match='limit'):
        queue_metrics(None, limit=limit)
