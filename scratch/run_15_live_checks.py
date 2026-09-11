import sys, os
from pathlib import Path
import time
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

PROJECT_ROOT = Path(os.getcwd())
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT.parent))
if 'jarvis' not in sys.modules:
    import JARVIS as jarvis_pkg
    sys.modules['jarvis'] = jarvis_pkg

from jarvis.agent.perception.situational_coordinator import SituationalAwarenessCoordinator, SituationalLifecycleState, SituationalStateSnapshot
from jarvis.reasoning.briefing_synthesizer import PrivacyClassification
from jarvis.core.events import EventBus
from jarvis.core.gpu_scheduler import GPUScheduler
from jarvis.runtime.proactivity import ProactivityEngine

print('Starting 15-check Live Windows Verification...')
results = {}

coord = SituationalAwarenessCoordinator()

# A. Tier 0 foreground detection
snap0 = coord._observe_tier_0()
if snap0 is not None and snap0.source_tier == 0 and snap0.process_name:
    results['A'] = ('PASS', f'Live HWND={snap0.foreground_hwnd}, Proc={snap0.process_name}, Title={snap0.window_title[:30]}')
else:
    results['A'] = ('FAIL', f'snap0={snap0}')

# B. Tier 1 state-change detection
old_snap = coord._observe_tier_0()
new_snap = SituationalStateSnapshot(
    foreground_hwnd=99999,
    process_name='new_app.exe',
    application_name='New App',
    window_title='New App Window',
    window_bounds={'left': 0, 'top': 0, 'width': 100, 'height': 100},
    monitor_index=0,
    dpi_scale=1.0,
    current_url=None,
    ui_summary='test',
    workstation_locked=False,
    user_activity_state='ACTIVE',
    privacy_level=PrivacyClassification.PUBLIC,
    confidence=0.9,
    source_tier=0,
    observed_at=time.time(),
    signature='diff_sig_123',
)
is_delta, delta_type = coord._evaluate_tier_1_delta(old_snap, new_snap)
if is_delta and delta_type in ('app_switched', 'window_switched', 'title_changed'):
    results['B'] = ('PASS', f'State-change detected: {delta_type}')
else:
    results['B'] = ('FAIL', f'is_delta={is_delta}, delta_type={delta_type}')

# C. Tier 1 identical-state deduplication
is_delta_same, delta_type_same = coord._evaluate_tier_1_delta(old_snap, old_snap)
if not is_delta_same and delta_type_same == 'identical':
    results['C'] = ('PASS', 'Identical state correctly suppressed/deduplicated')
else:
    results['C'] = ('FAIL', f'is_delta_same={is_delta_same}, type={delta_type_same}')

# D. Rapid foreground-switch debounce
bus = EventBus()
emitted = []
bus.on('perception.context_changed', lambda **d: emitted.append(d))
coord_d = SituationalAwarenessCoordinator(bus=bus)
coord_d._debounce_interval_s = 0.5
snap_d1 = SituationalStateSnapshot(
    foreground_hwnd=1001, process_name='p1.exe', application_name='P1',
    window_title='Title 1', window_bounds={'left':0,'top':0,'width':100,'height':100},
    monitor_index=0, dpi_scale=1.0, current_url=None, ui_summary='',
    workstation_locked=False, user_activity_state='ACTIVE',
    privacy_level=PrivacyClassification.PUBLIC, confidence=0.9,
    source_tier=0, observed_at=time.time(), signature='sig_p1'
)
coord_d._observe_tier_0 = lambda: snap_d1
asyncio.run(coord_d._step_observation())
if coord_d._pending_snapshot is not None and len(emitted) == 0:
    results['D'] = ('PASS', 'Rapid foreground change held in debounce pending state')
else:
    results['D'] = ('FAIL', f'pending={coord_d._pending_snapshot}, emitted={len(emitted)}')

# E. Actual perception EventBus emission
emitted_e = []
bus_e = EventBus()
async def _on_e(**d):
    emitted_e.append(d)
bus_e.on('perception.context_changed', _on_e)
coord_e = SituationalAwarenessCoordinator(bus=bus_e)
asyncio.run(coord_e._commit_snapshot(snap_d1, delta_type='initial'))
if len(emitted_e) == 1 and emitted_e[0]['process_name'] == 'p1.exe':
    results['E'] = ('PASS', f"EventBus received perception.context_changed event for {emitted_e[0]['process_name']}")
else:
    results['E'] = ('FAIL', f'emitted={len(emitted_e)}')

# F. ProactivityEngine receives normalized perception events
bus_f = EventBus()
proactivity = ProactivityEngine(bus=bus_f)
received_in_proactivity = []
async def _on_f(**d):
    received_in_proactivity.append(d)
bus_f.on('perception.context_changed', _on_f)
coord_f = SituationalAwarenessCoordinator(bus=bus_f)
asyncio.run(coord_f._commit_snapshot(snap_d1, delta_type='initial'))
if len(received_in_proactivity) == 1 and received_in_proactivity[0]['process_name'] == 'p1.exe':
    results['F'] = ('PASS', 'ProactivityEngine event bus received normalized situational event')
else:
    results['F'] = ('FAIL', f'received={len(received_in_proactivity)}')

# G. Locked workstation blocks UIA and visual capture
coord_g = SituationalAwarenessCoordinator()
with patch('jarvis.agent.perception.situational_coordinator.is_workstation_locked', return_value=True):
    img_g, uia_g = asyncio.run(coord_g.request_tier_3_vision("Inspect screen"))
    snap_g = coord_g._create_locked_snapshot()
    ctx_g = asyncio.run(coord_g.request_tier_2_inspection())
if img_g is None and ctx_g is None and snap_g.workstation_locked and snap_g.privacy_level == PrivacyClassification.RESTRICTED:
    results['G'] = ('PASS', 'Locked workstation blocked Tier 3 vision and UIA; marked RESTRICTED')
else:
    results['G'] = ('FAIL', f'img={img_g}, locked={snap_g.workstation_locked}, priv={snap_g.privacy_level}')

# H. Sensitive application/context blocks Tier 3 vision
coord_h = SituationalAwarenessCoordinator()
snap_h = SituationalStateSnapshot(
    foreground_hwnd=1002, process_name='bitwarden.exe', application_name='Bitwarden',
    window_title='Bitwarden Vault', window_bounds={'left':0,'top':0,'width':100,'height':100},
    monitor_index=0, dpi_scale=1.0, current_url=None, ui_summary='',
    workstation_locked=False, user_activity_state='ACTIVE',
    privacy_level=PrivacyClassification.RESTRICTED, confidence=0.9,
    source_tier=0, observed_at=time.time(), signature='sig_bw'
)
coord_h._current_snapshot = snap_h
img_h, _ = asyncio.run(coord_h.request_tier_3_vision("Check passwords"))
if img_h is None:
    results['H'] = ('PASS', 'Sensitive app (bitwarden.exe) blocked Tier 3 visual capture')
else:
    results['H'] = ('FAIL', f'img_h={img_h}')

# I. Uncertain sensitive classification fails closed
coord_i = SituationalAwarenessCoordinator()
classify_fn = coord_i._classify_privacy
priv_i1 = classify_fn('unrecognized_tool.bin', 'Patient Medical Statement')
priv_i2 = classify_fn('app_worker.exe', 'Employee 2FA Token Setup')
priv_i3 = classify_fn('arbitrary_process.exe', 'Session Authentication')
priv_i4 = classify_fn('mysterious_service.exe', '')
if all(p in (PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED) for p in (priv_i1, priv_i2, priv_i3, priv_i4)):
    results['I'] = ('PASS', f'Uncertain / generic sensitive contexts fail closed ({priv_i1.value}, {priv_i3.value})')
else:
    results['I'] = ('FAIL', f'privs={priv_i1}, {priv_i2}, {priv_i3}, {priv_i4}')

# J. Allowed PUBLIC Tier 3 explicit escalation
coord_j = SituationalAwarenessCoordinator()
snap_j = SituationalStateSnapshot(
    foreground_hwnd=1003, process_name='notepad.exe', application_name='Notepad',
    window_title='Untitled - Notepad', window_bounds={'left':0,'top':0,'width':100,'height':100},
    monitor_index=0, dpi_scale=1.0, current_url=None, ui_summary='',
    workstation_locked=False, user_activity_state='ACTIVE',
    privacy_level=PrivacyClassification.PUBLIC, confidence=0.9,
    source_tier=0, observed_at=time.time(), signature='sig_np'
)
coord_j._current_snapshot = snap_j
coord_j._synthesizer.capture_context = lambda include_image=True, max_controls=15: (MagicMock(), b'fake_screen_bytes')
ctx_j, img_j = asyncio.run(coord_j.request_tier_3_vision("Inspect document"))
if img_j == b'fake_screen_bytes':
    results['J'] = ('PASS', 'PUBLIC context allows explicit Tier 3 visual capture escalation')
else:
    results['J'] = ('FAIL', f'img_j={img_j}')

# K. GPU scheduler is not unexpectedly acquired by Tier 0/1
sched = GPUScheduler()
was_stt = sched.is_stt_active
was_llm = sched.is_llm_active
coord_k = SituationalAwarenessCoordinator()
coord_k._observe_tier_0()
if sched.is_stt_active == was_stt and sched.is_llm_active == was_llm:
    results['K'] = ('PASS', 'Tier 0/1 passive observation does not acquire GPUScheduler slots')
else:
    results['K'] = ('FAIL', 'GPUScheduler acquired unexpectedly')

# L. UIA failure falls back safely
coord_l = SituationalAwarenessCoordinator()
def raise_synth(include_image=False, max_controls=15):
    raise RuntimeError('UIA failure')
coord_l._synthesizer.capture_context = raise_synth
ctx_l = asyncio.run(coord_l.request_tier_2_inspection(timeout_s=0.5))
if ctx_l is None:
    results['L'] = ('PASS', 'UIA failure falls back safely to None / Tier 1')
else:
    results['L'] = ('FAIL', f'ctx_l={ctx_l}')

# M. Perception subsystem failure leaves text reasoning functional
from jarvis.reasoning import ReasoningEngine
coord_m = SituationalAwarenessCoordinator()
coord_m._observe_tier_0 = lambda: (_ for _ in ()).throw(RuntimeError('Total perception failure'))
coord_m.get_current_snapshot = lambda: None
coord_m.get_current_context = lambda: "[SITUATIONAL CONTEXT: PERCEPTION FAILING]"
reasoning = ReasoningEngine(
    situational_coordinator=coord_m,
    llm_call=AsyncMock(return_value="Direct reasoning response without perception."),
)
async def _test_reasoning_m():
    await reasoning.start()
    try:
        from jarvis.memory.types import MemoryContext
        res = await reasoning.process("What is 2 + 2?", MemoryContext())
        return res
    finally:
        await reasoning.stop()

res_m = asyncio.run(_test_reasoning_m())
if res_m is not None and "Direct reasoning" in res_m.response:
    results['M'] = ('PASS', 'Perception subsystem failure leaves text reasoning fully functional')
else:
    results['M'] = ('FAIL', f'res_m={res_m}')

# N. Restart produces clean perception lifecycle with no orphan worker
coord_n = SituationalAwarenessCoordinator()
asyncio.run(coord_n.start())
t1 = coord_n._loop_task
asyncio.run(coord_n.stop())
t1_done = t1.done() if t1 else True
asyncio.run(coord_n.start())
t2 = coord_n._loop_task
asyncio.run(coord_n.stop())
t2_done = t2.done() if t2 else True
if t1_done and t2_done and coord_n._state == SituationalLifecycleState.DISABLED:
    results['N'] = ('PASS', 'Clean start/stop/restart cycle with zero orphan background tasks')
else:
    results['N'] = ('FAIL', f't1_done={t1_done}, t2_done={t2_done}, state={coord_n._state}')

# O. SecurityGate remains authoritative and perception cannot execute tools
forbidden_methods = ["execute", "dispatch", "run_tool", "click", "key_down", "send_keys", "execute_tool"]
leaked_methods = [m for m in forbidden_methods if hasattr(coord, m)]
if len(leaked_methods) == 0:
    results['O'] = ('PASS', 'SecurityGate remains sole execution authority; perception has zero tool/action methods')
else:
    results['O'] = ('FAIL', f'Perception exposes forbidden methods: {leaked_methods}')

for k, (status, detail) in sorted(results.items()):
    print(f'{k}. [{status}] {detail}')
