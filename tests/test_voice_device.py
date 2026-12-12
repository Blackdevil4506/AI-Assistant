"""Tests for voice/audio_devices.py (auto, hint list, MME 31-char truncation, exclusions)."""
from __future__ import annotations

import sys
from pathlib import Path

_PARENT = str(Path(__file__).resolve().parent.parent.parent)
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)
import JARVIS  # noqa: F401,E402

from jarvis.voice.audio_devices import pick_input_device

_HOSTAPIS = [
    {"name": "MME"},
    {"name": "Windows DirectSound"},
    {"name": "Windows WASAPI"},
    {"name": "Windows WDM-KS"},
]

_DEVICES = [
    {"name": "Microsoft Sound Mapper - Input", "hostapi": 0, "max_input_channels": 2},
    {"name": "Primary Sound Capture Driver", "hostapi": 1, "max_input_channels": 2},
    {"name": "Speakers (2- Realtek(R) Audio)", "hostapi": 0, "max_input_channels": 0},
    {"name": "Microphone Array (2- Realtek(R)"[:31], "hostapi": 0, "max_input_channels": 2},
    {"name": "Microphone Array (2- Realtek(R) Audio)", "hostapi": 1, "max_input_channels": 2},
    {"name": "Microphone Array (2- Realtek(R) Audio)", "hostapi": 2, "max_input_channels": 2},
    {"name": "Microphone Array (2- Realtek(R) Audio)", "hostapi": 3, "max_input_channels": 2},
    {"name": "Headset (Rockerz 558)", "hostapi": 0, "max_input_channels": 1},
    {"name": "Headset (Rockerz 558)", "hostapi": 1, "max_input_channels": 1},
    {"name": "Headset (Rockerz 558)", "hostapi": 2, "max_input_channels": 1},
    {"name": "Headset (Rockerz 558)", "hostapi": 3, "max_input_channels": 1},
    {"name": "Headset (Airdopes Prime 412)", "hostapi": 3, "max_input_channels": 1},
]


def test_auto_laptop_array_picks_directsound():
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="auto", system_default_name="Microphone Array (2- Realtek(R) Audio)") == 4


def test_auto_rockerz_picks_directsound_rockerz():
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="auto", system_default_name="Headset (Rockerz 558)") == 8


def test_auto_mme_truncated_default_matches_directsound():
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="auto", system_default_name="Microphone Array (2- Realtek(R)"[:31]) == 4


def test_hint_priority_list_headset_present_and_absent():
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="Rockerz, Microphone Array") == 8
    no_rockerz = [d for d in _DEVICES if "Rockerz" not in d["name"]]
    assert pick_input_device(no_rockerz, _HOSTAPIS, name_hint="Rockerz, Microphone Array") == 4


def test_hint_only_wdmks_still_returns_it():
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="Airdopes Prime") == 11


def test_explicit_index_wins_and_output_only_falls_through():
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="auto", index=3, system_default_name="Headset (Rockerz 558)") == 3
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="auto", index=2, system_default_name="Headset (Rockerz 558)") == 8


def test_auto_none_default_and_sound_mapper_excluded_and_empty():
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="auto", system_default_name=None) is None
    assert pick_input_device(_DEVICES, _HOSTAPIS, name_hint="Microsoft Sound Mapper") is None
    assert pick_input_device([], _HOSTAPIS, name_hint="auto", system_default_name="Microphone Array (2- Realtek(R) Audio)") is None
