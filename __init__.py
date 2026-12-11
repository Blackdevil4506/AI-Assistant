"""
JARVIS Root Package Initialization.
Ensures that 'jarvis' and 'JARVIS' resolve identically across submodules and tests.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent

# Ensure root directory and parent are on path
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(_ROOT.parent))

# Ensure sys.modules has 'jarvis' pointing to this package
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = sys.modules[__name__]
