"""Vision routing regressions without cloud requests or image capture."""
import base64
from unittest.mock import Mock

import pytest

from actions import vision_assistant
from core import llm


@pytest.mark.parametrize("use_cloud", [False, True])
def test_image_bytes_reach_the_routed_request(monkeypatch, use_cloud):
    image = b"\x89PNG\r\n\x1a\nimage-content"
    request = Mock(return_value={"content": "A blue square."})
    monkeypatch.setattr(llm, "chat_raw", request)

    answer = vision_assistant.analyze_image(image, "Describe this image", use_cloud=use_cloud)

    assert answer == "A blue square."
    request.assert_called_once()
    messages = request.call_args.args[0]
    assert messages[-1]["content"] == "Describe this image"
    assert messages[-1]["images"] == [base64.b64encode(image).decode()]
    assert request.call_args.kwargs["role"] == "vision"


@pytest.mark.parametrize("use_cloud", [False, True])
@pytest.mark.parametrize("reason", ["Gemini request failed (HTTP 503)", "Cloud vision is not authorized."])
def test_failure_does_not_repeat_the_provider_request(monkeypatch, use_cloud, reason):
    request = Mock(side_effect=llm.LLMUnavailable(reason))
    direct_request = Mock(side_effect=AssertionError("Vision bypassed the router"))
    monkeypatch.setattr(llm, "chat_raw", request)
    monkeypatch.setattr(llm, "_gemini_generate", direct_request)

    answer = vision_assistant.analyze_image(b"image", "Describe", use_cloud=use_cloud)

    assert answer == f"[Vision] Vision unavailable: {reason}"
    request.assert_called_once()
    direct_request.assert_not_called()
