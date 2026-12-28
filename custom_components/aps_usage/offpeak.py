"""Days without on-peak hours on APS time-of-use plans.

From the plan pages and FAQ on aps.com: weekends and the holidays below are off-peak
all day. A holiday on a Saturday moves to Friday, and one on a Sunday to Monday.
Christmas Eve and New Year's Eve only count when they fall on a weekday.
"""

from __future__ import annotations

from datetime import date, timedelta

# Month and day. APS's Farmworkers Day is March 31 (formerly Cesar Chavez Day).
_FIXED = ((1, 1), (3, 31), (6, 19), (7, 4), (11, 11), (12, 25))
_EVES = ((12, 24), (12, 31))
# Month, weekday (Monday is 0) and which one in the month: Martin Luther King Jr.,
# Presidents, Labor, Indigenous Peoples/Columbus and Thanksgiving Day.
_NTH = ((1, 0, 3), (2, 0, 3), (9, 0, 1), (10, 0, 2), (11, 3, 4))


def is_off_peak_day(day: date) -> bool:
    """Return whether the whole day is off-peak."""
    if day.weekday() >= 5 or (day.month, day.day) in (*_FIXED, *_EVES):
        return True
    if day.weekday() == 4:
        tomorrow = day + timedelta(days=1)
        if (tomorrow.month, tomorrow.day) in _FIXED:
            return True
    if day.weekday() == 0:
        yesterday = day - timedelta(days=1)
        if (yesterday.month, yesterday.day) in _FIXED:
            return True
        if day.month == 5 and day.day > 24:  # Memorial Day
            return True
    return (day.month, day.weekday(), (day.day + 6) // 7) in _NTH
