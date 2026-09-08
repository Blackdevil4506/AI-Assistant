"""
jarvis/agent/perception/uia_inspector.py
────────────────────────────────────────
Windows UI Automation (UIA 3.0) Semantic Tree Inspector.

Provides:
- Direct, native integration with Windows IUIAutomation COM interface
- Clean thread-safe COM apartment management
- Safe, isolated inspection with configurable hard timeouts (prevents hung third-party apps from freezing JARVIS)
- Bounded depth and element count tree traversal
- UIA CacheRequest support for minimal COM IPC roundtrips
- Extraction of Name, ControlType, AutomationId, ClassName, BoundingRectangle,
  IsEnabled, IsOffscreen, and supported ControlPatterns.

Zero synthetic inputs. Zero active mouse/keyboard manipulation. Purely observational.
"""
from __future__ import annotations

import concurrent.futures
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from enum import Enum
import logging
import sys
import time
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# Standard UIA Control Type IDs (UIAutomationClient.h)
UIA_CONTROL_TYPE_NAMES: Dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
    50039: "SemanticZoom",
    50040: "AppBar",
}

# Standard UIA Pattern IDs
UIA_PATTERN_NAMES: Dict[int, str] = {
    10000: "Invoke",
    10001: "Selection",
    10002: "Value",
    10003: "RangeValue",
    10004: "Scroll",
    10005: "ExpandCollapse",
    10006: "Grid",
    10007: "GridItem",
    10008: "MultipleView",
    10009: "Window",
    10010: "SelectionItem",
    10011: "Dock",
    10012: "Table",
    10013: "TableItem",
    10014: "Text",
    10015: "Toggle",
    10016: "Transform",
    10017: "ScrollItem",
    10018: "LegacyIAccessible",
    10019: "ItemContainer",
    10020: "VirtualizedItem",
    10021: "SynchronizedInput",
}


@dataclass(frozen=True)
class UINode:
    """Plain-data, serialized semantic representation of a UI element."""
    node_id: str
    name: str
    control_type: str
    automation_id: str
    class_name: str
    hwnd: int
    bounding_box: Tuple[int, int, int, int]  # (left, top, width, height)
    is_enabled: bool
    is_offscreen: bool
    supported_patterns: List[str]
    depth: int
    children_count: int
    observed_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "name": self.name,
            "control_type": self.control_type,
            "automation_id": self.automation_id,
            "class_name": self.class_name,
            "hwnd": self.hwnd,
            "bounding_box": {
                "left": self.bounding_box[0],
                "top": self.bounding_box[1],
                "width": self.bounding_box[2],
                "height": self.bounding_box[3],
            },
            "is_enabled": self.is_enabled,
            "is_offscreen": self.is_offscreen,
            "supported_patterns": list(self.supported_patterns),
            "depth": self.depth,
            "children_count": self.children_count,
            "observed_at": self.observed_at,
        }


class UIAInspector:
    """
    Subsystem responsible for inspecting Windows UI Automation trees
    with strict isolation, timeouts, and bounded node limits.
    """

    def __init__(self, default_timeout_s: float = 2.5, max_nodes: int = 150) -> None:
        self.default_timeout_s = default_timeout_s
        self.max_nodes = max_nodes

    def inspect_hwnd_tree(
        self,
        hwnd: int,
        max_depth: int = 3,
        timeout_s: Optional[float] = None
    ) -> List[UINode]:
        """
        Extracts semantic UI nodes under the given window handle with timeout isolation.
        Runs COM querying inside a dedicated background worker to prevent hung UI providers
        from deadlocking the calling process.
        """
        if not IS_WINDOWS or not hwnd:
            return []

        timeout = timeout_s or self.default_timeout_s
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(self._worker_inspect_hwnd, hwnd, max_depth, self.max_nodes)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            logger.warning(
                f"[UIAInspector] Inspection of HWND {hwnd} timed out after {timeout}s. "
                "Caller unblocked; orphaned worker will exit when provider responds."
            )
            return []
        except Exception as exc:
            logger.warning(f"[UIAInspector] Inspection of HWND {hwnd} failed: {exc}")
            return []
        finally:
            # shutdown(wait=False) ensures the calling thread never blocks waiting
            # for a deadlocked third-party COM provider.
            executor.shutdown(wait=False)

    @staticmethod
    def _worker_inspect_hwnd(hwnd: int, max_depth: int, max_nodes: int) -> List[UINode]:
        """Runs inside isolated thread with COM CoInitialize / CoUninitialize."""
        import comtypes
        from comtypes import client

        comtypes.CoInitialize()
        try:
            UIAutomationClient = client.GetModule("UIAutomationCore.dll")
            IUIAutomation = UIAutomationClient.IUIAutomation
            CUIAutomation = UIAutomationClient.CUIAutomation
            TreeScope_Children = UIAutomationClient.TreeScope_Children

            uia = client.CreateObject(CUIAutomation, interface=IUIAutomation)

            # Build CacheRequest for batch retrieval
            cache_req = uia.CreateCacheRequest()
            cache_req.AddProperty(UIAutomationClient.UIA_NamePropertyId)
            cache_req.AddProperty(UIAutomationClient.UIA_ControlTypePropertyId)
            cache_req.AddProperty(UIAutomationClient.UIA_AutomationIdPropertyId)
            cache_req.AddProperty(UIAutomationClient.UIA_ClassNamePropertyId)
            cache_req.AddProperty(UIAutomationClient.UIA_BoundingRectanglePropertyId)
            cache_req.AddProperty(UIAutomationClient.UIA_IsEnabledPropertyId)
            cache_req.AddProperty(UIAutomationClient.UIA_IsOffscreenPropertyId)
            cache_req.AddProperty(UIAutomationClient.UIA_NativeWindowHandlePropertyId)

            root_elem = uia.ElementFromHandleBuildCache(hwnd, cache_req)
            if not root_elem:
                return []

            nodes: List[UINode] = []
            queue = [(root_elem, 0)]
            true_cond = uia.CreateTrueCondition()

            while queue and len(nodes) < max_nodes:
                curr_elem, depth = queue.pop(0)

                # Extract cached properties
                try:
                    name = str(curr_elem.CachedName or "")
                except Exception:
                    name = ""

                try:
                    ctype_id = int(curr_elem.CachedControlType or 0)
                    control_type = UIA_CONTROL_TYPE_NAMES.get(ctype_id, f"Control_{ctype_id}")
                except Exception:
                    control_type = "Unknown"

                try:
                    auto_id = str(curr_elem.CachedAutomationId or "")
                except Exception:
                    auto_id = ""

                try:
                    cls_name = str(curr_elem.CachedClassName or "")
                except Exception:
                    cls_name = ""

                try:
                    nhwnd = int(curr_elem.CachedNativeWindowHandle or hwnd)
                except Exception:
                    nhwnd = hwnd

                try:
                    rect_arr = curr_elem.CachedBoundingRectangle
                    # BoundingRectangle returns (left, top, right, bottom) or (left, top, width, height)
                    # UIA COM returns a 4-tuple (l, t, w, h)
                    bbox = (int(rect_arr[0]), int(rect_arr[1]), int(rect_arr[2]), int(rect_arr[3]))
                except Exception:
                    bbox = (0, 0, 0, 0)

                try:
                    enabled = bool(curr_elem.CachedIsEnabled)
                except Exception:
                    enabled = True

                try:
                    offscreen = bool(curr_elem.CachedIsOffscreen)
                except Exception:
                    offscreen = False

                # Supported patterns probe (lightweight)
                patterns: List[str] = []
                for pid, pname in ((10000, "Invoke"), (10002, "Value"), (10015, "Toggle"), (10010, "SelectionItem"), (10004, "Scroll")):
                    try:
                        pat = curr_elem.GetCurrentPattern(pid)
                        if pat:
                            patterns.append(pname)
                    except Exception:
                        pass

                # Query child count if below max depth
                children_count = 0
                if depth < max_depth:
                    try:
                        child_array = curr_elem.FindAllBuildCache(TreeScope_Children, true_cond, cache_req)
                        children_count = child_array.Length if child_array else 0
                        for i in range(children_count):
                            child_node = child_array.GetElement(i)
                            if child_node:
                                queue.append((child_node, depth + 1))
                    except Exception:
                        pass

                node_id = f"node_{nhwnd}_{auto_id or control_type}_{len(nodes)}"

                nodes.append(
                    UINode(
                        node_id=node_id,
                        name=name,
                        control_type=control_type,
                        automation_id=auto_id,
                        class_name=cls_name,
                        hwnd=nhwnd,
                        bounding_box=bbox,
                        is_enabled=enabled,
                        is_offscreen=offscreen,
                        supported_patterns=patterns,
                        depth=depth,
                        children_count=children_count,
                    )
                )

            return nodes

        finally:
            comtypes.CoUninitialize()
