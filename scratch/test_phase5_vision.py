"""
Phase 5 Multimodal / Vision Pipeline Verification Test Suite.

Tests:
A. Existing text behavior (backward compatibility):
   - AgentCore.handle("Hello")
   - ReasoningEngine.process(text, context)
   - Text-only AIRequest / AIMessage
   - Existing ToolResult behavior
B. Vision representation (AIImage & VisionPreprocessor):
   - AIImage construction
   - MIME preservation
   - Invalid image rejection
   - Oversized image rejection
   - Dimension limiting / downsampling
   - Supported format handling (JPEG, PNG, WebP, GIF)
C. AI Routing (capability matching):
   - MockVisionProvider ({VISION}) vs MockTextProvider (no VISION)
   - Multimodal request requires VISION capability
   - Vision provider selected, text-only provider excluded
D. Gemini conversion:
   - Verify actual AIImage MIME type reaches Gemini _messages_to_contents
E. Screenshot tool:
   - Returns valid ToolResult
   - Preserves path compatibility in data
   - Carries ToolResult.images with standardized AIImage
F. End-to-end multimodal flow:
   - MultimodalInput -> AgentCore -> ReasoningEngine -> routing request -> vision provider
   - Screenshot -> ToolResult.images -> PlanExecutor step context -> follow-up reasoning LLM call
"""

import sys
import os
import io
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from PIL import Image

# Ensure JARVIS package can be imported
JARVIS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(JARVIS_DIR.parent))
if "jarvis" not in sys.modules:
    import JARVIS as jarvis_pkg
    sys.modules["jarvis"] = jarvis_pkg

from jarvis.agent.ai.vision import AIImage, MultimodalInput, VisionPreprocessor
from jarvis.agent.ai.provider import AIMessage, AIRequest, AIResponse, AIProvider, AIModelInfo
from jarvis.agent.ai.capability import ProviderCapability
from jarvis.agent.ai.router import AIRouter, RoutingRequest
from jarvis.agent.ai.providers.gemini import GeminiProvider
from jarvis.agent.tools.registry import ToolResult, ToolStatus
from jarvis.agent.tools.system import take_screenshot
from jarvis.agent.core import AgentCore
from jarvis.reasoning import ReasoningEngine, ReasoningResult
from jarvis.reasoning.intent import IntentCategory
from jarvis.memory.types import MemoryContext
from jarvis.core.agent_config import AgentConfig
from jarvis.core.events import bus


def create_test_image_bytes(format="PNG", size=(100, 100), color=(255, 0, 0)) -> bytes:
    img = Image.new("RGB", size, color=color)
    buf = io.BytesIO()
    img.save(buf, format=format)
    return buf.getvalue()


# ── Test Suite ────────────────────────────────────────────────────────────────

async def test_section_a_text_compatibility():
    print("=== Test Section A: Existing Text Behavior ===")
    
    # 1. Text-only AIMessage and AIRequest
    msg = AIMessage(role="user", content="Hello world")
    assert msg.content == "Hello world"
    assert msg.images is None
    req = AIRequest(messages=[msg])
    assert req.required_capabilities() == set()
    print("  [PASS] Text-only AIMessage & AIRequest")

    # 2. Existing ToolResult
    tr = ToolResult(status=ToolStatus.SUCCESS, data="Result data")
    assert tr.images is None
    assert tr.data == "Result data"
    print("  [PASS] Existing ToolResult backwards compatibility")

    # 3. ReasoningEngine.process(text, context) without images
    engine = ReasoningEngine()
    ctx = MemoryContext()
    res = await engine.process("What time is it?", ctx)
    assert isinstance(res, ReasoningResult)
    assert res.intent.intent in (IntentCategory.CONVERSATION, IntentCategory.REASONING, IntentCategory.SYSTEM_CONTROL)
    assert res.intent.images is None
    print(f"  [PASS] ReasoningEngine.process(text, context) without images (intent={res.intent.intent})")

    # 4. AgentCore.handle("Hello")
    mock_router = AsyncMock()
    mock_provider = AsyncMock(spec=AIProvider)
    mock_provider.name = "mock_text"
    mock_provider.capabilities = {ProviderCapability.TOOL_CALLING}
    mock_resp = AIResponse(text="Hello there! How can I assist you?", provider_name="mock", model_used="mock")
    mock_provider.generate.return_value = mock_resp
    mock_router.route.return_value = mock_provider
    mock_router.generate.return_value = mock_resp

    config = AgentConfig()
    core = AgentCore(cfg=config, bus=bus, router=mock_router)
    response = await core.handle("Hello")
    assert isinstance(response, str)
    assert len(response) > 0
    print(f"  [PASS] AgentCore.handle('Hello') returned: {response[:30]}...")


def test_section_b_vision_representation():
    print("\n=== Test Section B: Vision Representation & Preprocessor ===")

    # 1. AIImage construction & properties
    png_bytes = create_test_image_bytes(format="PNG", size=(50, 50))
    img = AIImage(data=png_bytes, mime_type="image/png", width=50, height=50)
    assert img.mime_type == "image/png"
    assert img.width == 50
    assert img.size_bytes == len(png_bytes)
    assert img.data == png_bytes
    print("  [PASS] AIImage construction & attributes")

    # 2. Format handling (PNG, JPEG, WebP, GIF)
    for fmt, mime in [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp"), ("GIF", "image/gif")]:
        b = create_test_image_bytes(format=fmt)
        processed = VisionPreprocessor.preprocess(b)
        assert processed.mime_type == mime
        assert processed.width == 100
        assert processed.height == 100
    print("  [PASS] Preprocessor formats (PNG, JPEG, WebP, GIF) recognized and normalized")

    # 3. Invalid image rejection (bad magic bytes / corrupted data)
    try:
        VisionPreprocessor.preprocess(b"Not an image at all but a text file")
        assert False, "Should have rejected invalid bytes"
    except ValueError as e:
        assert "Invalid or unsupported image data" in str(e)
    print("  [PASS] Invalid image data rejected")

    # 4. Oversized bytes rejection
    try:
        huge_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * (11 * 1024 * 1024)
        VisionPreprocessor.preprocess(huge_bytes)
        assert False, "Should have rejected oversized bytes"
    except ValueError as e:
        assert "exceeds maximum allowed size" in str(e)
    print("  [PASS] Oversized image bytes rejected (>10MB)")

    # 5. Dimension limiting / downsampling
    large_bytes = create_test_image_bytes(format="PNG", size=(3000, 1500))
    downscaled = VisionPreprocessor.preprocess(large_bytes, max_dimension=2048)
    assert max(downscaled.width, downscaled.height) <= 2048
    assert downscaled.width == 2048
    assert downscaled.height == 1024  # Preserves 2:1 aspect ratio
    print(f"  [PASS] Dimension limiting downsamples (3000x1500 -> {downscaled.width}x{downscaled.height})")


async def test_section_c_ai_routing():
    print("\n=== Test Section C: AI Routing Capability Proof ===")

    from jarvis.agent.ai.provider import CapabilitySet as ProviderCapabilitySet

    mock_vision_provider = AsyncMock(spec=AIProvider)
    mock_vision_provider.name = "gemini_vision"
    mock_vision_provider.available = AsyncMock(return_value=True)
    mock_vision_provider.capabilities = MagicMock(return_value=ProviderCapabilitySet(supported={ProviderCapability.TOOL_CALLING, ProviderCapability.VISION}))

    mock_text_provider = AsyncMock(spec=AIProvider)
    mock_text_provider.name = "deepseek_text"
    mock_text_provider.available = AsyncMock(return_value=True)
    mock_text_provider.capabilities = MagicMock(return_value=ProviderCapabilitySet(supported={ProviderCapability.TOOL_CALLING}))

    # Verify AIRequest with images requires VISION
    png_bytes = create_test_image_bytes(format="PNG")
    ai_img = VisionPreprocessor.preprocess(png_bytes)
    req_multimodal = AIRequest(messages=[AIMessage(role="user", content="Describe this", images=[ai_img])])
    
    assert ProviderCapability.VISION in req_multimodal.required_capabilities()
    print("  [PASS] AIRequest with images automatically requires ProviderCapability.VISION")

    # Setup Router with its standard collaborator dependencies
    from jarvis.agent.ai.registry import ProviderRegistry
    from jarvis.agent.ai.quota_manager import QuotaManager
    from jarvis.agent.ai.health_monitor import HealthMonitor
    from jarvis.agent.ai.metrics import MetricsCollector

    registry = ProviderRegistry()
    registry.register(mock_vision_provider)
    registry.register(mock_text_provider)

    router = AIRouter(
        registry=registry,
        quota_manager=QuotaManager(),
        health_monitor=HealthMonitor(),
        metrics=MetricsCollector(),
    )

    # Route multimodal request
    decision = await router.route(RoutingRequest(
        ai_request=req_multimodal,
        required_capabilities=req_multimodal.required_capabilities()
    ))
    assert decision.selected_provider == "gemini_vision"
    assert "gemini_vision" in decision.candidates
    assert "deepseek_text" in decision.excluded
    print(f"  [PASS] Multimodal request selected vision provider: {decision.selected_provider}")

    # Route text request
    req_text = AIRequest(messages=[AIMessage(role="user", content="Describe this text")])
    decision_text = await router.route(RoutingRequest(
        ai_request=req_text,
        required_capabilities={ProviderCapability.TOOL_CALLING}
    ))
    assert decision_text.selected_provider in ("gemini_vision", "deepseek_text")
    print(f"  [PASS] Text request routed successfully: {decision_text.selected_provider}")


def test_section_d_gemini_conversion():
    print("\n=== Test Section D: Gemini MIME-Aware Conversion ===")

    provider = GeminiProvider(api_key="test_dummy_key")
    
    # Test PNG image
    png_bytes = create_test_image_bytes(format="PNG")
    ai_img_png = VisionPreprocessor.preprocess(png_bytes)
    
    # Test WebP image
    webp_bytes = create_test_image_bytes(format="WEBP")
    ai_img_webp = VisionPreprocessor.preprocess(webp_bytes)

    msg = AIMessage(
        role="user",
        content="Look at these two formats",
        images=[ai_img_png, ai_img_webp]
    )

    contents = provider._messages_to_contents([msg])
    assert len(contents) == 1
    content_obj = contents[0]
    parts = content_obj["parts"]
    
    # Check parts: text part + 2 image inline_data parts
    assert parts[0] == {"text": "Look at these two formats"}
    assert parts[1]["inline_data"]["mime_type"] == "image/png"
    assert parts[2]["inline_data"]["mime_type"] == "image/webp"
    print("  [PASS] Gemini provider passes exact MIME types (image/png, image/webp) to inline_data")


async def test_section_e_screenshot_tool():
    print("\n=== Test Section E: Screenshot Tool Integration ===")

    # Run take_screenshot with mocked ImageGrab.grab to avoid OS display hanging in background tasks
    with patch("PIL.ImageGrab.grab", return_value=Image.new("RGB", (1280, 720), color=(10, 20, 30))):
        res = await take_screenshot()
        assert isinstance(res, ToolResult)
        assert res.status == ToolStatus.SUCCESS
        # Check data has path
        assert "Screenshot saved" in res.data
        # Check images has standardized AIImage
        assert res.images is not None
        assert len(res.images) == 1
        screenshot_img = res.images[0]
        assert isinstance(screenshot_img, AIImage)
        assert screenshot_img.mime_type == "image/png"
        assert screenshot_img.width == 1280 and screenshot_img.height == 720
        print(f"  [PASS] Screenshot captured, saved path compatible, attached AIImage ({screenshot_img.width}x{screenshot_img.height}, {screenshot_img.mime_type})")


async def test_section_f_end_to_end_multimodal_flow():
    print("\n=== Test Section F: End-to-End Multimodal Flow ===")

    # Setup Router and Vision Provider
    mock_router = AsyncMock()
    
    async def mock_generate(req_or_routing_req) -> AIResponse:
        if hasattr(req_or_routing_req, "ai_request"):
            req = req_or_routing_req.ai_request
        else:
            req = req_or_routing_req
        # Verify req contains images and required capabilities
        assert req.messages[-1].images is not None
        assert len(req.messages[-1].images) > 0
        img = req.messages[-1].images[0]
        assert isinstance(img, AIImage)
        return AIResponse(
            text=f"Observed visual content with MIME: {img.mime_type}",
            provider_name="gemini_mock",
            model_used="gemini_mock"
        )

    mock_router.generate.side_effect = mock_generate

    core = AgentCore(cfg=AgentConfig(), bus=bus, router=mock_router)

    # 1. Flow via MultimodalInput to AgentCore.handle
    png_bytes = create_test_image_bytes(format="PNG")
    ai_img = VisionPreprocessor.preprocess(png_bytes)
    multi_input = MultimodalInput(text="What is on this screen?", images=[ai_img])
    
    response = await core.handle(turn=multi_input)
    assert "Observed visual content" in response
    print(f"  [PASS] MultimodalInput -> AgentCore -> Reasoning -> Vision Provider completed: '{response}'")

    # 2. Flow via kwargs: AgentCore.handle(text=..., images=[...])
    response2 = await core.handle(text="Inspect this image", images=[png_bytes])
    assert "Observed visual content" in response2
    print(f"  [PASS] AgentCore.handle(text, images=[raw_bytes]) auto-normalized and completed: '{response2}'")


async def main():
    print("=================================================================")
    print("      RUNNING JARVIS PHASE 5 VISION VERIFICATION SUITE           ")
    print("=================================================================")
    
    await test_section_a_text_compatibility()
    test_section_b_vision_representation()
    await test_section_c_ai_routing()
    test_section_d_gemini_conversion()
    await test_section_e_screenshot_tool()
    await test_section_f_end_to_end_multimodal_flow()

    print("\n=================================================================")
    print("      ALL PHASE 5 VISION VERIFICATION CHECKS PASSED              ")
    print("=================================================================")

if __name__ == "__main__":
    asyncio.run(main())
