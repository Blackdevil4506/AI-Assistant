import sys
import os
import asyncio

# Map 'jarvis' to the current directory's package 'JARVIS'
repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
parent_dir = os.path.dirname(repo_root)
sys.path.insert(0, parent_dir)
import JARVIS
sys.modules['jarvis'] = JARVIS

class AgentConfig:
    max_tool_turns = 5
    max_tokens = 1000
    temperature = 0.5
    confirm_timeout_s = 30
    allowed_dirs = []
    blocked_cmd_patterns = []
    user_name = "User"
    user_domain = "Domain"
    history_turns = 10

class MockAgentConfigModule:
    AgentConfig = AgentConfig

sys.modules['jarvis.core.agent_config'] = MockAgentConfigModule()
sys.modules['pydantic'] = MockAgentConfigModule() # Just in case

from jarvis.agent.core import AgentCore
from jarvis.agent.ai.provider import ProviderCapability

class MockAIRouter:
    def __init__(self):
        self.received_req = None

    async def generate(self, req):
        self.received_req = req
        class DummyResponse:
            text = "Mocked Response"
            tool_calls = []
            has_tool_calls = False
        return DummyResponse()

class MockBus:
    def on(self, *args, **kwargs):
        def wrapper(f): return f
        return wrapper
    async def emit(self, *args, **kwargs):
        pass

async def test_propagation():
    cfg = AgentConfig()
    bus = MockBus()
    router = MockAIRouter()
    
    agent = AgentCore(cfg, bus, router=router)
    
    # 1. Backwards compatibility check
    await agent.llm_call("Hello world")
    assert router.received_req is not None
    assert router.received_req.required_capabilities == set()
    print("Backwards compatibility: PASS")
    
    # 2. Capability propagation check (Single/Set)
    await agent.llm_call("Analyze image", capabilities={ProviderCapability.VISION})
    assert router.received_req is not None
    assert router.received_req.required_capabilities == {ProviderCapability.VISION}
    print("Capability propagation: PASS")

    # 3. Multi-capability test
    await agent.llm_call("Analyze tools", capabilities={ProviderCapability.VISION, ProviderCapability.TOOL_CALLING})
    assert router.received_req is not None
    assert router.received_req.required_capabilities == {ProviderCapability.VISION, ProviderCapability.TOOL_CALLING}
    print("Multi-capability: PASS")
    
    print("All tests passed.")

if __name__ == "__main__":
    asyncio.run(test_propagation())
