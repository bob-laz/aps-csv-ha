"""Offline tests for refreshing the token. All tokens and accounts are synthetic."""

import asyncio
import base64
import json
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from custom_components.aps_usage.api import ARIZONA, APSApiError, APSUsageAPI

CLAIMS = {"azp": "client", "aud": "api", "scp": "read"}
LATER = 4102444800
TODAY = datetime.now(ARIZONA).date()
LAST_READ = TODAY - timedelta(days=20)
ACCOUNT = {
    "getAccountDetailsResponse": {
        "getAccountDetailsRes": {
            "getAccountFinancialDetails": {"currentBalance": "12.5"},
            "getSASPListByAccountID": {
                "premiseDetailsList": [
                    {
                        "sASPDetails": [
                            {"sAID": "old", "sPID": "p", "sAEndDate": "2020-01-01"},
                            {"sAID": "a", "sPID": "p", "sAEndDate": ""},
                        ]
                    }
                ]
            },
            "getAutoPayDetails": {"autoPay": "Y"},
            "checkAccountOnBudget": {"isEnrolledInBudget": "N"},
        }
    }
}


def dashboard(**parts):
    """The account details for a token, with some parts replaced."""
    return {
        "getAccountDetailsDashboardResponse": {
            "getAccountDetailsDashboardRes": {
                "getBasicAccountDetails": {
                    "isEnrolledInBudget": "N",
                    "autoPayDetails": {"autoPayId": "SECRET"},
                },
                "getAccountFinancialDetails": {
                    "currentBalance": "12.5",
                    "newCharges": "3.25",
                    "dueDt": "03-01-2027",
                    "lastPayAmt": "80",
                    "lastPayDt": "02-01-2027",
                    "latestBillDetails": {
                        "billDate": LAST_READ.isoformat(),
                        "billTotalCurrentChargesAmount": "99.5",
                    },
                },
                "getAccountSASPDetails": {
                    "premiseDetailsList": [
                        {
                            "sASPDetails": [
                                {"sAID": "old", "sPID": "p", "sAEndDate": "2020-01-01"},
                                {
                                    "sAID": "a",
                                    "sPID": "p",
                                    "sAEndDate": "",
                                    "sAStartDate": "2021-01-01",
                                    "billSegmentEndDate": LAST_READ.isoformat(),
                                    "sARatePlanEffDate": "2025-05-01",
                                },
                            ]
                        }
                    ],
                },
                **parts,
            }
        }
    }


def details(financial):
    """Account details with another financial section."""
    account = ACCOUNT["getAccountDetailsResponse"]["getAccountDetailsRes"]
    return {
        "getAccountDetailsResponse": {
            "getAccountDetailsRes": {
                **account,
                "getAccountFinancialDetails": financial,
            }
        }
    }


def web_session(account=ACCOUNT, **profile):
    return reply(
        {
            "Details": {
                "profileData": {"autoPay": "N", **profile},
                "AccountDetails": account,
            }
        }
    )


def token(expires, name="SECRET", **claims):
    body = json.dumps({**CLAIMS, "exp": expires, **claims}).encode()
    return f"{name}.{base64.urlsafe_b64encode(body).decode()}.SECRET"


def reply(payload, status=200):
    response = MagicMock(status=status)
    response.text = AsyncMock(
        return_value=payload if isinstance(payload, str) else json.dumps(payload)
    )
    # A copy, because the integration adds to it
    response.json = AsyncMock(return_value=json.loads(json.dumps(payload)))
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    return context


def expired_api(**claims):
    api = APSUsageAPI(MagicMock(), "SECRET", "SECRET")
    api._b2c_access_token = token(1000, **claims)
    api._token_expiry = datetime(2026, 1, 1, tzinfo=UTC)
    api._refresh_token = "SECRET-old"
    api._account_id = "SECRET"
    api._sa_id, api._sp_id = "a", "p"
    api._web_session = True
    api.authenticate = AsyncMock()
    return api


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_replaces_both_tokens(self):
        api = expired_api()
        new = token(LATER)
        api._session.post.return_value = reply(
            {"access_token": new, "refresh_token": "SECRET-new"}
        )
        with self.assertLogs("custom_components.aps_usage.api", "DEBUG") as logs:
            await api._ensure_authenticated()
            await api._ensure_authenticated()  # still valid, so no second request
        api.authenticate.assert_not_awaited()
        api._session.post.assert_called_once()
        self.assertEqual(
            api._session.post.call_args.kwargs["data"],
            {
                "grant_type": "refresh_token",
                "client_id": "client",
                "refresh_token": "SECRET-old",
            },
        )
        self.assertEqual(api._b2c_access_token, new)
        self.assertEqual(api._refresh_token, "SECRET-new")
        self.assertFalse(api._web_session)
        call = api._session.post.call_args
        self.assertEqual(
            call.args[0],
            "https://apsprodb2c.b2clogin.com/5717c6c9-1093-4a33-bc66-7cd6fa475017/"
            "b2c_1a_apsloginropc/oauth2/v2.0/token",
        )
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertNotIn("SECRET", "\n".join(logs.output))

    async def test_every_failure_signs_in(self):
        refused = {"error": "x", "error_description": "AADB2C90080: SECRET"}
        for answer in (
            reply(refused, 400),
            reply("<html>SECRET</html>"),
            reply([]),
            reply({"access_token": token(1000)}),
            reply({"access_token": "SECRET"}),
            reply({"id_token": "SECRET"}),
        ):
            api = expired_api()
            api._session.post.return_value = answer
            with self.assertLogs("custom_components.aps_usage.api", "DEBUG") as logs:
                await api._ensure_authenticated()
            api.authenticate.assert_awaited_once()
            self.assertNotIn("SECRET", "\n".join(logs.output))

    async def test_no_request_without_what_it_needs(self):
        missing = expired_api()
        missing._refresh_token = None
        unreadable = expired_api()
        unreadable._b2c_access_token = "SECRET"
        for api in (missing, unreadable):
            await api._ensure_authenticated()
            api._session.post.assert_not_called()
            api.authenticate.assert_awaited_once()

    async def test_billing_after_a_refresh(self):
        api = expired_api()
        api._session.post.return_value = reply({"access_token": token(LATER)})
        api._session.get.side_effect = [reply(dashboard())]
        data = await api.get_financial_data()
        self.assertEqual(data["outstanding_balance"], "12.5")
        self.assertTrue(data["auto_pay"])
        self.assertFalse(data["budget_billing"])
        self.assertEqual(data["bill_segment_end_date"], LAST_READ)
        self.assertEqual(data["rate_plan_start"], date(2025, 5, 1))
        self.assertEqual(data["service_start"], date(2021, 1, 1))
        self.assertEqual(data["bill_charges"], 99.5)
        self.assertEqual(data["bill_date"], LAST_READ)
        self.assertEqual(data["new_charges"], 3.25)
        self.assertEqual(data["due_date"], "03-01-2027")
        self.assertEqual(data["last_payment_amount"], "80")
        self.assertEqual(data["last_payment_day"], date(2027, 2, 1))
        (call,) = api._session.get.call_args_list
        self.assertIn("GetAccountDetailsDashboard?accountId=SECRET&", call.args[0])
        api.authenticate.assert_not_awaited()

    async def test_billing_falls_back_to_signing_in(self):
        for answer in (
            reply({}),
            reply({}, 403),
            reply([]),
            reply(dashboard(getAccountFinancialDetails="unexpected")),
            reply(dashboard(getAccountFinancialDetails=None)),
            reply(dashboard(getAccountSASPDetails="unexpected")),
            reply(dashboard(getAccountSASPDetails={"premiseDetailsList": ["x"]})),
            reply(dashboard(getAccountSASPDetails={"premiseDetailsList": 1})),
            TimeoutError(),
        ):
            with self.subTest(answer=answer):
                api = expired_api()
                api._session.post.return_value = reply({"access_token": token(LATER)})
                api._session.get.side_effect = [answer, web_session()]
                data = await api.get_financial_data()
                api.authenticate.assert_awaited_once()
                self.assertEqual(data["outstanding_balance"], "12.5")
                self.assertTrue(data["auto_pay"])

    async def test_refused_token_signs_in_only_once(self):
        api = expired_api()
        api._session.post.return_value = reply({"access_token": token(LATER)})

        async def sign_in():
            api._web_session = True

        api.authenticate.side_effect = sign_in
        retry = reply({}, 401)
        retry.__aenter__.return_value.raise_for_status.side_effect = (
            aiohttp.ClientError()
        )
        api._session.get.side_effect = [reply({}, 401), retry, web_session()]
        data = await api.get_financial_data()
        api.authenticate.assert_awaited_once()
        self.assertEqual(data["outstanding_balance"], "12.5")

    async def test_billing_for_another_account_is_not_used(self):
        api = expired_api()
        api._session.post.return_value = reply({"access_token": token(LATER)})
        billing = dashboard(getAccountFinancialDetails={"currentBalance": "99"})
        answer = reply(billing)

        async def account_changes(*_, **__):
            api._account_id = "other"
            api._web_session = True
            return billing

        answer.__aenter__.return_value.json.side_effect = account_changes
        api._session.get.side_effect = [answer, web_session(AccountID="other")]
        data = await api.get_financial_data()
        self.assertEqual(data["outstanding_balance"], "12.5")
        self.assertEqual(data["account_id"], "other")
        api.authenticate.assert_not_awaited()

    async def test_auto_pay_and_budget_billing(self):
        def basic(**fields):
            return {"getBasicAccountDetails": fields}

        for parts, auto_pay, budget in (
            (basic(autoPayDetails={"autoPayId": "x"}, isEnrolledInBudget="Y"), 1, 1),
            (basic(autoPayDetails={"autoPayId": ""}, isEnrolledInBudget="N"), 0, 0),
            (basic(autoPayDetails={}, isEnrolledInBudget=""), None, None),
            (basic(), None, None),
            (basic(autoPayDetails="x"), None, None),
            ({"getBasicAccountDetails": None}, None, None),
        ):
            with self.subTest(parts=parts):
                api = expired_api()
                api._session.post.return_value = reply({"access_token": token(LATER)})
                api._session.get.side_effect = [reply(dashboard(**parts))]
                # What the last sign-in reported may no longer be true.
                api._profile = {"autoPay": "N", "isEnrolledInBudget": "Y"}
                data = await api.get_financial_data()
                self.assertEqual(data["auto_pay"], auto_pay)
                self.assertEqual(data["budget_billing"], budget)

    async def test_missing_balance_is_not_taken_from_the_last_sign_in(self):
        api = expired_api()
        api._session.post.return_value = reply({"access_token": token(LATER)})
        api._profile = {"OutstandingBillAmount": "77", "DueDate": "01-01-2027"}
        api._session.get.side_effect = [
            reply(dashboard(getAccountFinancialDetails={"lastPayAmt": "1"}))
        ]
        data = await api.get_financial_data()
        self.assertIsNone(data["outstanding_balance"])
        self.assertIsNone(data["due_date"])

    async def test_simultaneous_requests_refresh_once(self):
        api = expired_api()
        answer = reply({"access_token": token(LATER)})

        async def slow(*_):
            await asyncio.sleep(0)
            return json.dumps({"access_token": token(LATER)})

        answer.__aenter__.return_value.text = slow
        api._session.post.return_value = answer
        await asyncio.gather(api._ensure_authenticated(), api._ensure_authenticated())
        api._session.post.assert_called_once()
        api.authenticate.assert_not_awaited()

    async def test_refused_token_already_replaced_is_not_a_sign_in(self):
        api = expired_api()

        async def replaced(*_):
            api._b2c_access_token = "new"
            return MagicMock(status=401)

        refused = reply({}, 401)
        refused.__aenter__.side_effect = replaced
        ok = reply({"a": 1})
        ok.__aenter__.return_value.raise_for_status = MagicMock()
        api._session.get.side_effect = [refused, ok]
        self.assertEqual(await api._get("https://example.com", {}), {"a": 1})
        headers = api._session.get.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer new")
        api.authenticate.assert_not_awaited()

    async def test_no_bill_yet_is_not_an_error(self):
        api = expired_api()
        api._session.post.return_value = reply({"access_token": token(LATER)})
        new = {"premiseDetailsList": [{"sASPDetails": [{"sAID": "a", "sPID": "p"}]}]}
        api._session.get.side_effect = [reply(dashboard(getAccountSASPDetails=new))]
        data = await api.get_financial_data()
        self.assertIsNone(data["bill_segment_end_date"])
        api.authenticate.assert_not_awaited()

    async def test_no_service_agreement_signs_in(self):
        api = expired_api()
        api._session.post.return_value = reply({"access_token": token(LATER)})
        none = dashboard(getAccountSASPDetails={"premiseDetailsList": []})
        api._session.get.side_effect = [reply(none), web_session()]
        await api.get_financial_data()
        api.authenticate.assert_awaited_once()

    async def test_a_new_service_agreement_is_noticed(self):
        api = expired_api()
        api._sa_id = "old"
        api._session.post.return_value = reply({"access_token": token(LATER)})
        api._session.get.side_effect = [reply(dashboard())]
        data = await api.get_financial_data()
        self.assertEqual(api._sa_id, "a")
        self.assertEqual(data["rate_plan_start"], date(2025, 5, 1))

    async def test_timeout_asks_once_for_half_the_days(self):
        def requested(api):
            return [
                call.args[0].partition("startDate=")[2][:10]
                for call in api._session.get.call_args_list
            ]

        def ago(days):
            return (TODAY - timedelta(days=days)).isoformat()

        def signed_in():
            api = expired_api()
            api._token_expiry = datetime(2100, 1, 1, tzinfo=UTC)
            return api

        api = signed_in()
        api._session.get.side_effect = [reply("{not json", 408), reply({"series": []})]
        usage = await api.get_daily_usage(60)
        self.assertEqual(requested(api), [ago(60), ago(30)])
        self.assertEqual(usage.shortened_to, TODAY - timedelta(days=30))
        api.authenticate.assert_not_awaited()

        api = signed_in()
        api._session.get.side_effect = [
            reply({}, 401),
            reply("", 408),
            reply({"series": []}),
        ]
        api.authenticate.reset_mock()
        data = await api.get_daily_usage(60)
        self.assertEqual(data.shortened_to, data.today - timedelta(days=30))
        api.authenticate.assert_awaited_once()
        api.authenticate.reset_mock()

        api._session.get.side_effect = [reply("", 408), reply("", 408)]
        with self.assertRaises(APSApiError):
            await api.get_daily_usage(60)
        api.authenticate.assert_not_awaited()

        api = signed_in()
        api._session.get.side_effect = [reply({"series": []})]
        usage = await api.get_daily_usage(400)
        self.assertEqual(requested(api), [ago(180)])
        self.assertIsNone(usage.shortened_to)

    async def test_malformed_web_billing_is_a_clear_error(self):
        api = expired_api()
        api._session.get.return_value = web_session(details("unexpected"))
        with self.assertRaisesRegex(APSApiError, "not an object"):
            await api._account_from_session()
