"""Tests for EcoFlow Local derived and energy sensor helpers."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components" / "ecoflow_local")
)

from helpers import (
    compute_charging_state,
    compute_power_difference,
    integrate_trapezoidal_kwh,
)


def test_compute_charging_state() -> None:
    assert compute_charging_state(None, None) is None
    assert compute_charging_state(450, 300) == "charging"
    assert compute_charging_state(100, 300) == "discharging"
    assert compute_charging_state(300, 300) == "unused"
    assert compute_charging_state(300.5, 300) == "unused"


def test_compute_power_difference() -> None:
    assert compute_power_difference(None, 100) is None
    assert compute_power_difference(371, 320) == 51.0
    assert compute_power_difference(0, 125.5) == -125.5


def test_integrate_trapezoidal_kwh() -> None:
    # First sample returns 0.
    assert integrate_trapezoidal_kwh(None, None, 1000.0, 10.0) == 0.0
    # 1000 W constant over 1 hour = 1.0 kWh.
    assert integrate_trapezoidal_kwh(1000.0, 0.0, 1000.0, 3600.0) == pytest.approx(1.0)
    # Ramp from 0 W to 1000 W over 30 minutes = 0.25 kWh.
    assert integrate_trapezoidal_kwh(0.0, 0.0, 1000.0, 1800.0) == pytest.approx(0.25)
    # Non-increasing timestamp yields 0.
    assert integrate_trapezoidal_kwh(500.0, 100.0, 500.0, 100.0) == 0.0
    # Negative watts clamped to 0 for monotonic energy counters.
    assert integrate_trapezoidal_kwh(-50.0, 0.0, -10.0, 3600.0) == 0.0
