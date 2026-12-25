"""Vercel HTTP interaction entrypoint for the staged serverless migration.

This is still not a Gateway bot: only the explicitly ported commands below
run here. Use a separate test Discord application; never point production at
this endpoint while the migration remains incomplete.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from core.discord_registration import register_test_application_commands
from core.serverless_config import operator_ids_from_env
from core.supabase_interactions import ReceiptResult, claim_interaction_receipt

log = logging.getLogger("serverless.interactions")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
MAX_BODY = 1_000_000
MAX_SKEW_SECONDS = 300
EPHEMERAL = 64


def _verify_key_from_env() -> VerifyKey | None:
    public_key = os.getenv("DISCORD_PUBLIC_KEY", "")
    try:
        key_bytes = bytes.fromhex(public_key)
        if len(key_bytes) != 32:
            raise ValueError("invalid key length")
        return VerifyKey(key_bytes)
    except (TypeError, ValueError):
        return None


def _response(content: str, *, ephemeral: bool = True) -> dict:
    data = {"content": content}
    if ephemeral:
        data["flags"] = EPHEMERAL
    return {"type": 4, "data": data}


def _interaction_user_id(payload: dict) -> str:
    user = payload.get("member", {}).get("user") or payload.get("user") or {}
    user_id = user.get("id", "") if isinstance(user, dict) else ""
    return user_id if isinstance(user_id, str) and user_id.isascii() and user_id.isdecimal() else ""


def _dispatch_application_command(payload: dict) -> dict:
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("name") != "fylith":
        return _response("This command is not available in the current migration preview.")

    options = data.get("options", [])
    subcommand = options[0].get("name") if (
        isinstance(options, list) and options and isinstance(options[0], dict)
    ) else "status"

    if subcommand == "status":
        return _response(
            "Pong! The FyLith interaction handler and durable receipt check responded. "
            "Detailed database latency and function-instance uptime are reported by the Supabase status handler."
        )
    if subcommand == "operator-check":
        user_id = _interaction_user_id(payload)
        operators = operator_ids_from_env()
        if not operators:
            return _response("Operator access is not configured on this preview.")
        if user_id and user_id in operators:
            return _response("Your Discord account is configured as a bot operator.")
        return _response("Your Discord account is not configured as a bot operator.")
    return _response("That migration test command is not implemented.")


@app.get("/")
async def status():
    # A newly configured Preview is usually visited after its secrets are set.
    # Use that request to sync test commands so no client ID or manual API
    # command is needed. This is guarded by the token/public-key match above.
    commands_registered = False
    if os.getenv("DISCORD_BOT_TOKEN", "").strip():
        try:
            # This human-facing status route has no Discord 3-second deadline;
            # allow both guarded Discord API calls to finish before reporting.
            commands_registered = await asyncio.wait_for(
                register_test_application_commands(), timeout=5.0
            )
        except TimeoutError:
            log.warning("Test command registration timed out during status check.")
    return {
        "service": "FyLith Discord serverless migration",
        "status": "migration-in-progress",
        # Registered test commands do not imply that the interaction endpoint
        # is publicly reachable or that the Gateway bot is available.
        "test_commands_registered": commands_registered,
        "bot_commands_available": False,
        "full_bot_available": False,
        "implemented_test_commands": ["/fylith status", "/fylith setup", "/fylith operator-check"],
        "message": "This endpoint is not the complete bot. Do not use as the production interactions URL.",
    }


@app.post("/api/interactions")
async def interactions(request: Request):
    verify_key = _verify_key_from_env()
    if verify_key is None:
        return JSONResponse({"error": "Interaction verification is not configured."}, status_code=503)

    signature = request.headers.get("x-signature-ed25519", "")
    timestamp = request.headers.get("x-signature-timestamp", "")
    try:
        if len(signature) != 128 or not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12:
            raise ValueError("invalid header")
        signature_bytes = bytes.fromhex(signature)
        if len(signature_bytes) != 64 or abs(time.time() - int(timestamp)) > MAX_SKEW_SECONDS:
            raise ValueError("invalid signature or timestamp")
    except (ValueError, OverflowError):
        return JSONResponse({"error": "Invalid request signature."}, status_code=401)

    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            return JSONResponse({"error": "Request too large."}, status_code=413)
        chunks.append(chunk)
    body = b"".join(chunks)
    try:
        verify_key.verify(timestamp.encode("ascii") + body, signature_bytes)
    except (BadSignatureError, ValueError):
        return JSONResponse({"error": "Invalid request signature."}, status_code=401)

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"error": "Invalid JSON."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Invalid interaction."}, status_code=400)
    kind = payload.get("type")
    if type(kind) is not int:
        return JSONResponse({"error": "Invalid interaction type."}, status_code=400)

    if kind == 1:
        # Discord sends a signed PING when validating the interactions URL.
        # Register only the tiny migration test command set, and only if the
        # configured bot token belongs to the same app as this public key.
        try:
            await asyncio.wait_for(register_test_application_commands(), timeout=1.5)
        except TimeoutError:
            log.warning("Test command registration timed out; replying to Discord PING without blocking it.")
        return {"type": 1}
    if kind == 2:
        receipt = await claim_interaction_receipt(
            body,
            signature,
            timestamp,
        )
        if receipt.result is ReceiptResult.DUPLICATE:
            return _response("This interaction was already received and will not be processed twice.")
        if receipt.result is not ReceiptResult.ACCEPTED:
            return _response("Persistent storage is temporarily unavailable. Please try again.")
        if receipt.response is not None:
            response_data = receipt.response.get("data")
            if (
                receipt.response.get("type") != 4
                or not isinstance(response_data, dict)
                or not isinstance(response_data.get("content"), str)
                or len(response_data["content"]) > 2000
                or type(response_data.get("flags", EPHEMERAL)) is not int
                or response_data.get("flags", EPHEMERAL) != EPHEMERAL
            ):
                return _response("A command response could not be validated. Please try again.")
            return receipt.response
        return _dispatch_application_command(payload)
    if kind in (3, 5):
        return _response("Components and modal submissions are not ported yet.")
    if kind == 4:
        return {"type": 8, "data": {"choices": []}}
    return JSONResponse({"error": "Unsupported interaction."}, status_code=400)
