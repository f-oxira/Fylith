import os
import unittest
from unittest.mock import patch

from core.serverless_config import operator_ids_from_env


class OperatorConfigurationTests(unittest.TestCase):
    def test_empty_operator_list_is_deny_all(self):
        with patch.dict(os.environ, {"BOT_OPERATOR_IDS": ""}):
            self.assertEqual(operator_ids_from_env(), frozenset())

    def test_comma_separated_snowflakes_are_parsed(self):
        with patch.dict(os.environ, {"BOT_OPERATOR_IDS": "123456789, 987654321 "}):
            self.assertEqual(operator_ids_from_env(), frozenset({"123456789", "987654321"}))

    def test_any_malformed_or_out_of_range_entry_fails_closed(self):
        for value in (
            "123456789,not-an-id",
            "123456789,",
            "１２３４５６７８９",
            "0",
            str(1 << 64),
        ):
            with self.subTest(value=value), patch.dict(os.environ, {"BOT_OPERATOR_IDS": value}):
                self.assertEqual(operator_ids_from_env(), frozenset())


class DiscordCommandRegistrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.token = "test-token-that-must-never-be-logged"
        self.public_key = "ab" * 32
        self.app_id = "123456789012345678"

    async def _run_registration(self, app_key):
        from core import discord_registration as registration

        requests = []
        registration._last_attempt_at = 0.0
        registration._last_result = False
        registration._last_config_id = b""

        class Response:
            def __init__(self, status_code, data=None):
                self.status_code = status_code
                self._data = data or {}

            def json(self):
                return self._data

        class FakeClient:
            def __init__(self, *, timeout):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def get(self, url, *, headers):
                requests.append(("GET", url, headers, None))
                return Response(200, {"id": self_app_id, "verify_key": app_key})

            async def put(self, url, *, headers, json):
                requests.append(("PUT", url, headers, json))
                return Response(200)

        self_app_id = self.app_id
        with patch.dict(os.environ, {
            "DISCORD_BOT_TOKEN": self.token,
            "DISCORD_PUBLIC_KEY": self.public_key,
        }), patch.object(registration.httpx, "AsyncClient", FakeClient):
            result = await registration.register_test_application_commands()
        return result, requests

    async def test_registers_commands_only_when_preview_and_token_keys_match(self):
        result, requests = await self._run_registration(self.public_key)
        self.assertTrue(result)
        self.assertEqual([request[0] for request in requests], ["GET", "PUT"])
        self.assertEqual(
            requests[1][1],
            f"https://discord.com/api/v10/applications/{self.app_id}/commands",
        )
        ticket = next(command for command in requests[1][3] if command["name"] == "ticket")
        gw = next(command for command in requests[1][3] if command["name"] == "gw")
        for root in (ticket, gw):
            blacklist = root["options"][0]
            self.assertEqual(blacklist["name"], "blacklist")
            self.assertEqual([option["name"] for option in blacklist["options"]], ["view", "add-role", "remove-role", "add", "remove", "list", "check"])
        announce = next(command for command in requests[1][3] if command["name"] == "announce")
        self.assertEqual(announce["name"], "announce")
        self.assertEqual([option["name"] for option in announce["options"]], ["plain", "embed"])
        self.assertEqual(announce["options"][0]["options"][0]["type"], 3)
        self.assertEqual(announce["options"][1]["options"][0]["name"], "title")
        suggestions = next(command for command in requests[1][3] if command["name"] == "suggestions")
        self.assertEqual([option["name"] for option in suggestions["options"]], ["channel", "review-channel"])
        self.assertEqual(suggestions["options"][0]["options"][0]["type"], 7)
        fylith = next(command for command in requests[1][3] if command["name"] == "fylith")
        self.assertEqual(
            [option["name"] for option in fylith["options"]],
            ["status", "setup", "operator-check"],
        )
        self.assertIn("latency", fylith["options"][0]["description"])
        self.assertIn("uptime", fylith["options"][0]["description"])
        config = next(command for command in requests[1][3] if command["name"] == "config")
        self.assertEqual([option["name"] for option in config["options"]], ["view", "check", "permissions", "add-manager-role", "remove-manager-role", "reset"])
        for command in config["options"][3:5]:
            self.assertEqual(command["options"][0]["type"], 8)
            self.assertTrue(command["options"][0]["required"])

        reset = config["options"][5]
        self.assertEqual(reset["options"][0]["type"], 3)
        self.assertEqual(
            [choice["value"] for choice in reset["options"][0]["choices"]],
            ["all", "tickets", "giveaways", "roles", "channels", "logs", "blacklists"],
        )
        for _, _, headers, _ in requests:
            self.assertEqual(headers["Authorization"], f"Bot {self.token}")

    async def test_mismatched_test_key_never_replaces_application_commands(self):
        result, requests = await self._run_registration("cd" * 32)
        self.assertFalse(result)
        self.assertEqual([request[0] for request in requests], ["GET"])

    async def test_no_token_does_not_call_discord(self):
        from core import discord_registration as registration

        with patch.dict(os.environ, {"DISCORD_PUBLIC_KEY": self.public_key}, clear=True), patch.object(
            registration.httpx, "AsyncClient"
        ) as client:
            self.assertFalse(await registration.register_test_application_commands())
        client.assert_not_called()
