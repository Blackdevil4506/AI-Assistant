"""
scratch/live_phase10_12_validation.py
─────────────────────────────────────
Safe Live Windows Validation for Phase 10.2.12.
Inspects:
- Real native Windows lock/session status via ctypes OpenInputDesktop
- Real battery and system-health telemetry via SystemHealthSupervisor / psutil
- Real DailyRhythmManager initialization and status
- Real get_daily_briefing tool execution
- ProactivityEngine event processing and delivery evaluation
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    try:
        import JARVIS as jarvis_pkg
        sys.modules["jarvis"] = jarvis_pkg
    except Exception:
        pass

from jarvis.core.events import EventBus
from jarvis.runtime.daily_rhythm import DailyRhythmManager, is_workstation_locked
from jarvis.runtime.proactivity import (
    DeliveryChannel,
    DeliveryPolicyAdapter,
    EventImportance,
    ProactivityEngine,
    UserActivityContext,
)
from jarvis.reasoning.briefing_synthesizer import BriefingSynthesizer, BriefingType, PrivacyClassification
from jarvis.agent.tools.registry import get, ToolStatus


async def run_live_validation():
    print("==================================================")
    print("PHASE 10.2.12 LIVE WINDOWS VALIDATION")
    print("==================================================")

    # 1. Real Windows Desktop Lock Status
    locked = is_workstation_locked()
    print(f"[1] Live Windows Workstation Lock State: {'LOCKED (Winlogon)' if locked else 'UNLOCKED (Interactive Desktop)'}")

    # 2. Native System Telemetry
    synth = BriefingSynthesizer()
    import psutil
    battery = psutil.sensors_battery()
    disk = psutil.disk_usage("C:\\")
    ram = psutil.virtual_memory()

    telemetry = {
        "battery": {
            "percent": battery.percent if battery else 100,
            "power_plugged": battery.power_plugged if battery else True,
        },
        "disk": {
            "free_gb": disk.free / (1024**3),
            "percent_used": disk.percent,
        },
        "ram": {
            "percent_used": ram.percent,
        },
    }
    print(f"[2] Live Workstation Telemetry: RAM {ram.percent}% | Disk Free {disk.free / (1024**3):.1f} GB | Battery {battery.percent if battery else 'N/A'}%")
    health_items = synth.build_system_health_items(telemetry)
    print(f"    Health Briefing Items Generated: {len(health_items)}")
    for hi in health_items:
        print(f"    - {hi.title}: {hi.summary} ({hi.importance})")

    # 3. Daily Rhythm Manager Initialization & Status
    bus = EventBus()
    proactivity = ProactivityEngine(bus=bus, default_context=UserActivityContext.NORMAL)
    rhythm = DailyRhythmManager(
        bus=bus,
        proactivity_engine=proactivity,
        state_file=PROJECT_ROOT / "data" / "daily_rhythm.json",
    )
    proactivity.attach_daily_rhythm(rhythm)
    status = rhythm.get_status()
    print(f"[3] Daily Rhythm Manager Status: Date={status['date']} | Morning={status['morning_delivered']} | Evening={status['evening_delivered']}")

    # 4. get_daily_briefing Tool Execution
    tool_def = get("get_daily_briefing")
    print(f"[4] get_daily_briefing Tool Registered: {tool_def is not None}")
    if tool_def:
        res = await tool_def.func(briefing_type="QUICK")
        print(f"    Tool Execution Status: {res.status.value}")
        print(f"    Synthesized Headline: {res.metadata.get('headline', 'N/A')}")
        print(f"    Synthesis Mode: {res.metadata.get('synthesis_mode', 'N/A')}")
        print(f"    Spoken Output: \"{res.metadata.get('spoken_text', 'N/A')}\"")

    # 5. Delivery Policy Hard Privacy Gate Evaluation
    adapter = DeliveryPolicyAdapter()
    conf_ch = adapter.evaluate_delivery(
        importance=EventImportance.IMPORTANT,
        context=UserActivityContext.NORMAL,
        quiet_mode=False,
        is_locked=True, # Simulating locked screen
        privacy=PrivacyClassification.CONFIDENTIAL,
    )
    print(f"[5] Locked Screen Hard Privacy Gate (CONFIDENTIAL item): Channel={conf_ch.value} (Voice Spoken Suppressed: {conf_ch == DeliveryChannel.HUD_ONLY})")

    print("\nLive Windows Validation Completed Successfully.")


if __name__ == "__main__":
    asyncio.run(run_live_validation())
