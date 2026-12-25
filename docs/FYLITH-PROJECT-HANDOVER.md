# FyLith project handover

**Purpose:** continuity brief for a future chat or contributor. This captures the repository, ticket architecture, current work, decisions, and safe next steps. It is a point-in-time snapshot; verify live GitHub and repository state before acting.

> **Privacy:** This document intentionally contains no bot tokens, `.env` values, database contents, member data, staff records, ticket transcripts, or private server IDs. Keep runtime data and credentials outside version control.

## 1. Executive summary

**FyLith** (pronounced **Fy-Lith**) is a self-hosted Discord staff-management bot written in Python with `discord.py`. Its main code is organized into `cogs/` for Discord commands and interactive workflows, `core/` for reusable policy/storage/recovery code, and `tests/` for offline tests. SQLite stores guild configuration and workflow state; local runtime files, including transcripts, live under `DATA_DIR` (default `data/`).

The active ticket work has two parts:

1. A staff-only handover workflow was implemented and pushed on the Arena branch. It transfers an open support ticket to a configured staff-team category, syncs category permissions while restoring ticket-owner access, records the reason/notes, releases the prior claim after confirmation, and writes an embed in the ticket.
2. A detailed plan exists for replacing the current `/ticket panel` command with top-level `/sendpanel` and `/multipanel`, backed by independently configurable panel definitions. **No panel-overhaul implementation has started.** The user confirmed that `/ticket panel` is the legacy command they mean.

The handover code and panel plan are in open PR #9 to `main`. The pull request is pushed and its GitHub test checks passed, but the PR has not been merged. Unrelated notebook/onboarding work remains in the local worktree and was deliberately excluded from the PR.

## 2. Repository and Git state

- **Canonical remote:** `https://github.com/f-oxira/Fylith.git` (`origin`). A previous rejected push was caused by an out-of-date local branch/history, not the renamed repository URL.
- **Current branch:** `arena/c5cafdd6-core-bot`. Arena pins this session to that branch. Do not create/switch to another branch or push directly to `main` from this session.
- **Current branch head at the last check:** `1601f2ae46d69780f5c7213a2d904f5f1430e72b` (merge of current `main` into the active feature branch).
- **Current `main` at the last check:** `594c022cc661678dad939acbe863629619a83fa7`.
- **PR:** [#9 — Add staff ticket handovers](https://github.com/f-oxira/Fylith/pull/9), base `main`, head `arena/c5cafdd6-core-bot`.
- **PR state:** open, merge state clean. Both GitHub Offline tests checks reported success. No merge has been performed.
- **Feature commit:** `8b50055121a89946aaaa1018d8e8971f7803b6a6` (`feat: add staff ticket handover`). The branch also has merge commit `1601f2a` bringing in current main.

### Local work that must be preserved

At the last `git status`, the working tree had uncommitted onboarding changes in `bot.py`, `cogs/onboarding_config_ui.py`, `cogs/staff_onboarding.py`, `cogs/staff_onboarding_commands.py`, `core/database.py`, `core/staff_onboarding.py`, `core/staff_onboarding_schema.py`, and several onboarding/startup tests. There were also untracked `cogs/notebook_commands.py` and `tests/test_notebook_commands.py`.

This work is separate from PR #9. Do not run `git add .`, reset, clean, or force-push. Stage only explicitly intended files/hunks. The user has standing notebook requirements: use the `【📗】username-notebook` format, use their specified welcome embed when notebooks open, provide `/notebook guidechannel channel:`, and keep README edits separate from notebook implementation. Exact requested welcome-message wording should be retrieved from the earlier conversation/user source before changing it; it is not reproduced here.

### Route to main

The safe route is a pull request from the pinned active branch. For PR #9, check current status with `gh pr view 9` / `gh pr checks 9`. Merge only when explicitly requested and approved, using the explicit PR number (for example, `gh pr merge 9 --merge`). Do not force-push or target `main` with `git push`.

## 3. Bot architecture and broader feature map

### Entry points and shared code

- `bot.py`: bot setup, cogs, slash-command tree and persistent views.
- `cogs/`: feature cogs and Discord-facing slash commands, buttons, modals, and views.
- `core/`: database/schema, config defaults, permission policies, reusable services, persistence, and conservative recovery helpers.
- `tests/`: offline tests; live Discord behavior still needs staging validation.
- `core/config_store.py`: deep-merged per-guild defaults and config persistence.
- `core/database.py`: SQLite schema/migrations and common data operations.
- `core/interaction_errors.py`, `core/checks.py`, `core/runtime_control.py`: common interaction safety, authorization, and runtime guardrails.
- `docs/BOT-GUIDE.md`, `docs/WORK-IN-PROGRESS.md`, `docs/PRODUCTION-READINESS.md`, `docs/STAGING-ACCEPTANCE.md`, and `docs/BOT-IDEAS.md`: current guide, status, release/runbook, staging checklist, and proposal backlog.

Feature areas include tickets and ticket assistance, giveaways/winner tickets, staff applications, staff onboarding/notebooks, leave of absence, moderation/strikes/appeals, events, suggestions, reaction roles, ticket pings, health/diagnostics, configuration readiness, and operator tools. The README and guide describe these at a high level; use source and tests as the authority for exact behavior.

### Operational principles already present in the codebase

- Recheck authorization in the server-side callback; hiding a slash command is not a security boundary.
- Validate Discord guild/channel/category/role identities and effective bot permissions before mutation.
- Treat ticket transcripts, private reports, appeals, application answers, and staff notebooks as sensitive data.
- Preserve explicit permission and privacy invariants, including the fact that Discord administrators bypass ordinary channel overwrites.
- Persist intent before ambiguous external side effects when practical; do not blindly retry a timed-out Discord operation if the first request may have succeeded.
- Keep migrations additive and preserve existing records. Prefer status/reconciliation tools over guessing or deleting uncertain state.
- Test offline, then stage on a private Discord guild. Passing tests are not evidence of a production deployment or live-server audit.

## 4. Current ticket system: source map and behavior

### Main modules

- `cogs/tickets.py`: ticket opening, panel buttons, intake modals, ticket actions, claims/unclaims, add/remove members, rename, transcripts, `/ticket info`, Manager+-only `/ticket search`, close/reopen, status history, reminders, and related lifecycle code.
- `cogs/ticket_categories.py`: `/tickets` category registration/creation and ticket `move` / `moveany` operations.
- `core/ticket_permissions.py`: safe category-overwrite copy and explicit owner/bot access helpers.
- `core/category_refresh.py`, `core/category_refresh_schema.py`, `core/category_refresh_service.py`, `cogs/category_refresh.py`: opt-in managed category permission refresh, audit, and review paths. It is disabled until configured.
- `cogs/test_tickets.py`, `core/ticket_assistance_schema.py`: isolated ticket testing and ticket assistance/escalation-related schemas.
- `core/ticket_restore.py`: saved-history restoration support.
- `core/database.py`: ticket records, status history, transcript metadata, claims, close/reopen state, migrations, and the new handover journal.

### Existing `/ticket panel` command

The command is technically **`/ticket panel`**, nested under the `/ticket` command group. It currently posts one of two hardcoded panels: General Support or Staff Report. The built-in view uses fixed custom IDs `panel:general` and `panel:staff_report`, fixed embed copy, and one button for each panel type.

Current per-guild panel settings are only two pairs:

- `channels.general_panel_channel_id` and `tickets.panel_message_general`
- `channels.staff_panel_channel_id` and `tickets.panel_message_staff`

Panel button handling resolves the ticket type from its fixed custom ID, checks the configured panel channel, looks up questions by the clicked message ID, and opens a ticket modal. `ticket_panel_questions` is keyed by `(guild_id, message_id, position)`, not a stable panel definition. The current question commands are Manager+-restricted and accept only one of the two configured message IDs; current limits include at most five questions, label up to 45 characters, per-question length up to 1,000, and combined answer text up to 2,000 characters.

This architecture is the key obstacle to multi-panel support: panel identity is conflated with the published Discord message and hardcoded ticket type. A scalable version needs a stable panel record, independent of each publication, with questions/config attached to that stable ID.

### Ticket types, access, and permission safety

The core types include general support, staff report, and winner tickets. There are additional isolated test tickets and Manager-only recreated tickets. `can_manage_specific_ticket` applies stricter rules for reports and Manager-only tickets; do not broaden access while generalizing panels.

`core/ticket_permissions.py`:

- refuses a parent category visible to `@everyone`;
- copies the category's current overwrite map, resolving role overwrites safely;
- provides a helper to grant a ticket opener or bot individual access without discarding unrelated member permissions.

Category refresh is an optional managed feature and has durable state/audit handling. Existing `/tickets move` intentionally moves with permission sync disabled and preserves channel overwrites. The new handover workflow is separate and intentionally replaces ticket overwrites with the destination category's access plus owner/bot grants.

### `/ticket info` and `/ticket search`

`/ticket info` is ephemeral. It permits the ticket creator or authorized staff and shows subject, type, status, created time, creator, close time/actor, claimant, claim time, staff-only claim reason, transcript DM status, and whether the transcript archive was saved/delivered. It no longer displays the local transcript path.

`/ticket search` is an ephemeral Manager+-only search by ticket creator with all/open/closed filters. It returns at most 20 recent ticket metadata rows, excludes test-lab records, and does not reveal transcript contents. Sensitive staff-report subjects remain restricted to Manager+ under the bot's sensitive-ticket policy.

## 5. Implemented staff handover (PR #9)

### Command and authorization

- **`/handover category`** is the staff operation, used inside a registered open ticket.
- It only accepts ordinary live general-support tickets. Closed tickets, staff reports, winner tickets, test tickets, and Manager-only reopened tickets are rejected.
- Staff must be allowed to manage the ticket under existing role policy. Category configuration/record recovery commands are Manager+-only; configured ticket staff can view the destination-category list.

### Destination configuration

- `/handover-config add category` adds a category as a destination.
- `/handover-config remove category_id` removes it, including stale/deleted IDs.
- `/handover-config list` displays configured destinations.
- `/handover-config status` and `view` inspect handover history.
- `/handover-config resolve` is for Manager+ manual recovery after inspecting actual Discord state.
- Destinations are stored separately in `channels.handover_category_ids`; they are not the same list as ordinary `/tickets move` destinations.
- Destination must be a private category, not reserved for reports/winner/reopen/test policies. The bot must have View Channel, Send Messages, Embed Links, Read Message History, and Manage Channels in the target category. It needs Manage Channels in the ticket. Owner membership must be verified.

### Normal flow and consistency

1. The category command performs an initial ticket/staff/category check and opens a modal for a required reason and receiving-team notes.
2. On submit, the bot revalidates under the ticket close lock; settings or ticket state may have changed while the modal was open.
3. It prepares an overwrite plan by copying destination-category permissions, then restores the opener's access and bot access. It validates Discord's overwrite limit.
4. Before making the Discord API change, it stores a durable handover intent with old/desired overwrite snapshots, target baseline, source/target category, actor, reason, and notes.
5. It edits the channel category and overwrites, fetches the channel again, and requires an exact match with the planned category and overwrite snapshot.
6. Only after verified success does it update ticket category metadata, clear the previous claim, update an enrolled permission-refresh baseline, and write audit/status history.
7. It posts an embed with reason, receiving-team notes, from/to, and actor. User-supplied mentions do not trigger pings.

Ambiguous API/DB/message outcomes are recorded and block a second handover until reviewed. Recovery checks the exact saved permission/category snapshots; it should not infer success from a timeout.

### Distinction from existing move command

`/tickets move` continues to preserve current overwrites (`sync_permissions=False`). Handover deliberately syncs to the receiving category's overwrite policy and then restores the opener and bot. This difference is intentional.

## 6. Ticket panel overhaul plan (no implementation yet)

Plan file: `docs/tickets/panel-overhaul-plan.md`.

The user confirmed the intended migration: remove the existing **`/ticket panel`** posting subcommand and add top-level **`/sendpanel`** and **`/multipanel`**. Do not remove unrelated commands called “panel.”

### Requested outcome

- Each panel should have its own category, access/permission rules, public panel embed/message, ticket welcome embed, and intake form; other panel-specific settings may be added after scope is decided.
- `/sendpanel` publishes one saved panel.
- `/multipanel` opens an ephemeral manager setup flow to select configured panels, choose all or a subset, explicitly order them, preview the combination, and publish it.
- The final published multi-panel message should route each selected choice into that panel's own configuration.

### Recommended architecture in the plan

- Durable per-guild panel IDs; never treat a message ID, panel name, or category ID as the panel identity.
- Separate panel definitions from publication records. Store each publication's channel/message ID and ordered panel membership.
- Move question storage from message ID to panel ID, with an additive SQLite migration preserving existing General Support and Staff Report panels/questions.
- Use stable/versioned component IDs. At interaction time verify guild, publication, panel enabled state, panel membership, access policy, blacklist/limit, and privacy.
- Keep a compatibility window or clear migration behavior for old fixed-ID panel messages.
- Keep public panel embed, multi-panel outer embed, and in-ticket welcome embed as separate templates.
- Discord select menus are limited to 25 options, so provide pagination or an explicit supported maximum. Multi-select ordering should not be assumed; use a separate reorder step.
- Preserve staff-report privacy, winner/test/Manager-only rules, category privacy checks, bot permissions, owner access, mention restrictions, and overwrite limits.

### Product decisions still open

- Whether members choose a panel from a dropdown or buttons in the final published multi-panel message (plan recommends a dropdown for larger lists).
- Whether panel creation/editing is handled through slash-command modals/wizards or a dashboard (the repo currently has no web dashboard).
- Which settings are MVP versus later: roles/category/embed/questions versus pings, limits, transcripts, close policy, logs.
- Whether `/sendpanel` republishes or updates a known message by default; whether multiple copies are allowed.
- Compatibility duration for old General Support/Staff Report messages.

Do not start implementation until those choices are confirmed. Use the plan's acceptance criteria for migration, ordering, privacy, persistent interactions, and tests.

## 7. Tickety research and reuse boundaries

The user means the current **tickety.top** product. Public documentation was available; current backend source was not found in the public materials consulted. The docs describe per-panel support roles/categories, overflow categories, and dashboard ticket management with live follow-up and transcript handling. A separate archived GitHub repository named `Aayush-683/Tickety` is an older Discord.js v13 project; it was not established as the source for the current tickety.top product.

Use the current product's documented ideas only as broad UX inspiration. Do not copy their source, branding, text, or proprietary UI. The older archived code has brittle patterns (for example, ticket identification by channel names/topics and replacing the entire overwrite list for member add/remove); do not port those patterns into FyLith. FyLith already has stricter durable-ticket, privacy, and permission-refresh mechanisms that must remain authoritative.

## 8. Testing, warnings, and deployment status

### Test evidence

- Latest full local offline suite for this workspace on Python 3.11: **974 passed, 1 warning, 59 subtests passed**. Python compileall, dependency consistency, and whitespace checks also passed.
- CI is now configured to test Python 3.11 and 3.13; Python 3.13 could not be exercised in this local environment. No live Discord, production, or deployment checks were performed.
- PR #9 GitHub Offline tests: both checks passed; PR remains open and unmerged.
- No live Discord staging, production deployment, or current operator-database upgrade was performed or claimed.

### Known warnings

- The current `pytest.ini` sets `asyncio_default_fixture_loop_scope = function`; the previous unset-scope warning is resolved.
- Python 3.11 emits an upstream `audioop` deprecation warning from `discord.py`; a conditional `audioop-lts` dependency is included for Python 3.13+, which the updated CI matrix is configured to exercise.
- A production class named `TestTickets` was being mistaken for a test during collection; the test now imports it under a non-`Test*` alias. Keep future production imports aliased rather than suppressing collection globally.
- Older assertions using `discord.ui.TextInput.label` should inspect `to_component_dict()` instead; the active LOA and test-ticket assertions have been updated.

These warnings do not fail the suite. Keep dependency/runtime deprecations visible and resolve them through supported dependency or application updates rather than blanket warning suppression.

## 9. Safe continuation checklist

When continuing in a new chat:

1. Read this document, `docs/tickets/panel-overhaul-plan.md`, and the current GitHub state of PR #9.
2. Check `git status` before editing. Preserve all onboarding/notebook changes; never stage all files indiscriminately.
3. Confirm PR #9 is still open/clean and checks still pass. It is pushed but not yet on `main` until merged.
4. If user asks to merge, use `gh pr merge 9 --merge` (explicit PR number) only after confirming current state; do not push directly to `main`.
5. For the panel overhaul, treat `/ticket panel` removal as confirmed, but get remaining product decisions in section 6 before coding.
6. Keep ticket privacy and staff-report restrictions. Build on current ticket records and existing permission helpers; do not make custom panels a bypass around ticket authorization.
7. Run focused and full offline tests, then request a staging Discord test before any production claim.
8. Never copy tokens, private database files, transcripts, member data, or staff records into docs, commits, or chat.

## 10. Reference paths

- `bot.py` — entry point and command/view registration.
- `cogs/tickets.py` — ticket panel, creation, commands, info, claims, transcripts, close/reopen.
- `cogs/ticket_categories.py` — ticket destination configuration and move commands.
- `cogs/handover.py`, `core/handover.py` — staff handover flow and helpers (PR #9).
- `core/ticket_permissions.py` — category permission copying and access grants.
- `core/category_refresh*.py`, `cogs/category_refresh.py` — managed permission refresh.
- `core/database.py`, `core/config_store.py` — persistence, schema, config defaults.
- `cogs/test_tickets.py`, `cogs/ticket_assistance.py`, `core/ticket_restore.py` — test tickets, assistance, history restoration.
- `docs/tickets/panel-overhaul-plan.md` — detailed future panel plan.
- `README.md`, `docs/BOT-GUIDE.md`, `docs/WORK-IN-PROGRESS.md`, `docs/STAGING-ACCEPTANCE.md`, `docs/PRODUCTION-READINESS.md` — broader project description and operational docs.
