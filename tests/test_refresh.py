"""Offline tests for refreshing the token. All tokens and accounts are synthetic."""

import base64
import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from custom_components.aps_usage.api import APSApiError, APSUsageAPI, _token_endpoint

ISSUER = "https://login.b2clogin.com/tenant-id/v2.0/"
CLAIMS = {"iss": ISSUER, "tfp": "B2C_1_x", "azp": "client", "aud": "api", "scp": "read"}
LATER = 4102444800
ACCOUNT = {
    "getAccountDetailsResponse": {
        "getAccountDetailsRes": {
            "getAccountFinancialDetails": {"currentBalance": "12.5"},
            "getSASPListByAccountID": {"premiseDetailsList": [{}]},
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
    response.json = AsyncMock(return_value=payload)
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    return context


def expired_api(**claims):
    api = APSUsageAPI(MagicMock(), "SECRET", "SECRET")
    api._b2c_access_token = token(1000, **claims)
    api._token_expiry = datetime(2026, 1, 1, tzinfo=UTC)
    api._signed_in = datetime.now(UTC) - timedelta(hours=1)
    api._refresh_token = "SECRET-old"
    api._account_id = "SECRET"
    api._web_session = True
    api.authenticate = AsyncMock()
    return api


class EndpointTests(unittest.TestCase):
    def test_token_endpoint(self):
        expected = "https://login.b2clogin.com/tenant-id/B2C_1_x/oauth2/v2.0/token"
        self.assertEqual(_token_endpoint(CLAIMS), expected)
        self.assertEqual(
            _token_endpoint(
                {
                    "iss": "https://login.b2clogin.com/tfp/tenant-id/b2c_1_x/v2.0/",
                    "acr": "B2C_1_x",
                }
            ),
            "https://login.b2clogin.com/tfp/tenant-id/b2c_1_x/oauth2/v2.0/token",
        )

    def test_refresh_token_never_leaves_the_login_service(self):
        for issuer in (
            "http://login.b2clogin.com/tenant-id/v2.0/",
            "https://example.com/tenant-id/v2.0/",
            "https://b2clogin.com.example.com/tenant-id/v2.0/",
            "https://login.b2clogin.com@example.com/tenant-id/v2.0/",
            "",
            None,
        ):
            with self.subTest(issuer=issuer):
                self.assertIsNone(_token_endpoint({**CLAIMS, "iss": issuer}))
        self.assertIsNone(_token_endpoint({"iss": ISSUER}))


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
        self.assertIn("host=login.b2clogin.com", "\n".join(logs.output))
        self.assertNotIn("SECRET", "\n".join(logs.output))

    async def test_named_scope_is_the_second_try(self):
        api = expired_api()
        api._session.post.side_effect = [
            reply({"id_token": "x"}),
            reply({"access_token": token(LATER)}),
        ]
        await api._ensure_authenticated()
        api.authenticate.assert_not_awaited()
        first, second = (c.kwargs["data"] for c in api._session.post.call_args_list)
        self.assertNotIn("scope", first)
        self.assertEqual(second["scope"], "api/read offline_access")
        self.assertEqual(api._refresh_token, "SECRET-old")

    async def test_every_failure_signs_in(self):
        refused = {"error": "x", "error_description": "AADB2C90080: SECRET"}
        for answer in (
            reply(refused, 400),
            reply("<html>SECRET</html>"),
            reply([]),
            reply({"access_token": token(1000)}),
            reply({"access_token": "SECRET"}),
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
        old = expired_api()
        old._signed_in -= timedelta(hours=24)
        for api in (missing, old, expired_api(iss="https://example.com/t/v2.0/")):
            await api._ensure_authenticated()
            api._session.post.assert_not_called()
            api.authenticate.assert_awaited_once()

    async def test_billing_after_a_refresh(self):
        api = expired_api()
        api._session.post.return_value = reply({"access_token": token(LATER)})
        api._session.get.return_value = reply(ACCOUNT)
        api._profile = {"AccountID": "SECRET", "autoPay": "Y"}
        data = await api.get_financial_data()
        self.assertEqual(data["outstanding_balance"], "12.5")
        self.assertTrue(data["auto_pay"])
        self.assertIn("GetAccountDetails?", api._session.get.call_args.args[0])
        api.authenticate.assert_not_awaited()

    async def test_billing_falls_back_to_signing_in(self):
        for answer in (
            reply({}),
            reply({}, 403),
            reply([]),
            reply(details("unexpected")),
            TimeoutError(),
        ):
            with self.subTest(answer=answer):
                api = expired_api()
                api._session.post.return_value = reply({"access_token": token(LATER)})
                api._session.get.side_effect = [answer, web_session()]
                data = await api.get_financial_data()
                api.authenticate.assert_awaited_once()
                self.assertEqual(data["outstanding_balance"], "12.5")
                self.assertFalse(data["auto_pay"])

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
        answer = reply(details({"currentBalance": "99"}))

        async def account_changes(*_, **__):
            api._account_id = "other"
            api._web_session = True
            return details({"currentBalance": "99"})

        answer.__aenter__.return_value.json.side_effect = account_changes
        api._session.get.side_effect = [answer, web_session(AccountID="other")]
        data = await api.get_financial_data()
        self.assertEqual(data["outstanding_balance"], "12.5")
        self.assertEqual(data["account_id"], "other")
        api.authenticate.assert_not_awaited()

    async def test_valid_token_does_not_postpone_the_daily_sign_in(self):
        api = expired_api()
        api._token_expiry = datetime.now(UTC) + timedelta(minutes=30)
        await api._ensure_authenticated()
        api.authenticate.assert_not_awaited()
        api._signed_in = datetime.now(UTC) - timedelta(hours=24, minutes=1)
        await api._ensure_authenticated()
        api.authenticate.assert_awaited_once()
        api._session.post.assert_not_called()

    async def test_malformed_web_billing_is_a_clear_error(self):
        api = expired_api()
        api._session.get.return_value = web_session(details("unexpected"))
        with self.assertRaisesRegex(APSApiError, "not an object"):
            await api._account_from_session()
