# Vercel status — experimental interaction endpoint, not the Gateway bot

## Current verified boundary

`../../gateway-bot/bot.py` is the full Gateway bot. This project's `app.py` is a separate FastAPI interaction endpoint for a partial migration; it does not start or connect the Gateway, load the SQLite database, or run background jobs. Do not use this endpoint as the production bot's Discord Interactions URL.

The serverless paths are currently out of sync:

- `core/discord_registration.py` declares `/ticket`, `/gw`, `/announce`, `/suggestions`, `/config`, and `/fylith` commands for a separate test application.
- `app.py` validates the original Discord signature, then calls `claim_interaction_receipt`, whose HTTP client forwards the original body/signature/timestamp to the Supabase Edge Function. The Edge Function verifies the signature again, claims the durable receipt, and returns any command callback. If the Edge Function accepts an interaction without a callback, the Python fallback only handles `/fylith status` and `/fylith operator-check`.
- `supabase/functions/fylith-receipts/index.ts` in this workspace contains additional announcement, config, suggestions and blacklist handler source. The connected Supabase project reports the deployed `fylith-receipts` function at version 10; its returned deployed source contains the early `/fylith` status/setup handlers but not those newer handlers. With that stale Edge version, new command requests can reach Supabase but receive no feature callback and fall through to the Python migration-preview response. Redeploying only Vercel would not activate the local Edge source.
- No serverless `stafflist` command exists. `/stafflist` belongs to the Gateway bot.

Consequently, registration metadata and green local interaction tests do **not** mean that `/config view`, `/stafflist`, announcements, suggestions or blacklist commands are available in the test Discord app. The 22-handler count in the rewrite plan describes local Edge source, not live deployed functionality and is not confirmed as the user's original “cmds left” metric.

## Gateway command availability

The Gateway bot syncs its global command tree in `Bot.setup_hook()` and syncs `/admin`, `/stafflist` and `/adminlog` as guild commands on `on_ready` (and when it joins a guild). `/config view` is a global subcommand. `/stafflist` is guild-scoped, Manager+-gated and needs the Server Members intent enabled both in the code/runtime and in the Discord Developer Portal. `/stafflist roles` additionally requires a configured starting role and uses roles with Discord's “Display role members separately” setting. Restart the Gateway bot after code updates and verify the command-sync logs; mocked tests do not verify live Discord registration.

## Vercel/Supabase verification snapshot

The connected Vercel account has separate `fylith` and `fylith-discord-staging` projects. The latest deployment details queried for the staging project and `fylith` project reported READY Preview deployments from commit `3b54bfe` on `arena/c5cafdd6-core-bot`. This does not establish that uncommitted workspace changes are deployed, that Discord can reach the endpoints, or that commands are registered. Deployment details report private deployments; prior staging notes record Vercel protection as blocking unauthenticated Discord requests. Do not use a protection-bypass secret in a Discord URL.

The Supabase project is active and its migration history contains the FyLith schema, guild configuration/audit/reset, suggestion configuration and blacklist migrations. This verifies database schema state only; it does not deploy the current Edge Function source or import the Gateway bot's SQLite config/blacklists. The isolated FyLith blacklist store starts empty and is not synchronized with the Gateway bot.

Registration requires a test-bot token whose application verification key exactly matches `DISCORD_PUBLIC_KEY`. Environment-variable values are sensitive and were not inspected. A past status response reported test-command registration at that time, but current registration and token/key matching were not verified in this check. Keep test secrets in Preview-only server-side settings; never put production credentials in Preview or in source/chat.

## Safe next steps

1. For Gateway commands, restart the actual Gateway process and check its global and guild command-sync logs. Test `/config view` with the configured Manager role, Discord Administrator, or owner. Test `/stafflist status`, configure with `/stafflist config starting_role:<role>`, then use `/stafflist roles`.
2. For the separate serverless test app, first make the Vercel dispatcher/registration manifest and Supabase Edge handler agree. Then deploy the Edge Function and Vercel Preview together, safely make the endpoint reachable to Discord, and perform signed end-to-end tests in a private staging guild. Do not switch the production bot's URL.
3. Run the complete acceptance checklist, including authorization, privacy, bot permissions, duplicate/retry behavior, storage isolation, and failure recovery, before describing the serverless handlers as live.

No production route has been changed. This remains an incomplete migration, not release certification or feature parity.
