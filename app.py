"""Experimental Vercel HTTP entrypoint. This is NOT the Gateway bot.

Only signed Discord PINGs and explicit unavailable responses are implemented.
Do not configure this as a production Interactions Endpoint until commands,
components, persistence, jobs and security have been fully migrated.
"""
from __future__ import annotations

import json
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
MAX_BODY = 1_000_000
MAX_SKEW_SECONDS = 300


@app.get('/')
async def status():
    return {
        'service': 'Discord bot serverless migration',
        'status': 'experimental',
        'bot_commands_available': False,
        'message': 'This endpoint does not run the Discord bot. Do not use as a production interaction URL.',
    }


@app.post('/api/interactions')
async def interactions(request: Request):
    public_key = os.getenv('DISCORD_PUBLIC_KEY', '')
    try:
        key_bytes = bytes.fromhex(public_key)
        if len(key_bytes) != 32:
            raise ValueError('invalid key')
        verify_key = VerifyKey(key_bytes)
    except (TypeError, ValueError):
        return JSONResponse({'error': 'Interaction verification is not configured.'}, status_code=503)

    signature = request.headers.get('x-signature-ed25519', '')
    timestamp = request.headers.get('x-signature-timestamp', '')
    try:
        if len(signature) != 128 or not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12:
            raise ValueError('invalid header')
        signature_bytes = bytes.fromhex(signature)
        if len(signature_bytes) != 64 or abs(time.time() - int(timestamp)) > MAX_SKEW_SECONDS:
            raise ValueError('invalid signature or timestamp')
    except (ValueError, OverflowError):
        return JSONResponse({'error': 'Invalid request signature.'}, status_code=401)

    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            return JSONResponse({'error': 'Request too large.'}, status_code=413)
        chunks.append(chunk)
    body = b''.join(chunks)
    try:
        verify_key.verify(timestamp.encode('ascii') + body, signature_bytes)
    except (BadSignatureError, ValueError):
        return JSONResponse({'error': 'Invalid request signature.'}, status_code=401)

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({'error': 'Invalid JSON.'}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({'error': 'Invalid interaction.'}, status_code=400)
    kind = payload.get('type')
    if kind == 1:
        return {'type': 1}
    if kind in (2, 3, 5):
        return {'type': 4, 'data': {'content': 'This experimental endpoint does not yet support bot commands or controls.', 'flags': 64}}
    if kind == 4:
        return {'type': 8, 'data': {'choices': []}}
    return JSONResponse({'error': 'Unsupported interaction.'}, status_code=400)
