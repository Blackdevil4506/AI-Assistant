"""
JARVIS Top-Level Package Entry Point.
Enables execution via:
    python -m jarvis
"""
from __future__ import annotations

from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent
if str(_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(_ROOT.parent))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_ROOT.name)

from jarvis.runtime.launcher import JARVISLauncher

def main() -> None:
    launcher = JARVISLauncher()
    launcher.run()

if __name__ == "__main__":
    main()
