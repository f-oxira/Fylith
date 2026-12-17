# Vercel status — experimental interaction endpoint, not the Gateway bot

## What is configured in source

- Root `app.py` is a FastAPI entrypoint for Vercel's Python runtime. The existing Vercel project is configured for the Python framework and repository root, and its previous production build failed because no Python entrypoint was present.
- `requirements.txt` includes FastAPI, PyNaCl, and HTTPX for this endpoint.
- `GET /` reports an explicit migration-in-progress status and lists only the three implemented migration commands. Its `test_commands_registered` field reports the result of optional registration, while `bot_commands_available` and `full_bot_available` remain false; command registration does not prove the endpoint is publicly reachable or that the full bot is online.
- `POST /api/interactions` verifies Discord's Ed25519 signature over the exact raw request body and timestamp, enforces a five-minute timestamp window and a 1 MB body limit, and returns PONG for a signed PING.
- Signed `/fylith status`, `/fylith setup`, and `/fylith operator-check` are the only migration commands implemented. Setup requires Manage Server or Administrator permission and records only the server ID/timestamps; it does not create channels, roles, or permission overwrites. Status reads this installation record. Operator check is private and fails closed if `BOT_OPERATOR_IDS` is malformed or empty. Components and modal submissions are explicitly not ported; autocomplete returns no choices.
- A signed PING or a manual `GET /` status-page visit may register these commands using `DISCORD_BOT_TOKEN`, but only after the Discord application lookup's `verify_key` exactly matches `DISCORD_PUBLIC_KEY`. Registration is time-bounded, cooldown-protected per warm instance, and never happens without a token. This is limited to the matching test application; do not add a production token to Preview.
- Before dispatching a command, the Vercel adapter forwards the original signed request to the `fylith-receipts` Supabase Edge Function. That function verifies the signature again and uses a restricted RPC to deduplicate the interaction in `fylith.interaction_receipts`. Supabase callbacks are accepted only as short ephemeral messages. If durable storage is unavailable or the request is a duplicate, the local handler is not run.

## Deployment boundary

This is an early, partial Vercel port—not the working bot. It does not connect to Discord's Gateway, load `bot.py`, access SQLite, persist state, or execute background workers. The bot token is consulted only for optional test-command registration and is never used to open a Gateway session.

Do not configure this incomplete endpoint as the existing production Discord application's Interactions Endpoint URL. It has no production feature parity. Use a separate test Discord application and a Vercel Preview deployment for verification. `DISCORD_PUBLIC_KEY` is public verification material; `DISCORD_BOT_TOKEN` and `BOT_OPERATOR_IDS` belong only in server-side Preview environment settings. The branch-scoped Preview has the test app public key; an audit found the `DISCORD_BOT_TOKEN` and `BOT_OPERATOR_IDS` entries present but empty. Test command registration and operator checks cannot work until those values are repopulated directly through the private Vercel dashboard workflow below. No Supabase credentials belong in Vercel. The Supabase `fylith-receipts` Edge Function is separately deployed and has the test app public key; its built-in service-role credential remains inside Supabase and is not exposed to Vercel.

The existing Vercel project is linked to the private GitHub repository's `main` branch. Its previous production build failed with `PYTHON_ENTRYPOINT_NOT_FOUND`; the root `app.py` added here addresses that entrypoint discovery issue. The last code-changing feature-branch build `4b0aae6` is a **READY Preview** deployment at `https://fylith-9hh56xjps-foria-dev.vercel.app` (deployment `dpl_5FxFMC2xcZU2sySLNxEjPdJk7mQs`). The project has Vercel SSO protection configured for all deployments except custom domains, so Discord's servers cannot call the Preview endpoint unauthenticated. Do not put a protection-bypass secret in the interactions URL. Before live test-app acceptance, configure a public endpoint safely (for example, an approved custom domain or changing Preview protection); no protection settings or Discord URL have been changed here. Earlier PR merges started production-target deployments, both canceled before alias assignment. Check deployment target before future deploys; keep production Discord routing unchanged.

## Safe setup for the separate test Discord app

The branch Preview has the test app's `DISCORD_PUBLIC_KEY`; the `DISCORD_BOT_TOKEN` and `BOT_OPERATOR_IDS` entries are currently empty and need to be restored in Vercel before testing registration or operator checks. Supabase database/REST health was confirmed active, the `fylith-receipts` function was active, and its two FyLith migrations were applied. No Supabase credential needs to be copied into Vercel.

When ready to configure a test bot, edit/update the empty entries directly in the Vercel dashboard under the `fylith` project’s **Settings → Environment Variables** (or remove and recreate them if Vercel will not save a value). Use the authorized private secret source; do not send credentials in chat, add them to this repository, or set them in Production:

1. Set/update `DISCORD_BOT_TOKEN` as a **Sensitive** variable, **Preview** only, scoped to branch `arena/c5cafdd6-core-bot`. It must be a token for the separate test app whose verification key matches the already configured Preview `DISCORD_PUBLIC_KEY`; registration deliberately refuses a mismatch.
2. Set/update `BOT_OPERATOR_IDS` as a **Sensitive** variable, **Preview** only, with comma-separated decimal Discord user IDs. A malformed entry disables the entire operator allowlist.
3. Redeploy the Preview so it receives the new environment. Visit its root status page while signed in to Vercel; `GET /` triggers the guarded test-command registration. This updates commands on the matching test application only.
4. Before setting the test app’s Interactions Endpoint URL, make the Preview reachable by Discord: use Vercel Settings → Deployment Protection to disable protection for **Preview only**, or use an owner-approved custom domain. The current Vercel connector cannot change this SSO setting, so it must be done in the dashboard. Do not use a protection-bypass secret in the Discord URL.
5. For staging only, set the separate test app’s URL to the current Ready Preview hostname plus `/api/interactions`, then test in a private staging guild. Never change the production app’s URL.

Until Preview protection is changed or a custom domain is available, adding the token alone will not enable Discord to reach the endpoint. The handler still validates Discord signatures and fails closed; this early port is not the full Gateway bot.

## Work required before a real Vercel + Supabase migration

1. Inventory and port the command/component workflows in phases; the current three commands are only a setup/storage migration slice. Do not advertise any feature that has no tested handler.
2. Implement durable Supabase storage strictly inside the isolated `fylith` schema. Design transactions, constraints, guild isolation, idempotency, backup/restore, and rollback before migrating any bot data.
3. Replace loops and timers with durable jobs and an approved scheduled invocation mechanism. A database row or Vercel function alone does not guarantee a task will run later.
4. Review each Gateway-only behavior (message/member/reaction events and prefix commands) and agree on its replacement or removal before disabling it.
5. Run the separate test app in a private staging guild; verify authorization, permissions, command registration, privacy, failure recovery, and state durability. No production route or data is in scope for this phase.
6. Only consider production cutover after explicit owner approval, end-to-end staging, backup validation, a maintenance window, and a tested rollback plan.

The receipt currently claims an interaction ID before setup/status work completes. If a downstream RPC fails, retries are rejected as duplicates and do not replay a stored result. This is a known recovery gap, especially for future mutating features; make processing and response persistence atomic or add a recoverable state machine before expanding this pattern.

The staged implementation and its next milestones are tracked in [the Vercel + Supabase migration plan](VERCEL-SUPABASE-REWRITE-PLAN.md). This remains an incomplete migration, not release certification or feature parity. Offline tests cover request verification, the initial smoke commands, and the Supabase receipt client; the database RPC has a direct smoke test. A signed request has not yet been exercised end-to-end through Vercel and Supabase. Current Vercel SSO protection blocks Discord's unauthenticated request, so resolve the public staging endpoint first without using a protection-bypass secret.
