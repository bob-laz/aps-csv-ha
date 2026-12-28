"""API Client for APS Usage — reverse-engineered from apsconsumerapp APK."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import urllib.parse
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, date, datetime, timedelta

import aiohttp
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from .billing import (
    ARIZONA,
    billing_details,
    flag,
    number,
    parse_date,
    rows,
    section,
    text,
)
from .const import MAX_DAYS_PER_REQUEST
from .models import (
    Account,
    AccountDetails,
    AutoPay,
    Balance,
    BasicAccount,
    BillCost,
    BillCycleDate,
    BillUsage,
    Budget,
    Charges,
    CyclePeak,
    HourTotal,
    PeakDemand,
    Premise,
    Profile,
    RateComparison,
    Reading,
    RequestLog,
    RequestResult,
    Service,
    ServiceList,
    UsageResponse,
)
from .offpeak import is_off_peak_day

_LOGGER = logging.getLogger(__name__)

# RSA-2048 public key from aps-apscom.js (used by JSEncrypt for login)
APS_PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAgUhnZn9KwG21odw0+4Jf
Ie/pdOd+Ry8sdxn4tnmkfZJZ8/5xV31Zi6QqIxoiOQrdROyJaDBtbv0KGS68Yfim
gqOpD9873Yp+PhN+VhurJsVX8a2UibdvrPIDOhe5+9Z/BPd5TeEhMK59Hvm7Z+pn
lFObF9DMGxfbUDUCU37lHkkz3rJONaPMXdUSJFGL+6VwFNCkj7tmusgQsLLzCOsx
miMgGOI+Wk1Nx9vCDOu9f9TaznrqTc9sFk/2dOQULDg7VQoeFoF8PjrZG3eEVZG
XFRaJBG+4mX4Vercms2J8u1NIeFdFeTjuo+nAiDsc0z4J9g3gVPC+k2080EBkqHw
ycwIDAQAB
-----END PUBLIC KEY-----"""

# From BuildConfig.java in com.aps.apsconsumerapp APK
OCP_APIM_KEY = "d2e9aafca6d546cd9097a3e3072cd7a5"

# Must match a real Chrome UA to pass Imperva WAF on aps.com
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

# APS Sitecore web API base
SITECORE_BASE = "https://www.aps.com"
LOGIN_URL = f"{SITECORE_BASE}/api/sitecore/SitecoreReactApi/UserAuthentication"
USER_DETAILS_URL = f"{SITECORE_BASE}/api/sitecore/sitecorereactapi/GetAllUserDetails"
# Stop using a token this long before it expires.
TOKEN_MARGIN = timedelta(minutes=5)
# Renews the token. APS's tokens do not name their sign-in policy, so the address is
# fixed. The refresh token is only ever sent here.
TOKEN_URL = (
    "https://apsprodb2c.b2clogin.com/5717c6c9-1093-4a33-bc66-7cd6fa475017/"
    "b2c_1a_apsloginropc/oauth2/v2.0/token"
)

# APS leaves estimated hours out of these and sends them as "<field>Estimated".
# Its website adds the two together.
USAGE_FIELDS = (
    "totalUsage",
    "onPeakUsage",
    "offPeakUsage",
    "superOffPeakUsage",
    "overnightKWHUsageReading",
)

# Periods and demand that only exist on days with on-peak hours.
WEEKDAY_FIELDS = (
    "onPeakUsage",
    "superOffPeakUsage",
    "onPeakDemand",
    "onPeakDemandChargeAmt",
)

# mobi.aps.com — daily usage charges (GET with query params, discovered from Dashboard.js)
DAILY_USAGE_URL = "https://mobi.aps.com/ccb-billing/v1/getdailyusagecharges"
HOURLY_USAGE_URL = "https://mobi.aps.com/ccb-billing/v1/gethourlyusagecharges"
# Total usage per hour for up to a year. A read, although it is a POST.
HOURLY_RANGE_URL = "https://mobi.aps.com/customeraccountservices/v1/getsimpleusagedata"
HOURLY_RANGE_TIMEOUT_SECONDS = 150
# Demand peak of the billing cycle that contains a date. Also a read.
PEAK_DEMAND_URL = "https://mobi.aps.com/ccb-billing/v1/getbilledpeakdemandsbydates"
# The account details in GetAllUserDetails, for a token instead of a web session
ACCOUNT_DASHBOARD_URL = (
    "https://mobi.aps.com/customeraccountservices/v1/GetAccountDetailsDashboard"
)
BILL_HISTORY_URL = (
    "https://mobi.aps.com/customerhistoryservices/v1/getbilledusagehistory"
)
# Cost of past bills. Also a read, although it is a POST.
BILL_COSTS_URL = "https://mobi.aps.com/customerhistoryservices/v1/billandbudgetinfo"
CHARGES_URL = "https://mobi.aps.com/ccb-billing/v1/getestimatedcharges"
RATE_COMPARE_URL = "https://mobi.aps.com/ccb-billing/v1/getresidentialratecompare"
OUTAGE_URL = "https://mobi.aps.com/customerworkmgmtadmsservices/v1/getactiveincidents"
PAST_OUTAGES_URL = (
    "https://mobi.aps.com/customerworkmgmtadmsservices/v1/getarchivedincidents"
)

# Requests that the usage and billing sensors do not depend on
OPTIONAL_TIMEOUT_SECONDS = 30

# CSS_USER constant from Accounts/Dashboard.js bundle
CSS_USER = "APSCOM"


def _encrypt_password(password: str) -> str:
    """Encrypt password with APS RSA public key (PKCS#1 v1.5, same as JSEncrypt)."""
    public_key = serialization.load_pem_public_key(APS_PUBLIC_KEY.encode("utf-8"))
    assert isinstance(public_key, RSAPublicKey)
    encrypted = public_key.encrypt(password.encode("utf-8"), padding.PKCS1v15())
    return base64.b64encode(encrypted).decode("utf-8")


def _token_claims(token: str) -> dict[str, object]:
    """Read a JWT's claims without verifying it."""
    try:
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except IndexError, ValueError, AttributeError:
        return {}
    return claims if isinstance(claims, dict) else {}


def _token_expiry(token: str) -> datetime | None:
    """Return when a JWT expires."""
    expiry = number(_token_claims(token).get("exp"))
    try:
        return None if expiry is None else datetime.fromtimestamp(expiry, UTC)
    except ValueError, OverflowError, OSError:
        return None


def _inner(data: object, *keys: str) -> object:
    """Return what is inside the nested objects that APS wraps its responses in."""
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _account(data: object) -> Account:
    """Unwrap the website's account details."""
    return section(
        _inner(data, "getAccountDetailsResponse", "getAccountDetailsRes"), Account
    )


def _unwrap(status: int, data: object, *keys: str) -> dict[str, object]:
    """Return the inner part of an optional response, or raise if it is an error."""
    if status != 200:
        raise APSApiError(f"APS API returned HTTP {status}")
    data = _inner(data, *keys)
    if not isinstance(data, dict):
        raise APSApiError(f"{keys[-1] if keys else 'response'} missing")
    # APS can report an error with HTTP 200.
    if str(data.get("returnCode") or "").strip():
        raise APSApiError("APS answered with a return code")
    return data


def _required_rows[T](data: dict[str, object], key: str, kind: type[T]) -> list[T]:
    """Return a list from an optional response, or raise if it is missing."""
    value = data.get(key)
    if not isinstance(value, list):
        raise APSApiError(f"{key} missing")
    return rows(value, kind)


def _cookie_lifetimes(*responses: aiohttp.ClientResponse) -> dict[str, str]:
    """Return cookie names and expiry settings, never their values."""
    return {
        name: cookie["max-age"] or cookie["expires"] or "session"
        for resp in responses
        for name, cookie in resp.cookies.items()
    }


def account_key(account_id: object) -> str:
    """Stable per account, for IDs that must not contain the account number."""
    return hashlib.sha256(str(account_id).encode()).hexdigest()[:8]


class APSAuthError(Exception):
    """Raised when APS authentication fails."""


class APSInvalidCredentials(APSAuthError):
    """Raised only when APS itself rejects the username or password."""


class APSApiError(Exception):
    """Raised when the APS usage API fails or cannot be reached."""


class APSTooMuchData(APSApiError):
    """Raised when APS needs too long to answer, and less data may work."""


class APSUsageData:
    """Container for parsed daily usage data."""

    def __init__(
        self,
        series: list[Reading],
        bill_cycle_dates: list[BillCycleDate],
        account_id: str,
        sa_id: str | None,
        sp_id: str | None,
        premise_id: str,
        premise_address: str,
        today: date | None = None,
        shortened_to: date | None = None,
    ) -> None:
        self.today = today or datetime.now(ARIZONA).date()
        self.days = {
            day: row
            for row in series
            if isinstance(row, dict)
            and (day := parse_date(row.get("date"))) is not None
        }
        self.series = [self.days[day] for day in sorted(self.days)]
        self.cycle_start: date | None = None
        # First day asked for, if APS could not deliver the full range
        self.shortened_to = shortened_to
        self.bill_cycle_dates = bill_cycle_dates or []
        self.account_id = account_id
        self.sa_id = sa_id
        self.sp_id = sp_id
        self.premise_id = premise_id
        self.premise_address = premise_address

    @property
    def yesterday(self) -> Reading:
        """Never borrow a different day's reading if APS omits a period."""
        return self.days.get(self.today - timedelta(days=1), {})

    @staticmethod
    def reading(row: Reading, field: str) -> float | None:
        """Return a daily value. Usage includes the hours APS estimated."""
        value = number(row.get(field))
        if field in USAGE_FIELDS:
            estimate = number(row.get(f"{field}Estimated"))
            if estimate is not None:
                return round((value or 0.0) + estimate, 2)
        return value

    def yesterday_value(self, field: str) -> float | None:
        """Return a reading, or zero for a period an off-peak day does not have.

        Blank stays unknown when APS has posted no usage for the day, and when no day
        has the field, because the plan may not have that period or charge.
        """
        value = self.reading(self.yesterday, field)
        if (
            value is None
            and field in WEEKDAY_FIELDS
            and self.yesterday_kwh is not None
            and is_off_peak_day(self.today - timedelta(days=1))
            and any(self.reading(row, field) is not None for row in self.series)
        ):
            return 0.0
        return value

    @staticmethod
    def total(row: Reading) -> float | None:
        value = APSUsageData.reading(row, "totalUsage")
        return value if value is not None else number(row.get("totalDailyUsage"))

    @property
    def yesterday_kwh(self) -> float | None:
        return self.total(self.yesterday)

    @property
    def today_kwh(self) -> float | None:
        return self.total(self.days.get(self.today, {}))

    @property
    def current_bill_cycle_start(self) -> str | None:
        """The last confirmed APS meter-read boundary, not a scheduled date."""
        return self.cycle_start.isoformat() if self.cycle_start else None

    @property
    def current_cycle_kwh(self) -> float | None:
        """Sum daily estimates from the confirmed boundary, inclusive."""
        if not self.cycle_start or not self.days or self.cycle_start < min(self.days):
            return None
        return self._sum(self.cycle_start, self.today)

    def _sum(self, start: date, end: date) -> float | None:
        """Sum reported kWh over a daily window, including both dates."""
        readings = [
            value
            for day, row in self.days.items()
            if start <= day <= end and (value := self.total(row)) is not None
        ]
        return round(sum(readings), 2) if readings else None

    @property
    def latest_date(self) -> str | None:
        """Most recent complete day with reported usage, including zero.

        Never today: its row holds only the hours posted so far, although APS does
        not mark them as incomplete.
        """
        return max(
            (
                day.isoformat()
                for day, row in self.days.items()
                if day < self.today and self.total(row) is not None
            ),
            default=None,
        )

    @property
    def on_peak_kwh_yesterday(self) -> float | None:
        return self.yesterday_value("onPeakUsage")

    @property
    def off_peak_kwh_yesterday(self) -> float | None:
        return self.yesterday_value("offPeakUsage")

    def cycle_peak(self) -> CyclePeak:
        """Return the largest reported daily on-peak demand and its own charge."""
        if not self.cycle_start or not self.days or self.cycle_start < min(self.days):
            return {}
        peaks = [
            (kw, day)
            for day, row in self.days.items()
            if self.cycle_start <= day < self.today
            and (kw := number(row.get("onPeakDemand"))) is not None
        ]
        if not peaks:
            return {}
        kw, day = max(peaks, key=lambda pair: (pair[0], -pair[1].toordinal()))
        return {
            "cycle_peak_demand": kw,
            "cycle_peak_date": day,
            "cycle_demand_charge": number(self.days[day].get("onPeakDemandChargeAmt")),
        }

    def period_kwh(self, days: int) -> float | None:
        """Total kWh over the N days through the last complete one.

        Counting back from today would drop a day until APS posts yesterday.
        """
        end = parse_date(self.latest_date)
        if not end:
            return None
        start = end - timedelta(days=days - 1)
        if self.shortened_to and start < self.shortened_to:
            return None
        return self._sum(start, end)


class APSUsageAPI:
    """APS Usage API — uses web B2C token with mobi.aps.com billing endpoints."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._b2c_access_token: str | None = None
        self._token_expiry: datetime | None = None
        self._refresh_token: str | None = None
        # Hourly statistics run beside the sensors and share the token.
        self._auth_lock = asyncio.Lock()
        # Whether the aps.com session behind GetAllUserDetails is still usable
        self._web_session = False
        self._profile: Profile = {}
        self._account_id: str | None = None
        self._email: str | None = None
        # Active service agreement details (from getSASPListByAccountID)
        self._sa_id: str | None = None
        self._sp_id: str | None = None
        self._premise_id: str | None = None
        self._premise_address: str | None = None
        self._premises: list[Premise] = []
        self._service: Service = {}
        # How each request went, for diagnostics
        self._requests: dict[str, RequestLog] = {}

    def _record(self, name: str, result: int | str) -> None:
        """Remember an HTTP status or the type of an error, never a response."""
        last: RequestResult = {
            "result": result,
            "time": datetime.now(UTC).isoformat(),
        }
        seen = self._requests.setdefault(name, {"count": 0, "last_not_200": None})
        seen["count"] += 1
        seen["last"] = last
        if result != 200:
            seen["last_not_200"] = last

    @asynccontextmanager
    async def _recorded(
        self, name: str, request: AbstractAsyncContextManager[aiohttp.ClientResponse]
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """Make a request and record how it went, also when there is no response."""
        result: int | str = "no response"
        try:
            async with request as resp:
                result = resp.status
                yield resp
        except (aiohttp.ClientError, TimeoutError) as err:
            if not isinstance(err, aiohttp.ClientResponseError):
                result = type(err).__name__
            raise
        finally:
            self._record(name, result)

    def summary(self) -> dict[str, object]:
        """Describe the connection without anything that identifies the account."""
        premises = rows(self._premises, Premise)
        agreements = [
            service
            for premise in premises
            for service in rows(premise.get("sASPDetails"), Service)
        ]
        return {
            "requests": self._requests,
            "token_valid": self._token_expiry is not None
            and datetime.now(UTC) < self._token_expiry,
            "has_refresh_token": bool(self._refresh_token),
            "billing_from_website": self._web_session,
            "premises": len(premises),
            "service_agreements": len(agreements),
            "active_service_agreements": sum(
                bool(service.get("sAID")) and not service.get("sAEndDate")
                for service in agreements
            ),
        }

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    async def authenticate(self) -> None:
        """Login to APS and obtain B2C access token + account/SASP details.

        Flow (reverse-engineered from aps-apscom.js + apsconsumerapp APK):
        1. POST UserAuthentication with RSA-encrypted password
        2. GET the redirectUrl to establish session cookies
        3. GET GetAllUserDetails → B2C_AccessToken + account/SASP data
        """
        encrypted_pw = _encrypt_password(self._password)
        _LOGGER.debug("APS: Authenticating user")

        # Step 1: Login
        async with self._recorded(
            "sign_in",
            self._session.post(
                LOGIN_URL,
                json={"username": self._username, "password": encrypted_pw},
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/plain, */*",
                    "Origin": SITECORE_BASE,
                    "Referer": f"{SITECORE_BASE}/en/Authorization/Login",
                    "User-Agent": _USER_AGENT,
                },
            ),
        ) as resp:
            raw = await resp.text()
            try:
                data = json.loads(raw)
            except ValueError:
                data = None
            if not isinstance(data, dict):
                raise APSAuthError(
                    f"Login blocked/failed (HTTP {resp.status}). "
                    "APS may be rate-limiting — try again in a few minutes."
                )
            # Names and expiry only: this shows whether APS offers a refresh token.
            _LOGGER.debug(
                "APS: Login HTTP %s fields=%s claims=%s cookies=%s",
                resp.status,
                sorted(data),
                sorted(data["Claims"]) if isinstance(data.get("Claims"), dict) else [],
                _cookie_lifetimes(resp),
            )

        # Only a clear answer blames the password: it stops polling. Rate limits
        # (429) and server errors are retried whatever the body says.
        if data.get("isLoginSuccess") is False and resp.status in (200, 400, 401, 403):
            raise APSInvalidCredentials("APS rejected the username or password")
        if resp.status != 200 or not data.get("isLoginSuccess"):
            raise APSAuthError(f"APS login failed (HTTP {resp.status})")

        redirect_url = (
            text(data.get("redirectUrl"))
            or f"{SITECORE_BASE}/en/Residential/Account/Overview/Dashboard"
        )

        # Step 2: Follow redirect to establish server-side session
        async with self._recorded(
            "sign_in_session",
            self._session.get(
                redirect_url,
                headers={
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.9",
                    "Referer": f"{SITECORE_BASE}/en/Authorization/Login",
                    "User-Agent": _USER_AGENT,
                },
                allow_redirects=True,
            ),
        ) as resp:
            _LOGGER.debug(
                "APS: Session established (HTTP %s) cookies=%s",
                resp.status,
                _cookie_lifetimes(*resp.history, resp),
            )

        # Step 3: Get all user details (token + SASP data)
        await self._fetch_user_details()
        self._web_session = True

    async def _fetch_user_details(self) -> None:
        """Call GetAllUserDetails and extract token, account ID, and active SASP."""
        async with self._recorded(
            "GetAllUserDetails",
            self._session.get(
                USER_DETAILS_URL,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/plain, */*",
                    "Referer": f"{SITECORE_BASE}/en/Residential/Account/Overview/Dashboard",
                    "User-Agent": _USER_AGENT,
                },
            ),
        ) as resp:
            raw = await resp.text()
            _LOGGER.debug(
                "APS: GetAllUserDetails HTTP %s len=%d", resp.status, len(raw)
            )

        if not raw or not raw.strip():
            raise APSAuthError("GetAllUserDetails returned empty response.")

        try:
            full: object = json.loads(raw.lstrip("\ufeff"))
        except json.JSONDecodeError as err:
            raise APSAuthError("APS account response was not JSON") from err

        details = _inner(full, "Details")
        profile = section(_inner(details, "profileData"), Profile)

        if not profile:
            raise APSAuthError(
                "profileData missing from GetAllUserDetails. "
                f"Keys: {list(details) if isinstance(details, dict) else []}"
            )

        token = text(profile.get("B2C_AccessToken"))
        if not token:
            raise APSAuthError(
                "B2C_AccessToken not in profileData. Keys: " + str(list(profile.keys()))
            )
        if token.lower().startswith("bearer "):
            token = token[7:]
        expiry = _token_expiry(token) or datetime.now(UTC) + timedelta(hours=1)

        _LOGGER.debug(
            "APS: Profile fields=%s token expires=%s refresh_token filled=%s",
            sorted(profile),
            expiry,
            bool(profile.get("refresh_token")),
        )
        if expiry <= datetime.now(UTC):
            raise APSAuthError("APS returned an expired token.")

        self._b2c_access_token = token
        self._token_expiry = expiry - TOKEN_MARGIN
        self._refresh_token = text(profile.get("refresh_token")) or None
        self._profile = profile
        self._account_id = text(profile.get("AccountID"))
        self._email = text(profile.get("emailAddress"))

        account = _account(_inner(details, "AccountDetails"))
        services = section(account.get("getSASPListByAccountID"), ServiceList)
        self._select_service(rows(services.get("premiseDetailsList"), Premise))

    def _select_service(self, premise_list: list[Premise]) -> None:
        """Choose the active service agreement, which has no end date."""
        self._premises = premise_list
        self._sa_id = None
        self._sp_id = None
        self._premise_id = None
        self._premise_address = None
        self._service = {}

        for premise in premise_list:
            for sasp in rows(premise.get("sASPDetails"), Service):
                # Solar production meters have no agreement ID and no end date.
                if not sasp.get("sAID"):
                    continue
                sa_end = sasp.get("sAEndDate", "")
                if not sa_end:  # Empty end date = currently active
                    self._service = sasp
                    self._sa_id = text(sasp.get("sAID"))
                    self._sp_id = text(sasp.get("sPID"))
                    self._premise_id = text(premise.get("premiseID"))
                    self._premise_address = text(sasp.get("premiseAddress"))
                    break
            if self._sa_id:
                break

        if not self._sa_id:
            # Fallback: take first SASP regardless of end date
            for premise in premise_list:
                for sasp in rows(premise.get("sASPDetails"), Service):
                    if not sasp.get("sAID"):
                        continue
                    self._service = sasp
                    self._sa_id = text(sasp.get("sAID"))
                    self._sp_id = text(sasp.get("sPID"))
                    self._premise_id = text(premise.get("premiseID"))
                    self._premise_address = text(sasp.get("premiseAddress"))
                    break
                if self._sa_id:
                    break

    async def _ensure_authenticated(self) -> None:
        """Ensure the token is valid. Sign in only if it cannot be refreshed."""
        async with self._auth_lock:
            if (
                self._b2c_access_token
                and self._token_expiry
                and datetime.now(UTC) < self._token_expiry
            ):
                return
            if self._refresh_token:
                try:
                    await self._refresh()
                    _LOGGER.debug("APS: Token refreshed without signing in")
                    return
                except (APSAuthError, aiohttp.ClientError, TimeoutError) as err:
                    _LOGGER.debug("APS: Refresh failed (%s), signing in again", err)
            await self.authenticate()

    async def _refresh(self) -> None:
        """Exchange the refresh token for a new access token."""
        claims = _token_claims(self._b2c_access_token or "")
        client_id = text(claims.get("azp")) or text(claims.get("aud"))
        if not self._refresh_token or not client_id:
            raise APSAuthError("missing refresh details")
        async with self._recorded(
            "token_refresh",
            self._session.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": self._refresh_token,
                },
                headers={"Accept": "application/json"},
                allow_redirects=False,
            ),
        ) as resp:
            try:
                data = json.loads(await resp.text())
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            # Names and Microsoft's error code only, never values.
            code = re.search(r"AADB2C\d+", str(data.get("error_description")))
            _LOGGER.debug(
                "APS: Token refresh HTTP %s fields=%s error=%s",
                resp.status,
                sorted(data),
                code[0] if code else None,
            )
            token = text(data.get("access_token")) if resp.status == 200 else None
        if not token:
            raise APSAuthError("the login service returned no access token")
        expiry = _token_expiry(token)
        if not expiry or expiry <= datetime.now(UTC):
            raise APSAuthError("the login service returned an unusable token")
        self._b2c_access_token = token
        self._token_expiry = expiry - TOKEN_MARGIN
        self._refresh_token = text(data.get("refresh_token")) or self._refresh_token
        self._web_session = False

    # ------------------------------------------------------------------
    # Data fetching
    # ------------------------------------------------------------------

    async def get_daily_usage(self, days: int = 60) -> APSUsageData:
        """Fetch daily kWh usage from mobi.aps.com/ccb-billing/v1/getdailyusagecharges.

        This endpoint is discovered from Accounts/Dashboard.js. It returns per-day
        usage broken down by on-peak, off-peak, and total kWh.

        Args:
            days: Number of days of history to fetch (default 60). If APS times out,
                it is asked once more for half of them.

        Returns:
            APSUsageData with daily series and billing cycle info.
        """
        today = datetime.now(ARIZONA).date()
        start = today - timedelta(days=min(days, MAX_DAYS_PER_REQUEST))
        shortened_to = None
        try:
            data = await self._get_daily(start, today)
        except APSTooMuchData:
            shortened_to = today - (today - start) // 2
            _LOGGER.debug("APS: Daily usage timed out, asking for half the days")
            data = await self._get_daily(shortened_to, today)

        return APSUsageData(
            series=rows(data.get("series"), Reading),
            today=today,
            shortened_to=shortened_to,
            bill_cycle_dates=rows(data.get("billCycleDates"), BillCycleDate),
            account_id=self._account_id or "",
            sa_id=self._sa_id,
            sp_id=self._sp_id,
            premise_id=self._premise_id or "",
            premise_address=self._premise_address or "",
        )

    async def _get_daily(self, start: date, end: date) -> UsageResponse:
        return await self._get_usage(
            DAILY_USAGE_URL, startDate=start.isoformat(), endDate=end.isoformat()
        )

    async def get_hourly_usage(self, day: date) -> UsageResponse:
        """Fetch one day's hourly readings."""
        return await self._get_usage(HOURLY_USAGE_URL, date=day.isoformat())

    async def get_hourly_range(self, start: date, end: date) -> list[HourTotal]:
        """Fetch total usage for each hour, at most 365 days in one request."""
        if not self._sp_id:
            raise APSApiError("no service point")
        status, data = await self._read(
            HOURLY_RANGE_URL,
            body={
                "getSimpleUsageDataRequest": {
                    "getSimpleUsageDataReq": {
                        "accountId": self._account_id or "",
                        "deviceId": self._sp_id,
                        "startDate": start.isoformat(),
                        "endDate": end.isoformat(),
                        "sASPList": {"premiseDetailsList": self._premises},
                        "cssUser": CSS_USER,
                    }
                }
            },
            timeout=HOURLY_RANGE_TIMEOUT_SECONDS,
        )
        return _required_rows(
            _unwrap(
                status, data, "getHourlyUsageDataResponse", "getHourlyUsageDataRes"
            ),
            "hourlyUsageDetail",
            HourTotal,
        )

    async def get_peak_demand(self, day: date) -> list[PeakDemand]:
        """Fetch the demand peak of the billing cycle that contains a day."""
        if not self._service.get("meterBadgeNumber"):
            raise APSApiError("no meter number")
        status, data = await self._read(
            PEAK_DEMAND_URL,
            body={
                "GetPeakDemandByDatesRequest": {
                    "displayType": "D",
                    "accountId": self._account_id or "",
                    "dateAndMeters": [
                        {
                            "billingDate": day.isoformat(),
                            "meterbadgenumber": self._service["meterBadgeNumber"],
                        }
                    ],
                }
            },
        )
        return _required_rows(_unwrap(status, data), "peakDemands", PeakDemand)

    async def get_bill_usage(self, start: date, end: date) -> list[BillUsage]:
        """Fetch the usage of past bills."""
        status, data = await self._read(
            BILL_HISTORY_URL,
            params={
                "css-user": CSS_USER,
                "user-name": self._username,
                "account-id": self._account_id or "",
                "start-date": start.isoformat(),
                "end-date": end.isoformat(),
                "sa-id": self._sa_id or "",
            },
        )
        return _required_rows(
            _unwrap(
                status,
                data,
                "getBilledUsageHistoryResponse",
                "getBilledUsageHistoryRes",
            ),
            "bills",
            BillUsage,
        )

    async def get_bill_costs(self, start: date, end: date) -> list[BillCost]:
        """Fetch the cost of past bills."""
        status, data = await self._read(
            BILL_COSTS_URL,
            body={
                "getBillAndBudgetInfoRequest": {
                    "accountId": self._account_id or "",
                    "personId": self._profile.get("PersonId") or "",
                    "emailAddress": self._email or "",
                    "userName": self._username,
                    "cssUser": CSS_USER,
                    "startDate": start.isoformat(),
                    "endDate": end.isoformat(),
                    "saIdList": [{"saId": self._sa_id or ""}],
                }
            },
        )
        return _required_rows(
            _unwrap(
                status, data, "getBillAndBudgetInfoResponse", "getBillAndBudgetInfoRes"
            ),
            "bills",
            BillCost,
        )

    async def get_rate_comparison(self) -> RateComparison:
        """Fetch what past bills would have cost on other rate plans."""
        status, data = await self._read(
            RATE_COMPARE_URL,
            params={
                "account-id": self._account_id or "",
                "service-agreement-id": self._sa_id or "",
                "user-name": text(self._profile.get("userId")) or self._username,
            },
        )
        return section(
            _unwrap(
                status,
                data,
                "getResidentialRateCompareResponse",
                "getResidentialRateCompareRes",
            ),
            RateComparison,
        )

    async def get_charges(self) -> Charges:
        """Fetch what the open billing cycle has cost so far."""
        status, data = await self._read(
            CHARGES_URL,
            params={
                "account-id": self._account_id or "",
                "email-address": self._email or "",
                "user-name": self._username,
                "sa-id": self._sa_id or "",
                "css-user": CSS_USER,
            },
        )
        return section(
            _unwrap(
                status, data, "getEstimatedChargesResponse", "getEstimatedChargesRes"
            ),
            Charges,
        )

    async def get_outage(self) -> tuple[int, object]:
        """Ask for a current outage. HTTP 400 is the normal answer without one."""
        if not self._sp_id:
            raise APSApiError("no service point")
        return await self._read(OUTAGE_URL, params={"mRID": self._sp_id})

    async def get_past_outages(self) -> tuple[int, object]:
        """Ask for the outages since service began."""
        start = parse_date(self._service.get("sAStartDate"))
        if not self._sp_id or not start:
            raise APSApiError("no service point or start of service")
        return await self._read(
            PAST_OUTAGES_URL,
            params={
                "mRID": self._sp_id,
                "sAStartDateTime": f"{start.isoformat()}T00:00:00-07:00",
            },
        )

    async def _get_usage(self, url: str, **dates: str) -> UsageResponse:
        """Query a usage endpoint for the active service."""
        await self._ensure_authenticated()

        if not self._sa_id or not self._sp_id:
            raise APSAuthError(
                "No active service agreement found. "
                "Cannot fetch usage data without a valid SA/SP."
            )

        params = {
            "action": "read",
            "accountNumber": self._account_id or "",
            "userName": self._username,
            "emailAddress": self._email or "",
            "sAID": self._sa_id,
            "spId": self._sp_id,
            **dates,
            "cSSUser": CSS_USER,
        }
        _LOGGER.debug("APS: Fetching %s %s", url.rpartition("/")[2], dates)
        return section(await self._get(url, params), UsageResponse)

    @staticmethod
    def _headers(token: str | None) -> dict[str, str]:
        """Return the headers for mobi.aps.com."""
        return {
            "Accept": "application/json, text/plain, */*",
            "Authorization": f"Bearer {token}",
            "Ocp-Apim-Subscription-Key": OCP_APIM_KEY,
            "Origin": SITECORE_BASE,
            "Referer": f"{SITECORE_BASE}/en/Residential/Account/Overview/Dashboard",
            "User-Agent": _USER_AGENT,
        }

    async def _read(
        self,
        url: str,
        params: dict[str, str] | None = None,
        body: dict[str, object] | None = None,
        timeout: float = OPTIONAL_TIMEOUT_SECONDS,
    ) -> tuple[int, object]:
        """Query mobi.aps.com for data that usage and billing do not depend on.

        Returns the status and the parsed body. It only uses a token that is still
        valid. It never refreshes one or signs in, so its failures cannot do so either.
        """
        if not self._token_expiry or datetime.now(UTC) >= self._token_expiry:
            raise APSApiError("no valid token for an optional request")
        name = url.rpartition("/")[2]
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        try:
            async with self._session.request(
                "GET" if body is None else "POST",
                url,
                json=body,
                headers=self._headers(self._b2c_access_token),
                timeout=aiohttp.ClientTimeout(total=timeout),
                allow_redirects=False,
            ) as resp:
                status = resp.status
                raw = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            self._record(name, type(err).__name__)
            raise APSApiError(f"{name} failed ({type(err).__name__})") from None
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        self._record(name, status)
        _LOGGER.debug(
            "APS: %s HTTP %s fields=%s",
            name,
            status,
            sorted(data) if isinstance(data, dict) else type(data).__name__,
        )
        return status, data

    async def _get(self, url: str, params: dict[str, str]) -> dict[str, object]:
        """Query mobi.aps.com, signing in again once if APS refuses the token."""
        name = url.rpartition("/")[2]
        url = f"{url}?{urllib.parse.urlencode(params)}"
        token = self._b2c_access_token
        headers = self._headers(token)

        try:
            async with self._session.get(url, headers=headers) as resp:
                self._record(name, resp.status)
                if resp.status == 401:
                    _LOGGER.warning("APS: Token refused, signing in again.")
                    async with self._auth_lock:
                        if self._b2c_access_token == token:
                            await self.authenticate()
                    headers["Authorization"] = f"Bearer {self._b2c_access_token}"
                    async with self._session.get(url, headers=headers) as retry:
                        self._record(name, retry.status)
                        if retry.status == 408:
                            raise APSTooMuchData("APS API timed out (HTTP 408)")
                        retry.raise_for_status()
                        data = await retry.json(content_type=None)
                elif resp.status == 408:
                    raise APSTooMuchData("APS API timed out (HTTP 408)")
                elif resp.status != 200:
                    raise APSApiError(f"APS API returned HTTP {resp.status}")
                else:
                    data = await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            if not isinstance(err, aiohttp.ClientResponseError):
                self._record(name, type(err).__name__)
            raise APSApiError("Failed to reach the APS API") from err
        except TimeoutError as err:
            self._record(name, type(err).__name__)
            raise
        if not isinstance(data, dict):
            raise APSApiError("Invalid APS API response")
        return data

    async def get_financial_data(self) -> AccountDetails:
        """Return the current balance, latest bill, payments and enrollment."""
        await self._ensure_authenticated()
        account = None
        if not self._web_session:
            try:
                account = await self._account_from_token()
            except (
                APSApiError,
                TimeoutError,
                AttributeError,
                TypeError,
                ValueError,
            ) as err:
                _LOGGER.debug("APS: No billing for token (%r), using the website", err)
                # A refused token has already led to a new sign-in.
                async with self._auth_lock:
                    if not self._web_session:
                        await self.authenticate()
        if account is None:
            account = await self._account_from_session()
        # The profile is only as recent as the last sign-in.
        profile = self._profile if self._web_session else Profile()
        fin = section(account.get("getAccountFinancialDetails"), Balance)
        auto_pay = section(account.get("getAutoPayDetails"), AutoPay)
        budget = section(account.get("checkAccountOnBudget"), Budget)
        billing = billing_details(
            account.get("getSASPListByAccountID"),
            self._sa_id,
            self._sp_id,
            datetime.now(ARIZONA).date(),
        )
        return {
            **billing,
            "last_payment_day": parse_date(fin.get("lastPayDt")),
            "account_id": self._account_id or "",
            "outstanding_balance": fin.get(
                "currentBalance", profile.get("OutstandingBillAmount")
            ),
            "due_date": fin.get("dueDt", profile.get("DueDate")),
            "last_payment_amount": fin.get("lastPayAmt"),
            "last_payment_date": fin.get("lastPayDt"),
            "auto_pay": flag(auto_pay.get("autoPay", profile.get("autoPay"))),
            "budget_billing": flag(
                budget.get("isEnrolledInBudget", profile.get("isEnrolledInBudget"))
            ),
            "new_charges": number(fin.get("newCharges")),
            "premise_address": self._premise_address or "",
        }

    async def _account_from_token(self) -> Account:
        """Read account details from mobi.aps.com, which needs no web session.

        Returns them with the names that the website uses.
        """
        requested = self._account_id
        data = await self._get(
            ACCOUNT_DASHBOARD_URL,
            {"accountId": requested or "", "cssUser": CSS_USER},
        )
        account = _inner(
            data, "getAccountDetailsDashboardResponse", "getAccountDetailsDashboardRes"
        )
        _LOGGER.debug(
            "APS: Account fields=%s",
            sorted(account if account and isinstance(account, dict) else data),
        )
        financial = section(_inner(account, "getAccountFinancialDetails"), Balance)
        services = section(_inner(account, "getAccountSASPDetails"), ServiceList)
        if not financial or not services:
            raise APSApiError("balance or service agreements missing")
        # The request can sign in again.
        if self._account_id != requested:
            raise APSApiError("APS account changed while reading billing")
        # A sign-in is no longer needed to notice a new service agreement.
        self._select_service(rows(services.get("premiseDetailsList"), Premise))
        if not self._sa_id:
            raise APSApiError("no service agreement")
        basic = section(_inner(account, "getBasicAccountDetails"), BasicAccount)
        # There is no flag for AutoPay, only the ID of the enrollment.
        auto_pay = _inner(basic.get("autoPayDetails"), "autoPayId")
        return {
            "getAccountFinancialDetails": financial,
            # The website keeps the last bill beside the service agreements.
            "getSASPListByAccountID": {
                **services,
                "latestBillDetails": financial.get("latestBillDetails"),
            },
            "getAutoPayDetails": {
                "autoPay": None if auto_pay is None else bool(str(auto_pay).strip())
            },
            "checkAccountOnBudget": {
                "isEnrolledInBudget": basic.get("isEnrolledInBudget")
            },
        }

    async def _account_from_session(self) -> Account:
        """Read profile and account details with the aps.com session."""
        async with self._recorded(
            "GetAllUserDetails",
            self._session.get(
                USER_DETAILS_URL,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/plain, */*",
                    "Referer": f"{SITECORE_BASE}/en/Residential/Account/Overview/Dashboard",
                    "User-Agent": _USER_AGENT,
                },
            ),
        ) as resp:
            resp.raise_for_status()
            raw = await resp.text()

        try:
            full: object = json.loads(raw.lstrip("\ufeff"))
        except json.JSONDecodeError as err:
            raise APSApiError("Invalid APS financial response") from err

        details = _inner(full, "Details")
        if not details:
            raise APSApiError("APS account details missing")
        profile = section(_inner(details, "profileData"), Profile)
        account = _account(_inner(details, "AccountDetails"))
        if not account:
            raise APSApiError("APS billing details missing")
        if not isinstance(account.get("getAccountFinancialDetails") or {}, dict):
            raise APSApiError("getAccountFinancialDetails is not an object")
        if (
            profile.get("AccountID")
            and self._account_id
            and str(profile["AccountID"]) != str(self._account_id)
        ):
            raise APSApiError("APS account changed while refreshing usage")
        self._profile = profile
        return account

    async def get_account_id(self) -> str | None:
        """Return the account ID after authentication."""
        if self._account_id is None:
            await self._ensure_authenticated()
        return self._account_id
