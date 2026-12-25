# Vercel + Supabase rewrite: scope and safe migration plan

## Decision

The target is a request-driven Discord application hosted on Vercel, with durable state in the isolated `fylith` schema of Supabase project `this-is-you`. Do not add a third always-on host. This is an approved architectural direction, **not a completed migration or a claim that the current bot works on those services**.

The current Discord.py bot is a Gateway-connected process. The current Vercel `app.py` is only an Ed25519-verified interaction scaffold. These are not interchangeable runtimes. The existing bot must be ported feature by feature; importing `bot.py` into a Vercel function will not work.

## Platform boundaries

- Vercel functions handle Discord HTTP interactions and brief request/response work. They must verify the exact raw request signature, acknowledge interactions within Discord's deadline, and never assume a warm process, local disk, or background task survives a request.
- Supabase Postgres is the durable store. Use only the `fylith` schema for new FyLith data. Do not place FyLith tables in `public`, alter unrelated schemas, or migrate live user data without a separately approved staging/backup plan.
- Scheduled/retry work must be represented as durable, idempotent database jobs and invoked by a supported scheduled request mechanism. A database job record alone does not execute itself.
- Bot and operator credentials must be server-side secrets. Never expose a bot token, Supabase service credential, or operator allowlist to browser/client code or logs. `DISCORD_PUBLIC_KEY` is a public verification key, not a bot token.

## Existing behavior found in source

The current source contains a large Discord.py feature set with many slash commands, persistent component views, six legacy text/prefix commands/groups, Gateway listeners, and worker loops. A source scan specifically found:

- Gateway message listeners in applications and tickets.
- Member removal/update listeners in applications and onboarding.
- Guild-channel update monitoring in category refresh.
- Raw reaction add/remove listeners in giveaways, reaction roles, and ticket ping.
- Long-lived workers in active winner roles, applications, category refresh, events, giveaways, health monitoring, LOA effects, private strikes, staff directory, onboarding, strikes, ticket assistance, tickets, and winner deadlines.
- The bot currently uses SQLite and local runtime files/transcripts.

These capabilities do not automatically carry over to HTTP interactions. Prefix commands and Gateway-only listeners have no equivalent incoming event in Discord's interactions endpoint. Some timed workers can be redesigned as durable scheduled jobs; every workflow needs an explicit conversion and recovery design.

## Proposed migration sequence

1. **Foundation (implemented, no production routing changes):** the FastAPI endpoint validates Ed25519 signatures and body size; the preview command registrar derives the application ID from the bot token and replaces commands only when Discord's returned verification key exactly matches `DISCORD_PUBLIC_KEY`. An empty/malformed `BOT_OPERATOR_IDS` list fails closed. Registration is time-bounded and cooldown-protected. Tests cover these behaviors.
2. **Data model (first slice implemented):** the `fylith` schema has interaction-receipt and server-installation tables, plus restricted SECURITY DEFINER RPCs. Broaden the repository/schema only as a feature port requires it. Do not copy the current SQLite file into the existing project.
3. **Interaction adapter (first slice implemented):** signed commands now flow Vercel → Supabase Edge Function → RPC. `/fylith setup` and `/fylith status` use Supabase-backed callbacks; `/fylith operator-check` is local and ephemeral. The endpoint's command manifest contains only these migration commands. Next add supported Discord REST operations and durable feature-specific handlers.
4. **Feature ports:** move one feature at a time, starting with low-risk configuration/status paths, then tickets/applications/etc. Each port needs parity/known-difference notes, authorization tests, retry/idempotency handling, and staging acceptance evidence.
5. **Event/job redesign:** obtain explicit per-feature decisions for functionality that currently depends on Gateway events or long-running workers. Do not silently drop member/message/reaction behavior or scheduled follow-ups.
6. **Staging only:** use the separate test Discord application and private test server, test with Preview-only credentials and isolated data, and keep production interactions routing and live data unchanged until the user explicitly approves a release plan.

## Explicit remaining decisions / blockers

- The user approved the two-platform constraint and understands that some Gateway-only functionality may be removed or redesigned. This does not yet identify which specific feature differences are acceptable; review them feature-by-feature before disabling existing behavior.
- The isolated schema currently has only two narrow tables for command deduplication and base server initialization; it is not the migrated bot database.
- A live branch-Preview root request reported `test_commands_registered: true`, confirming test-app command registration at that time. Operator-ID configuration remains unverified. The project uses SSO protection on deployments except custom domains, which prevents Discord's servers from reaching the endpoint unauthenticated. A safe public staging URL must be approved/configured before Discord HTTP interaction testing; do not use a protection-bypass secret in the interactions URL.
- Only three small setup/status/operator-check commands exist. No ticket/application/moderation feature ports, durable scheduled worker, or SQLite-to-Postgres data migration has been completed.
- The receipt ledger currently claims an interaction ID before the Edge Function performs the setup/status RPC. If that later RPC fails, a retry is rejected as a duplicate rather than re-running the command. This deliberately avoids double execution, but is a known availability gap; before relying on this for mutating features, make receipt processing and result replay atomic/durable (or use an explicit recoverable processing state).
- Keep the known signed-PING endpoint separate from the working bot. Do not represent its Preview as production-ready.

## Progress (2026-12-11)

- The local FastAPI interaction endpoint supports `/fylith status`, `/fylith setup`, and `/fylith operator-check`. Setup checks signed Discord Manage Server/Administrator permission, writes only a guild ID and timestamps, and creates no channels/roles/overwrites. Status is a ping-style check reporting server initialization, Supabase status-query latency, interaction-handler time, and per-instance—not service-wide—uptime. The operator check fails closed on an empty or malformed ID list.
- A signed PING or Preview status-page visit can register only the migration command set after the bot token's application verification key matches the test Preview public key. Registration is bounded to 1.5 seconds on the Discord PING path and five seconds on the human-facing status route, cached per warm instance, and does not log the token.
- Supabase has `fylith.interaction_receipts` and `fylith.guild_installations`; RLS is enabled, tables are inaccessible to API roles, and narrow `service_role`-only SECURITY DEFINER RPCs expose claim/setup/status behavior. Direct SQL checks confirmed permissions, idempotent claims, and guild setup/status; synthetic test rows were removed.
- Supabase Edge Function `fylith-receipts` is active at version 10, with JWT gateway verification disabled because it validates Discord's Ed25519 signature itself. It accepts only fresh signed application commands and returns ephemeral status/setup callbacks after durable processing. It stores no interaction content or user IDs.
- The local Vercel adapter now requires a successful durable claim and relays a validated ephemeral callback from Supabase. Cross-service behavior is covered with mocked HTTP tests; a live signed request has not been exercised.
- Latest validation: full offline suite **921 passed, 11 warnings, 24 subtests passed**; `compileall`, `git diff --check`, and esbuild bundling passed. A signed-request Node smoke harness with mocked RPCs verified the ping metrics, setup success, and authorization denial paths. Deno and Ruff were not installed; this is not a live signed Discord command test.
- Commit `b036bfd` is pushed to the active feature branch and has a READY Preview deployment (`dpl_6PxhW4uD1vQDs67R7bh6R8bv2UJF`). The live Preview status page reports that test commands registered successfully. Production Discord routing remains untouched.

## Completion criteria

Call this migration complete only after the approved command/feature inventory is implemented; tests cover all registered commands, components, permissions, persistence and failure recovery; Supabase migrations use only `fylith`; Preview/staging checks pass with the separate test app; scheduled work is proven durable; documentation explains known behavior differences; and a rollback path is rehearsed. Bot token and operator IDs can be the only values the user must supply only after any other required platform credentials and app configuration have been safely provisioned by the setup process.
