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


def _valid_interaction_callback(response: dict) -> bool:
    if not isinstance(response, dict):
        return False
    if response.get("type") == 9:
        data = response.get("data")
        if not isinstance(data, dict) or set(data) != {"custom_id", "title", "components"}:
            return False
        if not isinstance(data["custom_id"], str) or not 1 <= len(data["custom_id"]) <= 100:
            return False
        if not isinstance(data["title"], str) or not 1 <= len(data["title"]) <= 45:
            return False
        rows = data["components"]
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return False
        row = rows[0]
        if set(row) != {"type", "components"} or row.get("type") != 1:
            return False
        inputs = row.get("components")
        if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], dict):
            return False
        field = inputs[0]
        if set(field) != {"type", "custom_id", "style", "label", "required", "max_length"}:
            return False
        return (
            field.get("type") == 4
            and field.get("custom_id") == "confirm"
            and field.get("style") == 1
            and isinstance(field.get("label"), str)
            and 1 <= len(field["label"]) <= 45
            and field.get("required") is True
            and field.get("max_length") == 10
        )
    if response.get("type") != 4:
        return False
    data = response.get("data")
    if not isinstance(data, dict) or not set(data).issubset({"content", "embeds", "flags", "allowed_mentions"}):
        return False
    if type(data.get("flags", EPHEMERAL)) is not int:
        return False
    if data.get("flags", EPHEMERAL) != EPHEMERAL:
        return False
    allowed_mentions = data.get("allowed_mentions")
    if allowed_mentions is not None and allowed_mentions != {"parse": []}:
        return False
    content = data.get("content")
    if content is not None and (not isinstance(content, str) or len(content) > 2000):
        return False
    embeds = data.get("embeds")
    if embeds is not None:
        if not isinstance(embeds, list) or not 1 <= len(embeds) <= 10:
            return False
        total_embed_text = 0
        for embed in embeds:
            if not isinstance(embed, dict) or not set(embed).issubset({"title", "description", "color", "fields", "footer"}):
                return False
            for key, limit in (("title", 256), ("description", 4096)):
                value = embed.get(key)
                if value is not None and (not isinstance(value, str) or len(value) > limit):
                    return False
                if isinstance(value, str):
                    total_embed_text += len(value)
            color = embed.get("color")
            if color is not None and (type(color) is not int or not 0 <= color <= 0xFFFFFF):
                return False
            fields = embed.get("fields", [])
            if not isinstance(fields, list) or len(fields) > 25:
                return False
            for field in fields:
                if not isinstance(field, dict):
                    return False
                if not isinstance(field.get("name"), str) or not 1 <= len(field["name"]) <= 256:
                    return False
                if not isinstance(field.get("value"), str) or not 1 <= len(field["value"]) <= 1024:
                    return False
                if not set(field).issubset({"name", "value", "inline"}):
                    return False
                total_embed_text += len(field["name"]) + len(field["value"])
                if "inline" in field and type(field["inline"]) is not bool:
                    return False
            footer = embed.get("footer")
            if footer is not None and (
                not isinstance(footer, dict)
                or not isinstance(footer.get("text"), str)
                or len(footer["text"]) > 2048
                or not set(footer).issubset({"text"})
            ):
                return False
            if footer is not None:
                total_embed_text += len(footer["text"])
        if total_embed_text > 6000:
            return False
    return content is not None or embeds is not None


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
        "candidate_test_commands": ["/fylith status", "/fylith setup", "/fylith operator-check"],
        "candidate_legacy_commands": [
            "/announce plain", "/announce embed", "/config view", "/config check", "/config permissions",
            "/config reset (all, tickets, giveaways, roles, channels, logs, blacklists)",
            "/suggestions channel", "/suggestions review-channel",
            "/ticket blacklist view", "/ticket blacklist add-role", "/ticket blacklist remove-role",
            "/ticket blacklist add", "/ticket blacklist remove", "/ticket blacklist list", "/ticket blacklist check",
            "/gw blacklist view", "/gw blacklist add-role", "/gw blacklist remove-role",
            "/gw blacklist add", "/gw blacklist remove", "/gw blacklist list", "/gw blacklist check",
        ],
        "candidate_additional_serverless_commands": ["/config add-manager-role", "/config remove-manager-role"],
        "handler_status": "source-only; deployed Edge handlers and Discord end-to-end behavior are not verified",
        "message": "Candidate lists describe source/registration metadata, not deployed command availability. Do not use this endpoint as the production interactions URL.",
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
    if kind in (2, 5):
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
            if not _valid_interaction_callback(receipt.response):
                return _response("A command response could not be validated. Please try again.")
            return receipt.response
        if kind == 2:
            return _dispatch_application_command(payload)
        return _response("This modal submission is not available in the current migration slice.")
    if kind == 3:
        return _response("Message components are not ported yet.")
    if kind == 4:
        return {"type": 8, "data": {"choices": []}}
    return JSONResponse({"error": "Unsupported interaction."}, status_code=400)
