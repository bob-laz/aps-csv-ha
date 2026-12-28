"""Diagnostics for bug reports.

They list what is known to be safe instead of redacting responses, so that a field APS
adds later cannot leak. Usage and amounts are left out too: only whether they are known.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from homeassistant.core import HomeAssistant

from .api import APSUsageData
from .coordinator import APSConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: APSConfigEntry
) -> dict[str, Any]:
    """Return the state of an account, also when its setup is failing."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return {"loaded": False}
    data = coordinator.data or {}
    statistics = coordinator.statistics
    return {
        "loaded": True,
        "last_update_success": coordinator.last_update_success,
        "last_error": _error_types(coordinator.last_exception),
        "api": coordinator.api.summary(),
        "usage": _usage(data["usage"]) if data else None,
        "known_values": {
            key: value not in (None, "")
            for key, value in sorted(data.get("financial", {}).items())
        },
        "hourly_statistics": statistics.summary() if statistics else None,
    }


def _error_types(err: BaseException | None) -> list[str]:
    """Name an error and its causes. Messages can contain values from a response."""
    names = []
    while err:
        names.append(type(err).__name__)
        err = err.__cause__
    return names


def _usage(usage: APSUsageData) -> dict[str, Any]:
    filled = Counter(
        field
        for row in usage.series
        for field, value in row.items()
        if value not in (None, "")
    )
    return {
        "today": usage.today.isoformat(),
        "first_day": min(usage.days).isoformat() if usage.days else None,
        "latest_complete_day": usage.latest_date,
        "days": len(usage.days),
        "shortened_after_timeout": usage.shortened_to is not None,
        "cycle_start_known": usage.cycle_start is not None,
        "days_with_field": dict(sorted(filled.items())),
    }
