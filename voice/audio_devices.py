"""Audio input device resolution by explicit index, comma-separated hints, or WASAPI auto-default."""
from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

_DEFAULT_API_ORDER = ("Windows DirectSound", "MME", "Windows WASAPI")
_EXCLUDED_NAMES = ("microsoft sound mapper", "primary sound capture driver")


def _is_excluded(name: str) -> bool:
    low = name.lower()
    return any(ex in low for ex in _EXCLUDED_NAMES)


def _best_by_api(candidates: list[tuple[int, dict[str, Any], str]], api_order: Sequence[str]) -> tuple[int, dict[str, Any], str]:
    non_wdm = [c for c in candidates if c[2] != "Windows WDM-KS"]
    pool = non_wdm if non_wdm else candidates
    order_map = {name: rank for rank, name in enumerate(api_order)}
    return min(pool, key=lambda c: (order_map.get(c[2], len(order_map)), c[0]))


def pick_input_device(
    devices: Sequence[dict[str, Any]],
    hostapis: Sequence[dict[str, Any]],
    name_hint: Optional[str] = "auto",
    index: Optional[int] = None,
    api_order: Sequence[str] = _DEFAULT_API_ORDER,
    system_default_name: Optional[str] = None,
) -> Optional[int]:
    """Select an input-capable sounddevice index (explicit index -> hint list -> auto)."""
    try:
        if index is not None:
            if 0 <= index < len(devices) and devices[index].get("max_input_channels", 0) > 0:
                ha_idx = devices[index].get("hostapi", 0)
                ha_name = hostapis[ha_idx].get("name", "unknown") if 0 <= ha_idx < len(hostapis) else "unknown"
                logger.info(f"Selected input device [{index}] {devices[index].get('name')} ({ha_name}) [reason=explicit]")
                return index
            logger.warning(f"Configured input_device_index={index} has no input channels; falling back")

        hint_str = (name_hint or "").strip()
        if hint_str and hint_str.lower() != "auto":
            for raw_frag in hint_str.split(","):
                frag = raw_frag.strip().lower()
                if not frag:
                    continue
                candidates = []
                for idx, dev in enumerate(devices):
                    if dev.get("max_input_channels", 0) <= 0:
                        continue
                    dname = str(dev.get("name", ""))
                    if _is_excluded(dname) or frag not in dname.lower():
                        continue
                    ha_idx = dev.get("hostapi", 0)
                    ha_name = hostapis[ha_idx].get("name", "") if 0 <= ha_idx < len(hostapis) else ""
                    candidates.append((idx, dev, ha_name))
                if candidates:
                    best_idx, best_dev, best_ha = _best_by_api(candidates, api_order)
                    logger.info(f"Selected input device [{best_idx}] {best_dev.get('name')} ({best_ha}) [reason=hint:{frag}]")
                    return best_idx
            return None

        if not system_default_name:
            return None

        target_low = system_default_name.strip().lower()
        target_31 = target_low[:31]
        candidates = []
        for idx, dev in enumerate(devices):
            if dev.get("max_input_channels", 0) <= 0:
                continue
            dname = str(dev.get("name", ""))
            if _is_excluded(dname):
                continue
            dlow = dname.strip().lower()
            if dlow == target_low or (len(target_31) >= 10 and dlow[:31] == target_31):
                ha_idx = dev.get("hostapi", 0)
                ha_name = hostapis[ha_idx].get("name", "") if 0 <= ha_idx < len(hostapis) else ""
                candidates.append((idx, dev, ha_name))

        if not candidates:
            return None

        best_idx, best_dev, best_ha = _best_by_api(candidates, api_order)
        logger.info(f"Selected input device [{best_idx}] {best_dev.get('name')} ({best_ha}) [reason=auto]")
        return best_idx
    except Exception as exc:
        logger.warning(f"pick_input_device failed ({exc}); using system default")
        return None


def resolve_input_device(cfg: Any) -> Optional[int]:
    """Query sounddevice and resolve the input device index from VoiceConfig."""
    try:
        import sounddevice as sd
        devices = list(sd.query_devices())
        hostapis = list(sd.query_hostapis())
        system_default_name = None
        for ha in hostapis:
            if ha.get("name") == "Windows WASAPI":
                def_in = ha.get("default_input_device", -1)
                if isinstance(def_in, int) and 0 <= def_in < len(devices):
                    system_default_name = devices[def_in].get("name")
                break
        return pick_input_device(
            devices=devices,
            hostapis=hostapis,
            name_hint=getattr(cfg, "input_device_name", "auto"),
            index=getattr(cfg, "input_device_index", None),
            api_order=getattr(cfg, "input_host_api_order", _DEFAULT_API_ORDER),
            system_default_name=system_default_name,
        )
    except Exception as exc:
        logger.warning(f"resolve_input_device failed ({exc}); using system default")
        return None
