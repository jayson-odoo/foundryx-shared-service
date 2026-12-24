"""SHARED-SERVICE-2 (F659): what one test replaces on ``app`` is gone in the next."""
import pytest

from app.main import app


def _service():
    """A made-up dependency."""


@pytest.mark.parametrize("turn", [1, 2])
def test_an_override_never_reaches_the_next_test(turn):
    assert _service not in app.dependency_overrides
    app.dependency_overrides[_service] = lambda: None  # left behind on purpose
