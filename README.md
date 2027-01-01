# FyLith

FyLith (pronounced “Fy-Lith”) is a self-hosted Discord bot for staff operations, moderation, support, and community management. It brings the recurring work of a staff team into one configurable bot: members can open tickets, apply for staff, complete onboarding, request leave, submit suggestions, and take part in events or giveaways; managers get guarded review, configuration, and recovery tools.

> [!WARNING]
> **Release candidate — staging required.** The current published source is `v28.29-rc1`. Automated tests pass, but this release has not been live-tested in a staging guild, upgraded against the operator's current database, or deployed. Do not treat the test suite as production approval.

## Contents

- [At a glance](#at-a-glance)
- [Feature catalogue](#feature-catalogue)
- [Command map](#command-map)
- [How workflows are designed](#how-workflows-are-designed)
- [Getting started](#getting-started)
- [Documentation](#documentation)
- [Development and tests](#development-and-tests)
- [Security and release limits](#security-and-release-limits)

## At a glance

| | |
| --- | --- |
| **Platform** | Discord, built with Python and `discord.py` |
| **Runtime** | Self-hosted; one bot process per local SQLite data directory |
| **Configuration** | Per-server settings, slash commands, menus, and permission checks |
| **Data** | SQLite plus private runtime files under `DATA_DIR` (defaults to `data/`) |
| **Current release** | `v28.29-rc1` — release candidate, not production-certified |

FyLith is a broad staff-management bot rather than a single-purpose ticket or moderation bot. The feature catalogue below describes the main workflows; available commands depend on each server's configuration, the caller's role, and Discord's own permissions.

## Feature catalogue

### Support tickets and staff assistance

- Configurable ticket panels and intake questions, ticket creation, assignment/claiming, and staff/member access controls.
- Ticket actions include adding or removing members, renaming, closing, requesting closure, cancelling a pending close, and reopening with close/reopen history.
- Transcripts and saved ticket history support continuity; manager tools can restore saved history or inspect an uncertain restore.
- Ticket categories can be registered and used to move tickets. Optional managed category refresh is disabled until a manager explicitly configures it.
- Private escalations let staff ask managers to review a ticket. Ticket assistance also supports winner reminders and status/reconciliation for uncertain deliveries.
- Configurable ticket notification roles let members opt in to category-specific pings. Blacklists and test-ticket panels provide separate controls for access and safe testing.

### Giveaways, winner tickets, and events

- Create and schedule giveaways, manage entries, edit or end an active giveaway, inspect giveaway details, and reroll completed results.
- User/role blacklists and configured creator, end, and reroll permissions provide server-side controls.
- Winner tooling covers deadline reminders, winner-ticket workflows, and an optional Active Ticket role. Status and manager reconciliation commands exist for uncertain messages, archives, and role changes.
- Create and announce server events, list upcoming events, collect participants, and close an event with an optional winner announcement.

### Moderation and mention controls

- Moderation actions include warnings, timeouts/mutes, kicks, bans, and message cleanup, with command-specific role authorization.
- Moderation logs, proof threads, pending-case inspection, and private case lookup support follow-up and auditability.
- Managers configure the roles allowed to use each moderation action and the logging destination; privileges for one action do not automatically grant every other action.
- Ping protection can manage direct-mention protection through a configured AutoMod rule. Announcement commands support plain text or embeds; mentions are opt-in per post rather than enabled globally.

Discord's own permission model still applies: role hierarchy and bot permissions can block actions, and server owners/administrators can bypass ordinary channel restrictions.

### Staff applications and onboarding

**Applications**

- Managers configure the panel, questions, review and archive destinations, reviewer/accepted roles, cooldown, instructions, and optional onboarding handoff.
- Applicants start or resume a saved draft through the panel and answer a sequential DM form. Reviewers work in a verified private channel, can request more information, and record reasoned accept/deny decisions.
- Accepted roles, applicant notifications, review/archive messages, and onboarding handoffs have status and recovery tools. Applications are **closed by default**; managers explicitly open or close submissions.

**Onboarding and staff resources**

- Staff onboarding is available through `/onboarding` and `/staff-onboarding`. Managers configure the consent panel, private audit destination, trigger roles, and private notebook categories.
- Optional role-specific resources include welcome, guide, rules, training, responsibilities, and support content. A configured checklist can gate completion; optional completion roles can be granted after requirements are met.
- Members can privately view their training, notebook, guide, rules, and progress resources. Managers have readiness, preview, status, and recovery tools for delivery and unresolved operations.
- The onboarding setup is still command-led; a complete unified setup wizard and readiness inventory are not finished.

### Leave, staff directory, and activity

- The `/loa` workflow supports private leave applications, manager review, extensions or cancellation requests, decision/status/history views, and active leave lists.
- Approved leave can drive configured role and nickname changes on UTC dates. Managers can end an active leave early and inspect or reconcile automation issues.
- Staff tools provide role-aware help and private access to staff resources. Activity views track ticket and giveaway contributions, including staff-only weekly/all-time leaderboards and a member's own statistics.
- Staff directory/listing functionality can publish role- or tier-based staff views; managers control which roles are included.

### Suggestions, reaction roles, announcements, and server setup

- Suggestions can be submitted to a public destination and reviewed in a Manager+ channel, with status controls and voting components.
- Reaction-role panels map a configured emoji/reaction to a role; managers can inspect and remove mappings.
- `/config check` is read-only and reports configuration, channel, role, permission, and feature-readiness issues. `/config aio` previews missing resources and requires confirmation before creating them; it is create-only and does not silently move or re-permission existing channels.
- Private Manager+ health alerts can report permission changes affecting configured destinations. Category refresh, application delivery, onboarding delivery, and other features have explicit status/recovery paths where supported.

### Operator controls and diagnostics

Authorized bot operators have a separate audited super-user dashboard for runtime status, diagnostics, database connectivity, loaded components, logs/audit history, maintenance controls, and guarded operational actions. `/su` is intended for authorized operators only; ordinary server managers do not automatically receive operator access. The legacy `/fylith` group provides `/fylith status` (Gateway/database health and per-server initialization marker), `/fylith setup` (manager/admin-only, records initialization without changing channels or roles), and `/fylith operator-check` (reports only whether the caller is in the configured operator list). Use `/config check` for the detailed server-readiness report.

### AI assistant (optional)

FyLith can host the Gemini-powered AI assistant in the **same Discord bot process**. It does not start a second Discord client and uses the existing `DISCORD_BOT_TOKEN`. Leave `GEMINI_API_KEY` empty to disable AI without affecting the core bot.

Configure `GEMINI_API_KEY` and `AI_CHANNEL_ID` in the private host environment. The AI feature stores its own data in `DATA_DIR/ai.sqlite3`, with separate AI backups and private project files under `DATA_DIR/ai-workspaces`; it does not share or migrate the core staff-management database. The `/ai` command group provides personal AI character settings, server knowledge and safety settings, image generation, and private coding workspaces. Text conversations are answered in the configured AI channel; explicit mentions/replies can also trigger responses elsewhere when the AI conversation mode is enabled.

Optional `TAVILY_API_KEY` enables live web search. Optional `RUNNER_GITHUB_TOKEN` enables remote Python/Gradle workspace builds through the repository's GitHub Actions workflow. Keep these credentials in the hosting provider's private environment settings, never in Git.

## Command map

These are entry points, not a complete list of subcommands. Discord may hide a command when the bot's installation/integration permissions or the user's server permissions do not allow it. Some workflow panels and buttons are used alongside commands.

| Workflow | Main command groups / examples |
| --- | --- |
| Tickets | `/ticket`, `/tickets`, `/reopen`, `/closerequest`, `/ticket-assistance`, `/test-tickets` |
| Giveaways and winners | `/gw`, `/winner-deadline`, `/active-ticket-role` |
| Events and moderation | `/event`, moderation action commands, `/modconfig`, `/ping-protection`, `/announce` |
| Staff lifecycle | `/applications`, `/onboarding`, `/staff-onboarding`, `/loa`, `/staff`, `/weekly`, `/strikes`, `/private-strikes` |
| Configuration and health | `/config`, `/health`, `/ticket-refresh` |
| Community participation | `/suggestions`, `/reactionrole` |
| FyLith status and setup | `/fylith status`, `/fylith setup`, `/fylith operator-check` |
| Operator-only | `/su` (authorized operators only) |

Use Discord's slash-command picker for the current registered command schema, then consult the [project guide](docs/BOT-GUIDE.md) and each feature's readiness/status command for server-specific setup.

## How workflows are designed

FyLith favors explicit configuration and safe, inspectable side effects:

- **Privacy first:** application answers, appeals, staff notebooks, and manager reviews should only go to verified private destinations.
- **Authorization at the action:** privileged commands and interactive buttons check the caller server-side; hiding a command in Discord is not the only security check.
- **No blind retries:** message sends, role changes, and resource creation can succeed even when a response is lost. Uncertain operations should be inspected against actual Discord state before reconciliation.
- **Preview before change:** configuration tools report their plan and require confirmation for resource creation. Existing resources should not be changed implicitly.
- **Durable records:** SQLite stores guild settings and workflow state; runtime files and transcripts must be protected with the same care as the database.

These safeguards reduce risk but do not make a server private from its owner or administrators. Channel permission overwrites cannot constrain Discord administrators.

## Getting started

FyLith is self-hosted. Start with an isolated test environment, not the live bot or its data directory.

### Prerequisites

- Python 3.11 or newer on a Linux/Unix host.
- A Discord application and a private staging guild. Enable the required Members and Message Content privileged intents.
- Appropriate bot permissions and role hierarchy for the features you plan to test.
- A private, durable local data directory. Run one process per SQLite directory; do not use a network or multi-writer filesystem.

### Install and configure

Follow [Install v28.29-rc1](INSTALL-V28.29-RC1.md) for the complete fresh-install and upgrade-rehearsal instructions. The short version is:

1. Create a virtual environment and install `requirements.txt`.
2. Set `DISCORD_BOT_TOKEN` and an absolute `DATA_DIR` in a protected local environment file; create the dedicated runtime directory with mode `0700` (for example, `mkdir -p /absolute/private/path && chmod 700 /absolute/private/path`) and never commit `.env`. On POSIX, startup refuses a broader existing `DATA_DIR` rather than silently weakening privacy.
3. Start the bot in the staging guild and check startup logs, slash-command registration, persistent views, and permission errors.
4. Configure the channels, roles, and privacy rules for the workflows you intend to test. Keep applications closed until their own readiness checks pass.
5. Complete the [staging acceptance checklist](docs/STAGING-ACCEPTANCE.md) before planning a production upgrade.

For backups, migration rehearsal, deployment, monitoring, and rollback, follow the [production readiness runbook](docs/PRODUCTION-READINESS.md). A passing migration rehearsal does not replace restoring a backup and testing it in isolation.

The Vercel/Supabase serverless code has been removed from this repository; this project now contains only the Gateway bot. The connected Vercel and Supabase cloud projects were left untouched. Their Vercel Root Directory settings still point to `vercel-supabase`, so deployments from this repository will need an explicit settings change or the code restored before they can build.

## Documentation

| Document | What it covers |
| --- | --- |
| [Install v28.29-rc1](INSTALL-V28.29-RC1.md) | Requirements, fresh staging setup, and safe upgrade rehearsal. |
| [Bot project guide](docs/BOT-GUIDE.md) | Detailed feature behavior, setup, permissions, and operational notes. |
| [Work in progress](docs/WORK-IN-PROGRESS.md) | Current source status, offline validation, and release blockers. |
| [Staging acceptance](docs/STAGING-ACCEPTANCE.md) | Live-guild checks for applications, onboarding, moderation, permissions, and recovery. |
| [Production readiness](docs/PRODUCTION-READINESS.md) | Backups, migration rehearsal, deployment, monitoring, and rollback. |
| [Bot ideas](docs/BOT-IDEAS.md) | Proposed future features, not implementation commitments. |
| [v28.29 setup](V28.29-SETUP.txt) · [release notes](V28.29-RELEASE-NOTES.txt) | Version-specific setup steps and change summary. |

## Development and tests

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -p no:cacheprovider -q
```

The current local Python 3.11 Gateway suite is **938 passed, 1 upstream deprecation warning, 15 subtests passed** (before the latest selector regression tests). GitHub Actions is configured to run the offline suite on pushes to `main` and `arena/**`, pull requests, and manual dispatch, across Python 3.11 and 3.13. Offline tests do not contact Discord and cannot prove live permissions, message delivery, production database safety, or deployment readiness.

## Security and release limits

This is a private-source project, not a hosted service. Runtime data may contain sensitive staff and applicant information. Never commit or share bot tokens, `.env` files, live databases, backups, transcripts, staff records, application answers, or appeal content. Keep backups encrypted/access-controlled and separate from the source checkout.

Before an upgrade, stop the bot cleanly, take and verify a complete backup (including transcripts and runtime configuration), rehearse migrations on a disposable copy, and test a restore in isolation. Deploy only after staging sign-off. Do not blindly retry an ambiguous Discord action; inspect actual server state and use the documented manager reconciliation path.

Known release limits: no production deployment or live Discord verification is claimed; the unified guided setup/readiness inventory is incomplete; the previously reported onboarding delivery issue and giveaway-winner job still need investigation against actual server-side state. See [Work in progress](docs/WORK-IN-PROGRESS.md) and [Production readiness](docs/PRODUCTION-READINESS.md) for current gates.
