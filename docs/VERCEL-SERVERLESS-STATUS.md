# Vercel status — experimental interaction endpoint, not the Gateway bot

## What is configured in source

- Root `app.py` is a FastAPI entrypoint for Vercel's Python runtime. The existing Vercel project is configured for the Python framework and repository root, and its previous production build failed because no Python entrypoint was present.
- `requirements.txt` includes FastAPI and PyNaCl for this endpoint.
- `GET /` reports an explicit experimental status. It does not claim that FyLith is online.
- `POST /api/interactions` verifies Discord's Ed25519 signature over the exact raw request body and timestamp, enforces a five-minute timestamp window and a 1 MB body limit, and returns PONG for a signed PING.
- Other valid command, component, and modal interactions receive a private “not supported yet” response; autocomplete returns no choices. No command callback is wired to this endpoint.

## Deployment boundary

This is a buildable, preview-only starting point—not a Vercel port of the bot. It does not connect to Discord's Gateway, use the bot token, load `bot.py`, access SQLite, persist state, or execute background workers. The working bot remains self-hosted.

Do not configure this experimental endpoint as the existing production Discord application's Interactions Endpoint URL. Doing so would route real commands and components to a handler that explicitly declines them. Use a separate test Discord application and a Vercel Preview deployment for verification. `DISCORD_PUBLIC_KEY` is the test application's public key, not its bot token; set it only in Vercel Preview when testing signature verification. No Discord credentials are required for the build itself.

The existing Vercel project is linked to the private GitHub repository's `main` branch. Its previous production build failed with `PYTHON_ENTRYPOINT_NOT_FOUND`; the root `app.py` added here addresses that entrypoint discovery issue. The PR produced a **READY Preview deployment** from the feature branch. After the merge, Vercel also started a **production-target** deployment; it was canceled before alias assignment so this incomplete handler would not be promoted. This confirms that a merge may start a production deployment even when project metadata appears to disable automatic Git deployments. A deployment is not proof that bot features work. Check the target before any future deploy; keep production Discord routing unchanged.

## Work required before a real Vercel migration

1. Inventory every command, component, modal, permission check, response and Gateway event; implement and test an HTTP interaction router rather than importing Gateway callbacks directly.
2. Move SQLite and local runtime files to approved durable shared storage. Design and test schema migration, transactions, concurrency controls, guild isolation, backup/restore and rollback. Function-local files and `/tmp` are not durable shared storage.
3. Replace continuous loops and timers with durable scheduled work or queues. Persist intent before Discord side effects, use idempotent claims, and expose reviewed recovery for uncertain outcomes.
4. Decide how to preserve member, role, message and reaction event features that do not arrive as HTTP interactions. Document any behavior that cannot be made equivalent.
5. Complete the private application, onboarding and configuration workflows, then test privacy, authorization, migration and recovery in an isolated staging guild.
6. Only consider production cutover after owner approval, end-to-end staging, backup validation, a maintenance window, and a tested rollback plan.

The serverless entrypoint is a deliberate staging step; it is not release certification, production deployment, or feature parity. The offline test suite covers signature validation and fail-closed behavior but cannot prove a Vercel deployment or live Discord interaction delivery.
