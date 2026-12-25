import unittest

import httpx

from core.supabase_interactions import (
    SUPABASE_RECEIPTS_URL,
    ReceiptResult,
    claim_interaction_receipt,
)


class SupabaseReceiptClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_posts_original_signed_payload_without_following_redirects(self):
        seen = {}

        async def handler(request):
            seen["url"] = str(request.url)
            seen["body"] = await request.aread()
            seen["signature"] = request.headers.get("x-signature-ed25519")
            seen["timestamp"] = request.headers.get("x-signature-timestamp")
            return httpx.Response(200, json={"accepted": True})

        result = await claim_interaction_receipt(
            b'{"type":2,"id":"12345"}',
            "ab" * 64,
            "1234567890",
            transport=httpx.MockTransport(handler),
        )
        self.assertIs(result.result, ReceiptResult.ACCEPTED)
        self.assertEqual(seen["url"], SUPABASE_RECEIPTS_URL)
        self.assertEqual(seen["body"], b'{"type":2,"id":"12345"}')
        self.assertEqual(seen["signature"], "ab" * 64)
        self.assertEqual(seen["timestamp"], "1234567890")

    async def test_returns_a_valid_interaction_callback_from_the_edge_function(self):
        callback = {"type": 4, "data": {"content": "configured", "flags": 64}}

        async def handler(_request):
            return httpx.Response(200, json={"accepted": True, "response": callback})

        claim = await claim_interaction_receipt(
            b'{"type":2,"id":"12345"}',
            "ab" * 64,
            "1234567890",
            transport=httpx.MockTransport(handler),
        )
        self.assertIs(claim.result, ReceiptResult.ACCEPTED)
        self.assertEqual(claim.response, callback)

    async def test_read_timeout_covers_observed_sequential_rpc_latency(self):
        seen = {}

        async def handler(request):
            seen["timeout"] = request.extensions["timeout"]
            return httpx.Response(200, json={"accepted": True})

        claim = await claim_interaction_receipt(
            b'{"type":2,"id":"12345"}',
            "ab" * 64,
            "1234567890",
            transport=httpx.MockTransport(handler),
        )
        self.assertIs(claim.result, ReceiptResult.ACCEPTED)
        self.assertEqual(seen["timeout"]["read"], 2.0)
        self.assertEqual(seen["timeout"]["connect"], 0.75)

    async def test_duplicate_and_unavailable_responses_fail_safely(self):
        async def duplicate(_request):
            return httpx.Response(409, json={"duplicate": True})

        async def unavailable(_request):
            return httpx.Response(503, json={"error": "unavailable"})

        async def invalid(_request):
            return httpx.Response(200, text="not json")

        for handler, expected in (
            (duplicate, ReceiptResult.DUPLICATE),
            (unavailable, ReceiptResult.UNAVAILABLE),
            (invalid, ReceiptResult.UNAVAILABLE),
        ):
            with self.subTest(expected=expected):
                result = await claim_interaction_receipt(
                    b'{}', "ab" * 64, "1234567890", transport=httpx.MockTransport(handler)
                )
                self.assertIs(result.result, expected)

    async def test_transport_failure_is_reported_as_unavailable(self):
        async def fail(_request):
            raise httpx.ConnectError("test failure")

        result = await claim_interaction_receipt(
            b'{}', "ab" * 64, "1234567890", transport=httpx.MockTransport(fail)
        )
        self.assertIs(result.result, ReceiptResult.UNAVAILABLE)
