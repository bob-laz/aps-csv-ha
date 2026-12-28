"""Read APS statement and active electric service data without a yearly calendar."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from typing import cast
from zoneinfo import ZoneInfo

from .models import BillDetails, LatestBill, Premise, Service, ServiceList

ARIZONA = ZoneInfo("America/Phoenix")

# Bills can be issued some days after the meter read. A bill much newer than the
# posted read means APS has not posted that cycle's read yet.
MAX_ISSUE_DELAY = timedelta(days=14)

_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\s*([AP]M)?", re.IGNORECASE)


def section[T](value: object, kind: type[T]) -> T:
    """Read part of a response as `kind`, or an empty one if it is not an object."""
    return cast(T, value if isinstance(value, dict) else {})


def rows[T](value: object, kind: type[T]) -> list[T]:
    """Read the objects in a list as `kind`. Anything else in it is left out."""
    if not isinstance(value, list):
        return []
    return [cast(T, row) for row in value if isinstance(row, dict)]


def text(value: object) -> str | None:
    """Read a name or an ID, which may be sent as a number."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    return str(value)


def parse_date(value: object) -> date | None:
    """APS returns ISO service dates and US-formatted payment dates."""
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d", "%m-%d-%Y", "%m/%d/%Y", "%m-%d-%y"):
            try:
                return datetime.strptime(value.strip(), fmt).date()
            except ValueError:
                continue
    return None


def minute_of_day(label: object) -> int | None:
    """Minutes after midnight for a label such as "01:00 AM" or "13:15"."""
    match = _TIME.search(str(label or ""))
    if not match:
        return None
    hour, minute = int(match[1]), int(match[2])
    if match[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match[3].upper() == "PM" else 0)
    return hour * 60 + minute if hour < 24 and minute < 60 else None


def number(value: object) -> float | None:
    """Preserve explicit zeros and reject blanks and non-finite values."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        result = float(value)
    except OverflowError, ValueError:
        return None
    return result if math.isfinite(result) else None


def flag(value: object) -> bool | None:
    """Read bools, Y/N and true/false without treating 'false' as true."""
    return {
        "yes": True,
        "no": False,
        "y": True,
        "n": False,
        "true": True,
        "false": False,
        "1": True,
        "0": False,
    }.get(str(value).strip().lower())


def billing_details(
    response: object, sa_id: str | None, sp_id: str | None, today: date
) -> BillDetails:
    """Match the active service used for usage. Account bills may span services."""
    service_list = section(response, ServiceList)
    services = [
        service
        for premise in rows(service_list.get("premiseDetailsList"), Premise)
        for service in rows(premise.get("sASPDetails"), Service)
        if not service.get("sAEndDate")
    ]
    matches = [
        s
        for s in services
        if sa_id
        and sp_id
        and str(s.get("sAID")) == str(sa_id)
        and str(s.get("sPID")) == str(sp_id)
    ]
    latest = section(service_list.get("latestBillDetails"), LatestBill)
    active = matches[0] if len(matches) == 1 else Service()
    end = parse_date(active.get("billSegmentEndDate"))
    issued = parse_date(latest.get("billDate"))
    days = number(latest.get("billPeriodbillingDays"))
    # Never infer a meter read from the issue date or the usage chart's markers.
    if end and end > today:
        end = None
    # An account-level bill is only a cross-check on a single active service.
    if end and issued and len(services) == 1 and issued - end > MAX_ISSUE_DELAY:
        end = None

    return {
        "bill_segment_end_date": end,
        "service_start": parse_date(active.get("sAStartDate")),
        "rate_plan_start": parse_date(active.get("sARatePlanEffDate")),
        "bill_date": issued,
        "billing_days": int(days) if days and days.is_integer() and days > 0 else None,
        "read_type": text(latest.get("readType")) or None,
        "bill_past_due": flag(latest.get("isBillPastDue")),
        "bill_ready": flag(latest.get("isBillReadyForview")),
        "late_payment_charge_date": parse_date(latest.get("latePayChargeDate")),
        # APS sends 0 when it has no temperature for the bill.
        "bill_average_temperature": number(latest.get("averageTemperature")) or None,
        "bill_beginning_balance": number(latest.get("billBeginingBalanceAmount")),
        "bill_payments": number(latest.get("billTotalPaymentAmount")),
        "bill_adjustments": number(latest.get("billTotalAdjustmentsAmount")),
        "bill_corrections": number(latest.get("billTotalCorrectionsAmount")),
        "bill_charges": number(latest.get("billTotalCurrentChargesAmount")),
        "bill_ending_balance": number(latest.get("billEndingBalanceAmount")),
        "auto_pay_date": parse_date(latest.get("autoPayExtractionDate")),
        "auto_pay_amount": number(latest.get("autoPayAmount")),
    }
