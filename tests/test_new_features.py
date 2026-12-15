"""Tests for NvidiaProvider, apply_voice_fx, and capture_screen_base64."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from PIL import Image

from agent.ai.provider import AIMessage, AIRequest
from agent.ai.providers.nvidia import NvidiaProvider
from agent.tools.screen_capture import capture_screen_base64
from voice.voice_fx import apply_voice_fx


@pytest.mark.asyncio
async def test_nvidia_provider_generate_mocked():
    prov = NvidiaProvider(api_key="nvapi-test-key", default_model="nvidia/llama-3.1-nemotron-70b-instruct")
    assert prov.available() is True

    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": "Nemotron online."}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    }
    mock_resp.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_client):
        req = AIRequest(messages=[AIMessage(role="user", content="hi")])
        resp = await prov.generate(req)

    assert resp.text == "Nemotron online."


def test_apply_voice_fx_clean_and_metallic():
    t = np.linspace(0, 0.1, 2400, dtype=np.float32)
    sine = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)

    clean = apply_voice_fx(sine, 24000, amount=0.0)
    assert np.allclose(clean, sine)

    fx = apply_voice_fx(sine, 24000, amount=1.0)
    assert fx.dtype == np.float32
    assert len(fx) == len(sine)
    assert float(np.max(np.abs(fx))) <= 0.91


def test_capture_screen_respects_lock_and_captures():
    res_locked = capture_screen_base64(is_locked_fn=lambda: True)
    assert res_locked.error == "Workstation locked"

    fake_img = Image.new("RGB", (16, 16), color="red")
    with patch("PIL.ImageGrab.grab", return_value=fake_img):
        res_ok = capture_screen_base64(is_locked_fn=lambda: False)
    assert res_ok.error is None
    assert len(res_ok.images) == 1
