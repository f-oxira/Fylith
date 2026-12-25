"""Signed command/modal interaction client for the dedicated Supabase Edge Function."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import httpx

# This URL targets only the user-approved FyLith schema project. It is not a
# credential; the Edge Function independently verifies Discord's signature.
SUPABASE_RECEIPTS_URL = (
    "https://xyjvetsiirirgpxqgzxh.supabase.co/functions/v1/fylith-receipts"
)


class ReceiptResult(Enum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ReceiptClaim:
    result: ReceiptResult
    response: dict | None = None


async def claim_interaction_receipt(
    body: bytes,
    signature: str,
    timestamp: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ReceiptClaim:
    """Ask Supabase to atomically claim a signed command/modal interaction ID.

    The Edge Function verifies the original Discord signature again. The
    receipt ledger stores only the interaction snowflake; the configuration
    reset RPC separately stores guild/actor/section audit metadata, never the
    raw interaction body or modal answer.
    """
    headers = {
        "content-type": "application/json",
        "x-signature-ed25519": signature,
        "x-signature-timestamp": timestamp,
    }
    try:
        async with httpx.AsyncClient(
            # Each delegated command performs receipt-claim plus a narrow
            # command RPC (guild status/config read) in sequence. Leave
            # headroom within Discord's 3s initial-response budget.
            timeout=httpx.Timeout(2.0, connect=0.75),
            follow_redirects=False,
            transport=transport,
        ) as client:
            response = await client.post(SUPABASE_RECEIPTS_URL, content=body, headers=headers)
    except httpx.HTTPError:
        return ReceiptClaim(ReceiptResult.UNAVAILABLE)

    if response.status_code == 409:
        return ReceiptClaim(ReceiptResult.DUPLICATE)
    if response.status_code != 200:
        return ReceiptClaim(ReceiptResult.UNAVAILABLE)
    try:
        result = response.json()
    except ValueError:
        return ReceiptClaim(ReceiptResult.UNAVAILABLE)
    if isinstance(result, dict) and result.get("accepted") is True:
        command_response = result.get("response")
        if command_response is not None and not isinstance(command_response, dict):
            return ReceiptClaim(ReceiptResult.UNAVAILABLE)
        return ReceiptClaim(ReceiptResult.ACCEPTED, command_response)
    return ReceiptClaim(ReceiptResult.UNAVAILABLE)
