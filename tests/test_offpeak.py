"""Offline tests for off-peak days. Usage values are synthetic."""

import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from custom_components.aps_usage.api import USAGE_FIELDS, WEEKDAY_FIELDS, APSUsageData
from custom_components.aps_usage.binary_sensor import FLAGS
from custom_components.aps_usage.models import FinancialData, Reading
from custom_components.aps_usage.offpeak import is_off_peak_day
from custom_components.aps_usage.sensor import DETAILS, APSDetailSensor

WEEKDAY = {"date": "2026-12-23", "totalUsage": 50, **dict.fromkeys(WEEKDAY_FIELDS, 2)}


def usage(day, row, *others):
    return APSUsageData(
        [*others, {"date": day.isoformat(), **row}],
        [],
        "account",
        "a",
        "p",
        "premise",
        "address",
        today=day + timedelta(days=1),
    )


class OffPeakTests(unittest.TestCase):
    def test_weekday_holidays(self):
        def weekdays_off(year):
            days = (date(year, 1, 1) + timedelta(days=n) for n in range(365))
            return [
                f"{d.month}/{d.day}"
                for d in days
                if d.weekday() < 5 and is_off_peak_day(d)
            ]

        # 2026: July 4 is a Saturday, so Friday counts.
        self.assertEqual(
            weekdays_off(2026),
            [
                "1/1",
                "1/19",
                "2/16",
                "3/31",
                "5/25",
                "6/19",
                "7/3",
                "9/7",
                "10/12",
                "11/11",
                "11/26",
                "12/24",
                "12/25",
                "12/31",
            ],
        )
        # 2027: Juneteenth and Christmas are Saturdays, July 4 is a Sunday.
        self.assertEqual(
            weekdays_off(2027),
            [
                "1/1",
                "1/18",
                "2/15",
                "3/31",
                "5/31",
                "6/18",
                "7/5",
                "9/6",
                "10/11",
                "11/11",
                "11/25",
                "12/24",
                "12/31",
            ],
        )

    def test_zero_only_when_the_period_does_not_apply(self):
        blank = {"totalUsage": 28, **dict.fromkeys(WEEKDAY_FIELDS, "")}
        sunday, monday = date(2026, 12, 27), date(2026, 12, 28)
        for data, expected in (
            (usage(sunday, blank, WEEKDAY), 0),
            (usage(monday, blank, WEEKDAY), None),  # not posted yet
            (usage(sunday, {**blank, "totalUsage": ""}, WEEKDAY), None),
            (usage(sunday, blank), None),  # no sign the plan has these
            (usage(sunday, {**blank, **dict.fromkeys(WEEKDAY_FIELDS, 3)}), 3),
        ):
            for field in WEEKDAY_FIELDS:
                with self.subTest(field=field, expected=expected):
                    self.assertEqual(data.yesterday_value(field), expected)
        self.assertIsNone(
            usage(sunday, blank, WEEKDAY).yesterday_value("energyChargeAmt")
        )

    def test_usage_includes_estimated_hours(self):
        day = date(2026, 12, 22)
        row = {
            "totalUsage": "52.80",
            "totalUsageEstimated": "10.77",
            "offPeakUsage": "50.80",
            "offPeakUsageEstimated": "8.02",
            "onPeakUsage": "",
            "onPeakUsageEstimated": "2.75",
            "superOffPeakUsage": "2",
            "superOffPeakUsageEstimated": "",
            "energyChargeAmt": "4",
            "energyChargeAmtEstimated": "1",
        }
        data = usage(day, row, {"date": "2026-12-21", "totalUsage": 10})
        data.cycle_start = date(2026, 12, 21)
        self.assertEqual(data.yesterday_kwh, 63.57)
        self.assertEqual(data.current_cycle_kwh, 73.57)
        self.assertEqual(data.period_kwh(30), 73.57)
        self.assertEqual(data.off_peak_kwh_yesterday, 58.82)
        self.assertEqual(data.on_peak_kwh_yesterday, 2.75)
        self.assertEqual(data.yesterday_value("superOffPeakUsage"), 2)
        self.assertEqual(data.yesterday_value("energyChargeAmt"), 4)
        self.assertEqual(data.yesterday_value("totalUsageEstimated"), 10.77)

    def test_off_peak_day_does_not_enter_cycle_peak(self):
        data = usage(date(2026, 12, 27), {"totalUsage": 28})
        data.cycle_start = date(2026, 12, 27)
        self.assertEqual(data.cycle_peak(), {})

    def test_every_value_shown_is_a_known_field(self):
        # Entities look values up by key, which the type checker cannot follow.
        daily = {d.daily_field for d in DETAILS if d.daily_field}
        daily |= {"hasEstimatedData", "hasMissingData", *USAGE_FIELDS}
        daily |= {f"{field}Estimated" for field in USAGE_FIELDS}
        self.assertLessEqual(daily, Reading.__annotations__.keys())
        keys = {d.key for d in DETAILS if not d.daily_field} | {d.key for d in FLAGS}
        self.assertLessEqual(keys - daily, FinancialData.__annotations__.keys())

    def test_zero_temperature_is_unknown(self):
        description = next(d for d in DETAILS if d.daily_field == "avgTemp")
        for sent, expected in ((0, None), ("0.0", None), ("51", 51)):
            data = usage(date(2026, 12, 27), {"totalUsage": 28, "avgTemp": sent})
            sensor = SimpleNamespace(
                coordinator=SimpleNamespace(data={"usage": data}),
                entity_description=description,
            )
            self.assertEqual(APSDetailSensor.native_value.fget(sensor), expected)
