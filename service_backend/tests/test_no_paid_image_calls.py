"""No test may reach Google's paid picture call: conftest blocks it for every test (DESIGNER-3D-AI-RENDER)."""
import pytest

from app.integrations.base import LLMError
from app.integrations.gemini_provider import GeminiProvider


def test_an_image_call_without_a_fake_is_refused(monkeypatch):
    import httpx

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *a: pytest.fail("left the machine"))
    with pytest.raises(LLMError, match="AssertionError"):
        GeminiProvider().generate_image(
            {"apiKey": "k"}, model="m", prompt="p", images=[], aspect_ratio="1:1", size="2K"
        )
