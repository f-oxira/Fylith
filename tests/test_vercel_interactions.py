import json
import os
import time
import unittest
from unittest.mock import patch

from nacl.signing import SigningKey

from app import MAX_BODY, app


async def request(method, path, body=b'', headers=()):
    scope = {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': method,
        'scheme': 'https',
        'path': path,
        'raw_path': path.encode(),
        'query_string': b'',
        'headers': list(headers),
        'server': ('example.test', 443),
        'client': ('127.0.0.1', 1234),
        'root_path': '',
    }
    events = []
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {'type': 'http.request', 'body': body, 'more_body': False}
        return {'type': 'http.disconnect'}

    async def send(event):
        events.append(event)

    await app(scope, receive, send)
    status = next(event['status'] for event in events if event['type'] == 'http.response.start')
    response_body = b''.join(
        event.get('body', b'') for event in events if event['type'] == 'http.response.body'
    )
    return status, json.loads(response_body)


class VercelInteractionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.signing_key = SigningKey.generate()
        self.public_key = self.signing_key.verify_key.encode().hex()

    def signed_headers(self, body, timestamp=None):
        timestamp = str(int(time.time()) if timestamp is None else timestamp)
        signature = self.signing_key.sign(timestamp.encode('ascii') + body).signature.hex()
        return [
            (b'x-signature-ed25519', signature.encode('ascii')),
            (b'x-signature-timestamp', timestamp.encode('ascii')),
        ]

    async def test_status_never_claims_the_gateway_bot_is_running(self):
        status, data = await request('GET', '/')
        self.assertEqual(status, 200)
        self.assertEqual(data['status'], 'experimental')
        self.assertFalse(data['bot_commands_available'])

    async def test_signed_ping_and_body_tampering(self):
        body = b'{"type":1}'
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            status, data = await request('POST', '/api/interactions', body, self.signed_headers(body))
            self.assertEqual((status, data), (200, {'type': 1}))

            status, _ = await request(
                'POST', '/api/interactions', b'{"type":2}', self.signed_headers(body)
            )
            self.assertEqual(status, 401)

    async def test_missing_or_malformed_public_key_fails_closed(self):
        for public_key in ('', 'not-hex', '00'):
            with self.subTest(public_key=public_key), patch.dict(
                os.environ, {'DISCORD_PUBLIC_KEY': public_key}
            ):
                status, _ = await request('POST', '/api/interactions', b'{}')
                self.assertEqual(status, 503)

    async def test_expired_and_missing_headers_are_rejected(self):
        body = b'{"type":1}'
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            status, _ = await request(
                'POST', '/api/interactions', body,
                self.signed_headers(body, int(time.time()) - 600),
            )
            self.assertEqual(status, 401)
            status, _ = await request('POST', '/api/interactions', body)
            self.assertEqual(status, 401)

    async def test_commands_components_and_modals_are_acknowledged_as_unavailable(self):
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            for interaction_type in (2, 3, 5):
                body = json.dumps({'type': interaction_type}).encode()
                with self.subTest(interaction_type=interaction_type):
                    status, data = await request(
                        'POST', '/api/interactions', body, self.signed_headers(body)
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(data['type'], 4)
                    self.assertEqual(data['data']['flags'], 64)
                    self.assertIn('does not yet support', data['data']['content'])

    async def test_autocomplete_returns_no_claimed_features(self):
        body = b'{"type":4}'
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual((status, data), (200, {'type': 8, 'data': {'choices': []}}))

    async def test_invalid_json_after_valid_signature_is_rejected(self):
        body = b'not-json'
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            status, _ = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 400)

    async def test_oversized_request_is_rejected(self):
        body = b'x' * (MAX_BODY + 1)
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            status, _ = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 413)

    async def test_unknown_interaction_type_is_rejected(self):
        body = b'{"type":99}'
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            status, _ = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 400)
