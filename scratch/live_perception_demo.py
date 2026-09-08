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

from jarvis.runtime.display_manager import DisplayManager
from jarvis.runtime.window_manager import WindowManager
from jarvis.agent.perception.uia_inspector import UIAInspector
from jarvis.agent.perception.target_resolver import TargetResolver
from jarvis.agent.perception.screen_context import ScreenContextSynthesizer

def main():
    dm = DisplayManager()
    wm = WindowManager()
    uia = UIAInspector()
    resolver = TargetResolver()
    synth = ScreenContextSynthesizer()

    print("=== 1. MONITORS ===")
    for m in dm.enumerate_monitors():
        print(f"Monitor {m.index}: {m.bounds.width}x{m.bounds.height} | DPI: {m.dpi_x} (Scale: {m.scale_factor*100:.0f}%) | Primary: {m.is_primary}")

    print("\n=== 2. WINDOW TOPOLOGY ===")
    wins = wm.enumerate_windows(include_cloaked=False)
    for w in wins:
        safe_title = w.title.encode("ascii", "replace").decode()
        print(f"HWND {w.hwnd}: [{w.process_name}] \"{safe_title}\" | {w.bounds.width}x{w.bounds.height}")

    print("\n=== 3. LIVE UIA INSPECTION ===")
    if wins:
        target_win = wins[0]
        nodes = uia.inspect_hwnd_tree(target_win.hwnd, max_depth=2)
        print(f"Discovered {len(nodes)} UIA nodes under {target_win.process_name} (HWND {target_win.hwnd}):")
        for n in nodes[:5]:
            safe_name = n.name.encode("ascii", "replace").decode()
            print(f"  - [{n.control_type}] \"{safe_name}\" (ID: {n.automation_id})")

    print("\n=== 4. SCREEN CONTEXT COMPACT SUMMARY ===")
    ctx, img = synth.capture_context(include_image=False)
    print(ctx.summary_text.encode("ascii", "replace").decode())
    print(f"Summary Length: {len(ctx.summary_text)} chars (< 500 estimated tokens)")

if __name__ == "__main__":
    main()
