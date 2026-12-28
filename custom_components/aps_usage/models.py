"""Types of what APS sends and of what the sensors read.

APS does not document its responses, so a field can be missing or hold anything. The
response types only name the fields this integration reads. Their values are `object`,
so that a type check fails unless they go through a parser in billing.py first.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from .api import APSUsageData

# --- Responses: usage ---------------------------------------------------------------


class Reading(TypedDict, total=False):
    """Usage of a day or of a shorter interval. Blank if the plan has no such period."""

    date: object
    readTime: object
    totalUsage: object
    totalDailyUsage: object
    onPeakUsage: object
    offPeakUsage: object
    superOffPeakUsage: object
    onPeakDemand: object
    onPeakDemandChargeAmt: object
    effRateSchedule: object
    avgTemp: object
    energyChargeAmt: object
    onPeakEnergyChargeAmt: object
    offPeakEnergyChargeAmt: object
    superOffPeakEnergyChargeAmt: object
    energyChargeAmtEstimated: object
    overnightKWHUsageReading: object
    totalUsageEstimated: object
    onPeakUsageEstimated: object
    offPeakUsageEstimated: object
    superOffPeakUsageEstimated: object
    overnightKWHUsageReadingEstimated: object
    hasEstimatedData: object
    hasMissingData: object


class BillCycleDate(TypedDict, total=False):
    """A marker in the usage chart."""

    billCycleDate: object


class UsageResponse(TypedDict, total=False):
    """Daily or hourly usage."""

    series: object
    billCycleDates: object
    periodicity: object


class HourTotal(TypedDict, total=False):
    """An hour in the request that covers a whole year."""

    Dt: object
    Usg: object


class PeakDemand(TypedDict, total=False):
    """The demand peak of a billing cycle."""

    billingDate: object
    peakDemandDate: object
    peakDemandTime: object


# --- Responses: account and bills ---------------------------------------------------


class Service(TypedDict, total=False):
    """A service agreement and its service point."""

    sAID: object
    sPID: object
    sAStartDate: object
    sAEndDate: object
    sARatePlanEffDate: object
    billSegmentEndDate: object
    meterBadgeNumber: object
    premiseAddress: object


class Premise(TypedDict, total=False):
    """An address with its service agreements."""

    premiseID: object
    sASPDetails: object


class LatestBill(TypedDict, total=False):
    """The last bill of the account."""

    billDate: object
    billPeriodbillingDays: object
    readType: object
    isBillPastDue: object
    isBillReadyForview: object
    latePayChargeDate: object
    averageTemperature: object
    billBeginingBalanceAmount: object
    billTotalPaymentAmount: object
    billTotalAdjustmentsAmount: object
    billTotalCorrectionsAmount: object
    billTotalCurrentChargesAmount: object
    billEndingBalanceAmount: object
    autoPayExtractionDate: object
    autoPayAmount: object


class ServiceList(TypedDict, total=False):
    """The account's addresses. The website adds the last bill."""

    premiseDetailsList: object
    latestBillDetails: object


class Balance(TypedDict, total=False):
    """Balance and payments."""

    currentBalance: object
    dueDt: object
    lastPayAmt: object
    lastPayDt: object
    newCharges: object
    latestBillDetails: object


class AutoPay(TypedDict, total=False):
    """AutoPay enrollment, as the website words it."""

    autoPay: object


class Budget(TypedDict, total=False):
    """Budget billing enrollment."""

    isEnrolledInBudget: object


class Account(TypedDict, total=False):
    """Account details, with the names that the website uses."""

    getAccountFinancialDetails: object
    getSASPListByAccountID: object
    getAutoPayDetails: object
    checkAccountOnBudget: object


class BasicAccount(TypedDict, total=False):
    """Enrollments, as the app's request words them."""

    autoPayDetails: object
    isEnrolledInBudget: object


class Profile(TypedDict, total=False):
    """The signed-in user, with the tokens."""

    AccountID: object
    B2C_AccessToken: object
    DueDate: object
    OutstandingBillAmount: object
    PersonId: object
    autoPay: object
    emailAddress: object
    isEnrolledInBudget: object
    refresh_token: object
    userId: object


# --- Responses: optional data -------------------------------------------------------


class BillUsage(TypedDict, total=False):
    """Usage of a past bill."""

    billID: object
    billDate: object
    billCycleEndDate: object
    totalUsg: object


class BillCost(TypedDict, total=False):
    """Cost of a past bill."""

    billId: object
    totalChargeAmt: object


class RatePlan(TypedDict, total=False):
    """What past bills would have cost on a rate plan."""

    billDetailsList: object
    isCurrentRatePlan: object
    rateScheduleCode: object
    rateScheduleDescription: object
    totalBilledAmount: object


class RateComparison(TypedDict, total=False):
    """The rate plans that APS compares."""

    ineligibleReasons: object
    rateComparisonList: object


class Charges(TypedDict, total=False):
    """Cost of the open billing cycle."""

    avgDailyChargeAmt: object
    billingDays: object
    ineligibleReasons: object
    totalChargeAmt: object


class OutageResponse(TypedDict, total=False):
    """A current or past outage, or the message that there is none."""

    activeIncidentCallReply: object
    archivedIncidentCallReply: object
    error: object
    message: object
    returnCode: object


class ActiveIncident(TypedDict, total=False):
    """A current outage."""

    mRID: object
    powerWentOfAt: object


class PastIncidents(TypedDict, total=False):
    """The outages since service began."""

    incident: object


class PastIncident(TypedDict, total=False):
    """A finished outage."""

    period: object


class Period(TypedDict, total=False):
    """When an outage started and ended."""

    start: object
    end: object


# --- What the sensors read ----------------------------------------------------------
# The keys are also the keys of the entities. A key is missing while its request fails.


class CyclePeak(TypedDict, total=False):
    """The highest daily on-peak demand of the open cycle."""

    cycle_peak_demand: float
    cycle_peak_date: date
    cycle_demand_charge: float | None


class BillDetails(TypedDict, total=False):
    """The active service and the last bill."""

    bill_segment_end_date: date | None
    service_start: date | None
    rate_plan_start: date | None
    bill_date: date | None
    billing_days: int | None
    read_type: str | None
    bill_past_due: bool | None
    bill_ready: bool | None
    late_payment_charge_date: date | None
    bill_average_temperature: float | None
    bill_beginning_balance: float | None
    bill_payments: float | None
    bill_adjustments: float | None
    bill_corrections: float | None
    bill_charges: float | None
    bill_ending_balance: float | None
    auto_pay_date: date | None
    auto_pay_amount: float | None


class AccountDetails(BillDetails, total=False):
    """The last bill with the balance, payments and enrollments."""

    account_id: str
    premise_address: str
    last_payment_day: date | None
    auto_pay: bool | None
    budget_billing: bool | None
    new_charges: float | None
    # As APS sends them, because some attributes show them that way
    outstanding_balance: object
    due_date: object
    last_payment_amount: object
    last_payment_date: object


class OptionalValues(TypedDict, total=False):
    """Values from the requests that usage and billing do not depend on."""

    power_outage: bool | None
    last_outage: datetime
    last_outage_duration: int
    cycle_peak_time: datetime
    cycle_charges: float | None
    cycle_daily_cost: float | None
    last_bill_usage: float | None
    year_ago_bill_usage: float | None
    bill_usage_change: float | None
    year_ago_bill_charges: float | None
    bill_charges_change: float | None
    lowest_cost_plan: str | None
    lowest_cost_plan_savings: float


class FinancialData(AccountDetails, CyclePeak, OptionalValues, total=False):
    """Everything but usage."""

    latest_usage_date: date | None
    rate_plan: str | None


class APSData(TypedDict):
    """The coordinator's data."""

    usage: APSUsageData
    financial: FinancialData


# --- Diagnostics --------------------------------------------------------------------


class RequestResult(TypedDict):
    """An HTTP status or the type of an error, never a response."""

    result: int | str
    time: str


class RequestLog(TypedDict):
    """How the requests of one kind went."""

    count: int
    last_not_200: RequestResult | None
    last: NotRequired[RequestResult]
