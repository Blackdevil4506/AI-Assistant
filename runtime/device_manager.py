"""
jarvis/runtime/device_manager.py
────────────────────────────────
Native Windows device and peripheral management subsystem.

Uses Win32 user-mode APIs via ctypes:
- setupapi.dll (SetupDiGetClassDevsW, SetupDiEnumDeviceInfo, etc.)
- kernel32.dll (GetSystemPowerStatus)

Zero raw PowerShell / shell fallback for normal device queries.
Provides structured read-only capabilities with short-lived in-memory caching:
- USB devices
- HID devices
- Audio endpoints
- Serial / COM devices
- Basic device topology
- System power / battery status
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Win32 Constants & Structs ────────────────────────────────────────────────

DIGCF_DEFAULT         = 0x00000001
DIGCF_PRESENT         = 0x00000002
DIGCF_ALLCLASSES      = 0x00000004
DIGCF_PROFILE         = 0x00000008
DIGCF_DEVICEINTERFACE = 0x00000010

SPDRP_DEVICEDESC                  = 0x00000000
SPDRP_HARDWAREID                  = 0x00000001
SPDRP_COMPATIBLEIDS               = 0x00000002
SPDRP_CLASS                       = 0x00000007
SPDRP_CLASSGUID                   = 0x00000008
SPDRP_DRIVER                      = 0x00000009
SPDRP_CONFIGFLAGS                 = 0x0000000A
SPDRP_MFG                         = 0x0000000B
SPDRP_FRIENDLYNAME                = 0x0000000C
SPDRP_LOCATION_INFORMATION        = 0x0000000D
SPDRP_PHYSICAL_DEVICE_OBJECT_NAME = 0x0000000E
SPDRP_BUSNUMBER                   = 0x00000015
SPDRP_BUSTYPEGUID                 = 0x00000013


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("ClassGuid", GUID),
        ("DevInst", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


# ── Windows DLL Bindings ─────────────────────────────────────────────────────

_setupapi: Optional[ctypes.WinDLL] = None
_kernel32: Optional[ctypes.WinDLL] = None

try:
    _setupapi = ctypes.WinDLL("setupapi.dll", use_last_error=True)
    _setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.POINTER(GUID),
        wintypes.LPCWSTR,
        wintypes.HWND,
        wintypes.DWORD,
    ]
    _setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p

    _setupapi.SetupDiEnumDeviceInfo.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(SP_DEVINFO_DATA),
    ]
    _setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL

    _setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(SP_DEVINFO_DATA),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPBYTE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL

    _setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(SP_DEVINFO_DATA),
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL

    _setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    _setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL
except Exception as _e:
    logger.warning(f"[DeviceManager] Failed to load setupapi.dll bindings: {_e}")

try:
    _kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    _kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(SYSTEM_POWER_STATUS)]
    _kernel32.GetSystemPowerStatus.restype = wintypes.BOOL
except Exception as _e:
    logger.warning(f"[DeviceManager] Failed to load kernel32.dll bindings: {_e}")


# ── Data Models ──────────────────────────────────────────────────────────────

@dataclass
class DeviceInfo:
    name: str
    device_class: str
    status: str
    bus: str
    instance_id: str
    location: Optional[str] = None
    hardware_id: Optional[str] = None
    is_connected: bool = True
    device_type: str = "device"  # "peripheral", "controller", "hub", "endpoint", "device"
    endpoint_type: Optional[str] = None  # "render", "capture", "device"

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "name": self.name,
            "class": self.device_class,
            "status": self.status,
            "bus": self.bus,
            "instance_id": self.instance_id,
            "connected": self.is_connected,
            "device_type": self.device_type,
        }
        if self.endpoint_type:
            d["endpoint_type"] = self.endpoint_type
        if self.location:
            d["location"] = self.location
        if self.hardware_id:
            d["hardware_id"] = self.hardware_id
        return d


@dataclass
class PowerStatus:
    ac_line_status: str          # "Online", "Offline", "Unknown"
    battery_flag: str            # "High", "Low", "Critical", "Charging", "NoSystemBattery", "Unknown"
    battery_life_percent: Optional[int]
    battery_life_time_seconds: Optional[int]
    battery_full_life_time_seconds: Optional[int]
    power_saver_active: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ac_line_status": self.ac_line_status,
            "battery_flag": self.battery_flag,
            "battery_life_percent": self.battery_life_percent,
            "battery_life_time_seconds": self.battery_life_time_seconds,
            "battery_full_life_time_seconds": self.battery_full_life_time_seconds,
            "power_saver_active": self.power_saver_active,
        }


# ── Canonical Device Manager ─────────────────────────────────────────────────

class DeviceManager:
    """
    Canonical hardware and peripheral sensing service for JARVIS.
    All operations are read-only, non-mutating (Tier 0).
    Short-lived in-memory cache avoids repetitive SetupAPI enumeration calls.
    """

    CACHE_TTL_S = 3.0

    def __init__(self) -> None:
        self._cache: Dict[str, tuple[float, Any]] = {}

    def _get_cached(self, key: str) -> Optional[Any]:
        if key in self._cache:
            ts, val = self._cache[key]
            if time.time() - ts < self.CACHE_TTL_S:
                return val
        return None

    def _set_cached(self, key: str, val: Any) -> None:
        self._cache[key] = (time.time(), val)

    def _query_property(
        self,
        dev_info_set: Any,
        dev_info_data: SP_DEVINFO_DATA,
        prop_id: int,
    ) -> Optional[str]:
        """Read a string device registry property via SetupDiGetDeviceRegistryPropertyW."""
        if not _setupapi:
            return None
        buf_size = wintypes.DWORD(0)
        _setupapi.SetupDiGetDeviceRegistryPropertyW(
            dev_info_set,
            ctypes.byref(dev_info_data),
            prop_id,
            None,
            None,
            0,
            ctypes.byref(buf_size),
        )
        if buf_size.value == 0:
            return None

        buf = (ctypes.c_byte * buf_size.value)()
        prop_type = wintypes.DWORD(0)
        ok = _setupapi.SetupDiGetDeviceRegistryPropertyW(
            dev_info_set,
            ctypes.byref(dev_info_data),
            prop_id,
            ctypes.byref(prop_type),
            ctypes.cast(buf, wintypes.LPBYTE),
            buf_size.value,
            ctypes.byref(buf_size),
        )
        if not ok:
            return None

        try:
            # Most device properties are REG_SZ or REG_MULTI_SZ (UTF-16 strings)
            raw = bytes(buf)
            text = raw.decode("utf-16le", errors="ignore").split("\x00")[0].strip()
            return text if text else None
        except Exception:
            return None

    def _query_instance_id(
        self,
        dev_info_set: Any,
        dev_info_data: SP_DEVINFO_DATA,
    ) -> str:
        """Read device instance ID via SetupDiGetDeviceInstanceIdW."""
        if not _setupapi:
            return ""
        buf = ctypes.create_unicode_buffer(512)
        required = wintypes.DWORD(0)
        ok = _setupapi.SetupDiGetDeviceInstanceIdW(
            dev_info_set,
            ctypes.byref(dev_info_data),
            buf,
            512,
            ctypes.byref(required),
        )
        return buf.value if ok else ""

    def _classify_usb_device(
        self,
        name: str,
        inst_id: str,
        dev_class: str,
        hw_id: Optional[str] = None,
    ) -> str:
        """
        Classifies a USB device into:
        - 'controller': USB host controller
        - 'hub': Root hub or external hub
        - 'peripheral': True connected peripheral (mouse, keyboard, drive, webcam, audio, etc.)
        """
        name_l = name.lower()
        inst_l = inst_id.lower()
        hw_l = (hw_id or "").lower()

        # 1. Controller detection
        if "host controller" in name_l or "extensible host" in name_l or "ehci" in name_l or "xhci" in name_l:
            return "controller"
        if inst_l.startswith("pci\\") and ("ven_8086" in inst_l or "ven_1022" in inst_l) and dev_class.lower() == "usb":
            return "controller"

        # 2. Hub detection
        if "root hub" in name_l or "root_hub" in inst_l or "usb hub" in name_l:
            return "hub"
        if "hub" in dev_class.lower():
            return "hub"

        # 3. System / virtual bridge exclusion
        if inst_l.startswith("acpi\\") or "acpi" in hw_l:
            return "system_bridge"
        if "composite device" in name_l and ("vid" in inst_l or "vid" in hw_l):
            # Composite device container that hosts multiple peripherals
            return "hub"

        # 4. Otherwise, it is an actual connected USB peripheral
        return "peripheral"

    def get_connected_devices(
        self,
        bus_type: Optional[str] = "USB",
        class_filter: Optional[str] = None,
        bypass_cache: bool = False,
    ) -> Dict[str, Any]:
        """
        Enumerate connected devices using native SetupAPI.

        Parameters:
            bus_type: Filter by bus ('USB', 'PCI', 'HID', or None for all buses).
            class_filter: Filter by device class ('HIDClass', 'AudioEndpoint', 'Ports', etc.).
            bypass_cache: If True, bypass short-lived cache.

        Returns:
            Structured dictionary with connection summary, peripheral count, and device list.
        """
        cache_key = f"devices:{bus_type}:{class_filter}"
        if not bypass_cache:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached

        if not _setupapi:
            return {
                "bus": bus_type or "ALL",
                "connected": False,
                "count": 0,
                "peripheral_count": 0,
                "devices": [],
                "error": "Native SetupAPI library unavailable on this host",
            }

        # Query all present device classes
        flags = DIGCF_PRESENT | DIGCF_ALLCLASSES
        dev_info_set = _setupapi.SetupDiGetClassDevsW(
            None,
            None,
            None,
            flags,
        )

        # INVALID_HANDLE_VALUE on 64-bit is (void*)-1 (0xFFFFFFFFFFFFFFFF)
        if not dev_info_set or dev_info_set == ctypes.c_void_p(-1).value or dev_info_set == 0xFFFFFFFFFFFFFFFF:
            return {
                "bus": bus_type or "ALL",
                "connected": False,
                "count": 0,
                "peripheral_count": 0,
                "devices": [],
                "error": "SetupDiGetClassDevsW failed to open device set",
            }

        devices: List[DeviceInfo] = []
        try:
            dev_info_data = SP_DEVINFO_DATA()
            dev_info_data.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            idx = 0

            while _setupapi.SetupDiEnumDeviceInfo(dev_info_set, idx, ctypes.byref(dev_info_data)):
                idx += 1
                desc = self._query_property(dev_info_set, dev_info_data, SPDRP_DEVICEDESC)
                fname = self._query_property(dev_info_set, dev_info_data, SPDRP_FRIENDLYNAME)
                dev_class = self._query_property(dev_info_set, dev_info_data, SPDRP_CLASS) or "Unknown"
                loc = self._query_property(dev_info_set, dev_info_data, SPDRP_LOCATION_INFORMATION)
                hw_id = self._query_property(dev_info_set, dev_info_data, SPDRP_HARDWAREID)
                inst_id = self._query_instance_id(dev_info_set, dev_info_data)

                # Filter by device class if requested
                if class_filter and dev_class.lower() != class_filter.lower():
                    continue

                # Bus extraction from InstanceId (e.g. "USB\\VID_...", "PCI\\VEN_...", "SWD\\MMDEVAPI\\...")
                bus_prefix = inst_id.split("\\")[0].upper() if "\\" in inst_id else "UNKNOWN"

                # Filter by bus_type if requested
                if bus_type:
                    target_bus = bus_type.upper()
                    if target_bus == "USB":
                        if not (bus_prefix.startswith("USB") or "USB" in (hw_id or "").upper() or dev_class.upper() == "USB"):
                            continue
                    elif target_bus == "HID":
                        if not (bus_prefix == "HID" or dev_class.upper() == "HIDCLASS"):
                            continue
                    elif target_bus == "PCI":
                        if not (bus_prefix == "PCI"):
                            continue
                    elif target_bus != bus_prefix:
                        continue

                display_name = fname or desc or inst_id or "Unknown Device"

                # Classify device type (peripheral vs controller vs hub)
                if bus_type and bus_type.upper() == "USB":
                    dtype = self._classify_usb_device(display_name, inst_id, dev_class, hw_id)
                elif dev_class.upper() == "AUDIOENDPOINT":
                    dtype = "endpoint"
                elif dev_class.upper() == "HIDCLASS":
                    dtype = "peripheral"
                else:
                    dtype = "device"

                devices.append(DeviceInfo(
                    name=display_name,
                    device_class=dev_class,
                    status="OK",
                    bus=bus_prefix,
                    instance_id=inst_id,
                    location=loc,
                    hardware_id=hw_id,
                    is_connected=True,
                    device_type=dtype,
                ))
        finally:
            _setupapi.SetupDiDestroyDeviceInfoList(dev_info_set)

        peripherals = [d for d in devices if d.device_type == "peripheral"]

        result = {
            "bus": bus_type or "ALL",
            "connected": len(devices) > 0,
            "count": len(devices),
            "peripheral_count": len(peripherals),
            "peripherals_connected": len(peripherals) > 0,
            "devices": [d.to_dict() for d in devices],
        }
        self._set_cached(cache_key, result)
        return result

    def inspect_audio_endpoints(self, bypass_cache: bool = False) -> Dict[str, Any]:
        """
        Enumerate audio endpoints (render/capture) and physical audio devices via SetupAPI.
        Accurately distinguishes:
        - 'render' endpoint (Speakers, Headphones - MMDEVAPI {0.0.0...})
        - 'capture' endpoint (Microphone - MMDEVAPI {0.0.1...})
        - 'physical_device' (Audio controller / codec hardware)
        """
        cache_key = "audio_endpoints"
        if not bypass_cache:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached

        audio_res = self.get_connected_devices(bus_type=None, class_filter="AudioEndpoint", bypass_cache=True)
        media_res = self.get_connected_devices(bus_type=None, class_filter="MEDIA", bypass_cache=True)

        endpoints = []
        physical_devices = []
        seen_ids = set()

        # 1. Process true Windows Audio Endpoints (MMDEVAPI)
        for d in audio_res.get("devices", []):
            inst = d.get("instance_id", "")
            if inst not in seen_ids:
                seen_ids.add(inst)
                d_copy = dict(d)
                d_copy["device_type"] = "endpoint"
                # MMDEVAPI format: {0.0.0.00000000} = Render, {0.0.1.00000000} = Capture
                if "{0.0.0." in inst or "speaker" in d["name"].lower() or "headphone" in d["name"].lower():
                    d_copy["endpoint_type"] = "render"
                elif "{0.0.1." in inst or "mic" in d["name"].lower():
                    d_copy["endpoint_type"] = "capture"
                else:
                    d_copy["endpoint_type"] = "endpoint"
                endpoints.append(d_copy)

        # 2. Process physical audio adapter devices (MEDIA)
        for d in media_res.get("devices", []):
            inst = d.get("instance_id", "")
            if inst not in seen_ids:
                seen_ids.add(inst)
                d_copy = dict(d)
                d_copy["device_type"] = "physical_device"
                d_copy["endpoint_type"] = "device"
                physical_devices.append(d_copy)

        render_count = sum(1 for e in endpoints if e.get("endpoint_type") == "render")
        capture_count = sum(1 for e in endpoints if e.get("endpoint_type") == "capture")

        result = {
            "bus": "Audio",
            "connected": len(endpoints) > 0,
            "endpoint_count": len(endpoints),
            "render_endpoint_count": render_count,
            "capture_endpoint_count": capture_count,
            "physical_device_count": len(physical_devices),
            "endpoints": endpoints,
            "physical_devices": physical_devices,
        }
        self._set_cached(cache_key, result)
        return result

    def inspect_serial_ports(self, bypass_cache: bool = False) -> Dict[str, Any]:
        """
        Enumerate serial / COM ports (e.g. USB-to-Serial, COM1).
        Filter class: 'Ports'.
        """
        cache_key = "serial_ports"
        if not bypass_cache:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached

        res = self.get_connected_devices(bus_type=None, class_filter="Ports", bypass_cache=True)
        result = {
            "bus": "Serial",
            "connected": res.get("connected", False),
            "count": res.get("count", 0),
            "ports": res.get("devices", []),
        }
        self._set_cached(cache_key, result)
        return result

    def inspect_hid_devices(self, bypass_cache: bool = False) -> Dict[str, Any]:
        """
        Enumerate Human Interface Devices (keyboards, mice, gamepads, digitizers).
        Filter class: 'HIDClass'.
        """
        cache_key = "hid_devices"
        if not bypass_cache:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached

        res = self.get_connected_devices(bus_type=None, class_filter="HIDClass", bypass_cache=True)
        result = {
            "bus": "HID",
            "connected": res.get("connected", False),
            "count": res.get("count", 0),
            "devices": res.get("devices", []),
        }
        self._set_cached(cache_key, result)
        return result

    def get_system_power_status(self, bypass_cache: bool = False) -> Dict[str, Any]:
        """
        Read system battery and AC power status via Kernel32 GetSystemPowerStatus.
        """
        cache_key = "power_status"
        if not bypass_cache:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached

        if not _kernel32:
            return {"error": "Native kernel32.dll library unavailable"}

        sps = SYSTEM_POWER_STATUS()
        if not _kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            return {"error": "GetSystemPowerStatus call failed"}

        # Decode ACLineStatus
        ac_map = {0: "Offline", 1: "Online", 255: "Unknown"}
        ac_status = ac_map.get(sps.ACLineStatus, f"Unknown ({sps.ACLineStatus})")

        # Decode BatteryFlag
        # 1 = High, 2 = Low, 4 = Critical, 8 = Charging, 128 = No system battery, 255 = Unknown
        b_flags = []
        if sps.BatteryFlag == 128:
            b_flags.append("NoSystemBattery")
        elif sps.BatteryFlag == 255:
            b_flags.append("Unknown")
        else:
            if sps.BatteryFlag & 1:
                b_flags.append("High")
            if sps.BatteryFlag & 2:
                b_flags.append("Low")
            if sps.BatteryFlag & 4:
                b_flags.append("Critical")
            if sps.BatteryFlag & 8:
                b_flags.append("Charging")
        b_flag_str = "|".join(b_flags) if b_flags else "Standard"

        pct = None if sps.BatteryLifePercent == 255 else int(sps.BatteryLifePercent)
        life_time = None if sps.BatteryLifeTime == 0xFFFFFFFF else int(sps.BatteryLifeTime)
        full_time = None if sps.BatteryFullLifeTime == 0xFFFFFFFF else int(sps.BatteryFullLifeTime)
        power_saver = bool(sps.SystemStatusFlag == 1)

        status = PowerStatus(
            ac_line_status=ac_status,
            battery_flag=b_flag_str,
            battery_life_percent=pct,
            battery_life_time_seconds=life_time,
            battery_full_life_time_seconds=full_time,
            power_saver_active=power_saver,
        )
        res = status.to_dict()
        self._set_cached(cache_key, res)
        return res


# Global singleton instance
_device_manager: Optional[DeviceManager] = None


def get_device_manager() -> DeviceManager:
    """Canonical factory / singleton accessor for DeviceManager."""
    global _device_manager
    if _device_manager is None:
        _device_manager = DeviceManager()
    return _device_manager
