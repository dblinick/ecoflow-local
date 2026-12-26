"""Pure helper functions for EcoFlow Local derived and energy sensors."""

from __future__ import annotations

import math
from typing import Any


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return num


def compute_charging_state(watts_in: Any, watts_out: Any) -> str | None:
    """Return charging state matching ecoflow_cloud semantics."""
    w_in = _to_float(watts_in)
    w_out = _to_float(watts_out)
    if w_in is None and w_out is None:
        return None
    pin = w_in or 0.0
    pout = w_out or 0.0
    diff = pin - pout
    if diff > 1.0:
        return "charging"
    if diff < -1.0:
        return "discharging"
    return "unused"


def compute_power_difference(watts_in: Any, watts_out: Any) -> float | None:
    """Return net power flow in watts (input minus output)."""
    w_in = _to_float(watts_in)
    w_out = _to_float(watts_out)
    if w_in is None or w_out is None:
        return None
    return round(w_in - w_out, 1)


def integrate_trapezoidal_kwh(
    last_watts: float | None,
    last_ts: float | None,
    new_watts: float | None,
    new_ts: float,
) -> float:
    """Compute incremental energy (kWh) via trapezoidal rule between two samples."""
    if last_watts is None or last_ts is None or new_watts is None:
        return 0.0
    dt_sec = new_ts - last_ts
    if dt_sec <= 0:
        return 0.0
    # Clamp negative power readings to zero so TOTAL_INCREASING sensors stay monotonic.
    p0 = max(0.0, last_watts)
    p1 = max(0.0, new_watts)
    avg_kw = ((p0 + p1) / 2.0) / 1000.0
    return avg_kw * (dt_sec / 3600.0)
