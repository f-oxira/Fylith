import json
import os
import time
import unittest
from unittest.mock import AsyncMock, patch

from nacl.signing import SigningKey

from app import MAX_BODY, app
from core.supabase_interactions import ReceiptClaim, ReceiptResult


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
        self.assertEqual(data['status'], 'migration-in-progress')
        self.assertFalse(data['test_commands_registered'])
        self.assertFalse(data['bot_commands_available'])
        self.assertFalse(data['full_bot_available'])
        self.assertEqual(data['candidate_test_commands'], ['/fylith status', '/fylith setup', '/fylith operator-check'])
        self.assertEqual(data['candidate_legacy_commands'], [
            '/announce plain', '/announce embed', '/config view', '/config check', '/config permissions',
            '/config reset (all, tickets, giveaways, roles, channels, logs, blacklists)',
            '/suggestions channel', '/suggestions review-channel',
            '/ticket blacklist view', '/ticket blacklist add-role', '/ticket blacklist remove-role',
            '/ticket blacklist add', '/ticket blacklist remove', '/ticket blacklist list', '/ticket blacklist check',
            '/gw blacklist view', '/gw blacklist add-role', '/gw blacklist remove-role',
            '/gw blacklist add', '/gw blacklist remove', '/gw blacklist list', '/gw blacklist check',
        ])
        self.assertEqual(data['candidate_additional_serverless_commands'], ['/config add-manager-role', '/config remove-manager-role'])
        self.assertEqual(data['handler_status'], 'source-only; deployed Edge handlers and Discord end-to-end behavior are not verified')
        self.assertIn('Candidate lists describe source/registration metadata',data['message'])

    async def test_preview_status_request_triggers_guarded_command_sync_when_token_exists(self):
        with patch.dict(os.environ, {
            'DISCORD_BOT_TOKEN': 'test-token',
            'DISCORD_PUBLIC_KEY': self.public_key,
        }), patch('app.register_test_application_commands', new=AsyncMock(return_value=True)) as register:
            status, data = await request('GET', '/')
        self.assertEqual(status, 200)
        self.assertEqual(data['status'], 'migration-in-progress')
        self.assertTrue(data['test_commands_registered'])
        self.assertFalse(data['bot_commands_available'])
        self.assertFalse(data['full_bot_available'])
        register.assert_awaited_once_with()

    async def test_status_timeout_does_not_claim_commands_are_registered(self):
        with patch.dict(os.environ, {
            'DISCORD_BOT_TOKEN': 'test-token',
            'DISCORD_PUBLIC_KEY': self.public_key,
        }), patch('app.register_test_application_commands', new=AsyncMock(side_effect=TimeoutError)):
            status, data = await request('GET', '/')
        self.assertEqual(status, 200)
        self.assertFalse(data['test_commands_registered'])
        self.assertFalse(data['bot_commands_available'])
        self.assertFalse(data['full_bot_available'])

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

    async def test_signed_ping_may_register_only_the_preview_command_set(self):
        body = b'{"type":1}'
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}), patch(
            'app.register_test_application_commands', new_callable=AsyncMock
        ) as register:
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual((status, data), (200, {'type': 1}))
        register.assert_awaited_once_with()

    async def test_ping_returns_pong_if_guarded_registration_times_out(self):
        body = b'{"type":1}'
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}), patch(
            'app.register_test_application_commands', new=AsyncMock(side_effect=TimeoutError)
        ):
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual((status, data), (200, {'type': 1}))

    async def test_only_the_test_status_command_is_available(self):
        body = json.dumps({
            'type': 2,
            'data': {'name': 'fylith', 'options': [{'type': 1, 'name': 'status'}]},
            'member': {'user': {'id': '123456789'}},
        }).encode()
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}), patch(
            'app.claim_interaction_receipt', new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED))
        ):
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 200)
        self.assertEqual(data['type'], 4)
        self.assertEqual(data['data']['flags'], 64)
        self.assertIn('Pong!', data['data']['content'])
        self.assertIn('durable receipt check responded', data['data']['content'])

    async def test_supabase_callback_is_relayed_only_after_claiming_storage(self):
        callback = {'type': 4, 'data': {'content': 'FyLith initialized for this server.', 'flags': 64}}
        body = json.dumps({
            'type': 2,
            'data': {'name': 'fylith', 'options': [{'type': 1, 'name': 'setup'}]},
            'guild_id': '987654321',
            'member': {'permissions': '32', 'user': {'id': '123456789'}},
        }).encode()
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}), patch(
            'app.claim_interaction_receipt',
            new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED, callback)),
        ):
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 200)
        self.assertEqual(data, callback)

    async def test_config_reset_modal_callback_is_relayed(self):
        callback = {
            'type': 9,
            'data': {
                'custom_id': 'config-reset:987654321:logs',
                'title': 'Reset logs',
                'components': [{
                    'type': 1,
                    'components': [{
                        'type': 4,
                        'custom_id': 'confirm',
                        'style': 1,
                        'label': "Type RESET to confirm resetting 'logs'",
                        'required': True,
                        'max_length': 10,
                    }],
                }],
            },
        }
        body = json.dumps({
            'type': 2,
            'data': {'name': 'config', 'options': [{
                'type': 1,
                'name': 'reset',
                'options': [{'type': 3, 'name': 'section', 'value': 'logs'}],
            }]},
            'guild_id': '987654321',
            'member': {'permissions': '8', 'roles': [], 'user': {'id': '123456789'}},
        }).encode()
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}), patch(
            'app.claim_interaction_receipt',
            new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED, callback)),
        ):
            status, data = await request('POST', '/api/interactions', body, self.signed_headers(body))
        self.assertEqual((status, data), (200, callback))

    async def test_signed_modal_submission_uses_durable_claim_and_ephemeral_reply(self):
        callback = {'type': 4, 'data': {'content': "✅ Section 'logs' has been reset to defaults.", 'flags': 64}}
        body = json.dumps({
            'type': 5,
            'data': {
                'custom_id': 'config-reset:987654321:logs',
                'components': [{'type': 1, 'components': [{'type': 4, 'custom_id': 'confirm', 'value': 'RESET'}]}],
            },
            'guild_id': '987654321',
            'member': {'permissions': '8', 'roles': [], 'user': {'id': '123456789'}},
        }).encode()
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}), patch(
            'app.claim_interaction_receipt',
            new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED, callback)),
        ) as claim:
            status, data = await request('POST', '/api/interactions', body, self.signed_headers(body))
        self.assertEqual((status, data), (200, callback))
        claim.assert_awaited_once()

    async def test_supabase_embed_callback_is_relayed(self):
        callback = {
            'type': 4,
            'data': {
                'flags': 64,
                'embeds': [{
                    'title': 'Current Configuration',
                    'description': 'Guild: 987654321',
                    'color': 0x5865f2,
                    'fields': [{'name': 'Roles', 'value': 'Manager+: <@&456>', 'inline': False}],
                }],
            },
        }
        body = json.dumps({
            'type': 2,
            'data': {'name': 'config', 'options': [{'type': 1, 'name': 'view'}]},
            'guild_id': '987654321',
            'member': {'permissions': '8', 'roles': [], 'user': {'id': '123456789'}},
        }).encode()
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}), patch(
            'app.claim_interaction_receipt',
            new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED, callback)),
        ):
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 200)
        self.assertEqual(data, callback)

    async def test_supabase_callback_must_be_a_valid_ephemeral_message(self):
        body = json.dumps({
            'type': 2,
            'data': {'name': 'fylith', 'options': [{'type': 1, 'name': 'setup'}]},
            'guild_id': '987654321',
        }).encode()
        bad_callbacks = (
            {'type': 4, 'data': {'content': 'x' * 2001, 'flags': 64}},
            {'type': 4, 'data': {'content': 'not ephemeral', 'flags': 0}},
            {'type': 4, 'data': {'content': 'boolean is not an integer flag', 'flags': True}},
            {'type': 4, 'data': {'content': 'unexpected flags', 'flags': 65}},
            {'type': 4, 'data': {'flags': 64, 'embeds': [{'title': 'x' * 257}]}},
            {'type': 4, 'data': {'flags': 64, 'embeds': [{'fields': [{'name': 'x', 'value': ''}]}]}},
            {'type': 4, 'data': {'flags': 64, 'embeds': 'not an array'}},
            {'type': 4, 'data': {'flags': 64, 'content': 'x', 'allowed_mentions': {'parse': ['roles']}}},
            {'type': 9, 'data': {'custom_id': 'x', 'title': 'Reset', 'components': []}},
        )
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            for bad_callback in bad_callbacks:
                with self.subTest(callback=bad_callback), patch(
                    'app.claim_interaction_receipt',
                    new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED, bad_callback)),
                ):
                    status, data = await request(
                        'POST', '/api/interactions', body, self.signed_headers(body)
                    )
                    self.assertEqual(status, 200)
                    self.assertIn('could not be validated', data['data']['content'])

    async def test_commands_are_not_dispatched_when_receipt_is_duplicate_or_unavailable(self):
        body = json.dumps({
            'type': 2,
            'data': {'name': 'fylith', 'options': [{'type': 1, 'name': 'status'}]},
            'member': {'user': {'id': '123456789'}},
        }).encode()
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            for receipt_result, expected in (
                (ReceiptResult.DUPLICATE, 'already received'),
                (ReceiptResult.UNAVAILABLE, 'Persistent storage is temporarily unavailable'),
            ):
                with self.subTest(result=receipt_result), patch(
                    'app.claim_interaction_receipt',
                    new=AsyncMock(return_value=ReceiptClaim(receipt_result)),
                ), patch('app._dispatch_application_command') as dispatch:
                    status, data = await request(
                        'POST', '/api/interactions', body, self.signed_headers(body)
                    )
                    self.assertEqual(status, 200)
                    self.assertIn(expected, data['data']['content'])
                    dispatch.assert_not_called()

    async def test_operator_check_is_ephemeral_and_fails_closed(self):
        payload = {
            'type': 2,
            'data': {'name': 'fylith', 'options': [{'type': 1, 'name': 'operator-check'}]},
            'member': {'user': {'id': '123456789'}},
        }
        with patch.dict(os.environ, {
            'DISCORD_PUBLIC_KEY': self.public_key,
            'BOT_OPERATOR_IDS': '123456789,987654321',
        }), patch(
            'app.claim_interaction_receipt', new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED))
        ):
            body = json.dumps(payload).encode()
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
            self.assertEqual(status, 200)
            self.assertEqual(data['data']['flags'], 64)
            self.assertIn('configured as a bot operator', data['data']['content'])

        with patch.dict(os.environ, {
            'DISCORD_PUBLIC_KEY': self.public_key,
            'BOT_OPERATOR_IDS': '123456789,not-an-id',
        }), patch(
            'app.claim_interaction_receipt', new=AsyncMock(return_value=ReceiptClaim(ReceiptResult.ACCEPTED))
        ):
            body = json.dumps(payload).encode()
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 200)
        self.assertIn('not configured', data['data']['content'])

    async def test_unported_message_components_report_not_ported(self):
        body = json.dumps({'type': 3}).encode()
        with patch.dict(os.environ, {'DISCORD_PUBLIC_KEY': self.public_key}):
            status, data = await request(
                'POST', '/api/interactions', body, self.signed_headers(body)
            )
        self.assertEqual(status, 200)
        self.assertEqual(data['type'], 4)
        self.assertEqual(data['data']['flags'], 64)
        self.assertIn('not ported', data['data']['content'])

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
