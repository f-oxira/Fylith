# Discord staff management bot — project guide

> Status note: See `docs/WORK-IN-PROGRESS.md` for the latest status; it supersedes older implementation claims below.

**Repository status:** v28.29-rc1 release candidate on the v28.28 baseline. This guide describes checked source and known project history, not a live server audit. No deployment, live Discord test, or diagnosis of the previously reported onboarding delivery failure is claimed.

**Privacy:** this guide intentionally contains no tokens, private configuration, database contents, staff records, appeal text, or transcripts. Server owners should keep those out of source control. Discord server administrators can bypass ordinary channel permission restrictions.

## 1. What this project is

A Python/discord.py bot combining ticket handling, giveaways, staff administration, moderation, staff onboarding, strikes, and operational tools. `bot.py` is the entry point; `cogs/` contains Discord feature modules; `core/` contains storage, schema, security checks, and recovery services; `tests/` holds the automated tests. `docs/handover/` records the requested future work and design constraints. The original handover described a cog-only archive; its 41 non-initializer cog files were compared with the full v28.28 source and matched. The complete local repository also has startup and core files.

The bot requests member, message-content and reaction intents. Its runtime data lives under `DATA_DIR`, defaulting to `data/` relative to the bot source. SQLite stores guild configuration and operational records; local storage also holds runtime files. Keep that directory durable and private. Before changing versions, take a consistent backup of the whole runtime data and configuration; keep a separate copy and the previous working version. A source archive is not a database backup.

## 2. Status at a glance

- **Existing v28.28 functionality:** retained in source. See `V28.28-SETUP.txt` and `V28.28-RELEASE-NOTES.txt` for baseline setup and behavior.
- **Strike appeals:** issuance DMs can offer an appeal; private authorised accept/deny decisions use atomic canonical strike removal and audit history. Manager commands inspect and reconcile outcome DM states. Uncertain delivery is not blindly retried.
- **Staff applications:** `/applications` is registered but submissions are closed by default. Managers configure channels, roles and questions; applicants complete a persisted multi-step form; reviewers act only in a verified private channel. Decisions, archives, applicant DMs, role grants and optional onboarding handoffs have durable state and recovery/status commands. `/applications open` fails closed until core resources, privacy, permissions, active questions and the live panel are verified.
- **Onboarding:** both `/onboarding` and `/staff-onboarding` remain available. Required checklist tasks gate completion in addition to legacy private notebook/resources; configured completion roles use durable intents. `/onboarding readiness` checks operational configuration, and `/onboarding preview` displays the member journey privately without making changes. The setup remains command-led and is not yet a single comprehensive guided wizard.
- **Configuration readiness:** the existing dashboard, read-only `/config check` and confirmation-first create-only `/config aio` remain. Comprehensive readiness contracts for every feature and a resumable cross-feature setup wizard are still outstanding.
- **Release status:** offline tests pass, but no live Discord staging test, upgrade against the operator's current database, or deployment has been performed. See `docs/WORK-IN-PROGRESS.md` for release gates.

The handover requirements describe the requested scope, not proof that each feature is live-verified. Review `docs/handover/REQUIREMENTS.md` and `TEST_PLAN.md` for acceptance criteria.

## 3. Configuration and safe setup

`/config dashboard` links configuration areas, including moderation, onboarding, announcements and the update workflow. Related standalone configuration commands remain available. `/config aio` previews missing resources and requires confirmation before creating them. The v28.28 update path is create-missing-only: it does not automatically move, delete, edit or re-permission existing channels, and does not automatically replace existing panel messages. Stale IDs, ambiguous names and uncertain creates require review rather than guessing. Check `/config aio-status` and use the documented `/config aio-resolve` process only after inspecting Discord state. Discord does not support nested categories.

`/config check` and the `/config aio` preview also surface role, ticket, giveaway, suggestion, moderation, strike, LOA, per-event, application, onboarding and private-strike readiness summaries. Onboarding's shared readiness checks report the same core blockers in both `/config check` and `/onboarding readiness`. AIO remains create-only and does not modify existing resources. This is still a partial inventory; it does not replace feature-specific configuration pages or a complete cross-feature wizard. Configured IDs alone do not demonstrate operational readiness. Check resource existence and channel type, effective permissions, role hierarchy, bot access and privacy yourself. Administrators can see otherwise restricted channels. Review server permissions and the bot console in a controlled test server before a production rollout.

## 4. Tickets and giveaways

The ticket system includes configurable panels and questions, ticket creation and controls, claiming and unclaiming, member management, close/reopen history, transcripts, blacklists and restoration/recovery features. It includes ticket assistance, ping controls, category handling and isolated test-ticket tooling. Ticket and transcript data are sensitive; verify effective access before use and review ambiguous operations rather than repeating them.

Giveaway modules cover creation, scheduled posts, entries, ending and rerolling, blacklists, winner handling, deadlines and a configurable active-winner role. Where a job has a reserved or uncertain side effect, an absent exact marker alone is not proof that nothing was created. One previously observed giveaway-winner job remains unresolved: do not clear its reservation or force a retry without a backup and review of the actual live state.

## 5. Moderation and staff management

`/modconfig menu` and the moderation dashboard configure the roles allowed to use each moderation action separately, plus the moderation log channel. Actions use their own configured roles rather than inheriting access from unrelated staff permissions; the server owner is an action override. The existing moderation flow requires its logging preflight and tracks proof-thread/log delivery. `/modconfig pending` helps inspect unresolved records.

Discord does not permit timing out the server owner or administrators, and normal channel overwrites do not bypass Administrator. This project must not claim otherwise or silently remove roles to work around it. A warning is distinct from a Discord timeout. Actual permission and role-hierarchy checks must still succeed on the server.

Other staff modules cover staff directory and activity, training, leave of absence, events, health monitoring, suggestions, reaction roles, and ping protection. These are separate features with their own configuration and permissions. The leave-of-absence workflow is not the requested staff recruitment application system. Category refresh is disabled by default and requires explicit manager configuration and confirmation.

## 6. Existing onboarding

Both `/onboarding` and `/staff-onboarding` expose the existing command group; this alias is not the complete requested onboarding redesign. Configure a panel channel and a separately verified manager-only audit channel, select trigger roles and notebook categories, add role-specific resources and enable the workflow. The existing menu edits welcome, guide, rules, training, responsibilities and support. The existing `status`, `admin`, `resolve`, `resolve-part` and `delivery` commands assist operation and recovery; see the v28.28 setup document for exact options.

Existing installations retain their prior private-thread mode unless shared-panel mode is explicitly configured. In shared mode, each newly received configured trigger role can produce a personal Yes/No panel in a shared channel, with only the named member able to use it. The personal panel is visible to channel viewers but should not reveal the member's private notebook or sensitive audit information. New role triggers are tracked separately and queued; existing holders are silently baselined to avoid a mass wave of prompts. Private notebooks and the audit channel continue to require separate privacy verification.

A resource section can be edited across five ordered modal inputs of up to 4,000 Discord text units each. Long content is delivered as ordered, tracked private notebook parts. The bot avoids blindly repeating uncertain sends or edits. Inspect the destination and use the documented recovery commands only after verifying the relevant messages. The reported live non-delivery problem has not been diagnosed: offline tests do not tell us which server setting or event caused it.

Managers can use `/onboarding task-add` and `task-remove` for role-specific required or optional tasks. Members with an active matching onboarding record and trigger role can view `/onboarding progress` and use `task-check`. Managers can use `task-override` with a reason, recorded in onboarding event history. Retired tasks retain history. When required tasks are configured they gate completion alongside the existing private notebook/resources; configured completion roles are granted through durable, recoverable role intents. `/onboarding preview` privately paginates the selected role's ordered resources and checklist without creating server messages or changing stored state. Setup still spans commands plus the configuration menu; the full guided redesign and live behavior remain unverified.

## 7. Staff applications

`/applications` is a native staff-recruitment workflow and is **closed by default**. Manager+ configures the submission panel, private review destination, accepted/denied archives, reviewer roles, optional accepted roles, cooldown and instructions with `/applications setup`. Add, edit, remove and reorder questions with `/applications questions`; `/applications questions preview` previews the configured form. Questions are delivered in multi-step Discord modals when required.

Post the Apply panel with `/applications panel`. `/applications config` reports current settings and basic readiness; `/applications open` independently checks for reviewer roles, questions, panel/channel permissions, an active bot-owned panel message with controls, and private review/archive destinations before enabling submissions. If blocked, fix each reported item and rerun readiness. `/applications close` stops new submissions without deleting existing records or messages. `/applications setup` also offers an applicant-departure policy: `retain` is the default; `close_open` closes only that member's drafts/pending applications on departure while retaining their answers and audit history. Onboarding's existing `archive_on_remove` setting separately controls notebook access/history.

Applicants create or resume drafts ephemerally. Saved answers are shown only to authorised reviewers in the verified private review channel. Review controls and private slash-command fallbacks request a reason for accept/deny, or request more information. Review decisions are atomic. Accepted roles are assigned only after the decision is recorded; failed or ambiguous role operations require the manager reconciliation commands. Archives and applicant DMs are separate side effects with durable states and explicit recovery. Do not blindly repost a panel, review or archive message or resend an ambiguous DM. See `/applications delivery-status`, `resolve-delivery`, `dm-status`, `resolve-dm`, `role-status` and `resolve-role` for inspection/recovery.

The optional acceptance-to-onboarding integration is recorded as a durable intent and waits for configured accepted roles to apply. `/applications integration-status` shows the outcome; `/applications retry-onboarding` is an explicit manager action for a skipped handoff after correcting readiness. This path rechecks the current member and role configuration. All of this remains offline-tested only; staging privacy and delivery verification is still required.

## 8. Strikes and private appeals

Strikes record the affected staff member, issuer, amount, reason, expiry, active balance and audit events. The configured strike log and its permissions are required by the issuance workflow. DM delivery is optional under strike settings: a failure or uncertain DM must not cause the issuer to create a duplicate strike. Discord may block the DM.

In the in-progress enhancement, a new issuance DM includes an **Appeal this strike** button. The DM interaction is restricted to the affected user, validates membership and the exact strike on submission, and uses the same private-review channel checks as the existing `/private-strikes appeal` command. A pending duplicate for the same strike is rejected. If privacy cannot be verified, no appeal is submitted; the user should contact a manager privately. Older strike DMs do not gain a new button retroactively; the slash-command path remains available.

A new private review message provides Accept and Deny controls. The controls recheck manager authorisation, the message and channel identity, and effective review-channel privacy. `/private-strikes decide` is the command alternative. Both require a decision note. Acceptance atomically updates the appeal and removes the remaining amount of the exact active strike through the canonical strike ledger, recording removal and audit events. Denial keeps the strike unchanged. Concurrent decisions cannot both win. If the strike is no longer active, acceptance fails closed for manager review.

An outcome DM is reserved after the decision commits. It can be pending, sending, sent, failed, or uncertain; an ambiguous send is not automatically retried. A manager receives the immediate state when deciding. Managers can inspect outcome delivery with `/private-strikes outcome-dms` and explicitly reconcile it with `/private-strikes resolve-outcome-dm`; uncertain sends are not blindly retried. The older `/private-strikes review` command still deliberately records `reviewed` without changing the strike; it is not equivalent to accept or deny. `/private-strikes appeal-info`, notes, delivery and resolve commands remain separate. Server administrators can bypass normal review-channel restrictions.

## 9. Announcements and mentions

`/announce config` and the dashboard manage the optional broadcast, allowed roles and users. Announcements default to no mentions; an authorised actor must opt in separately for an individual announcement. Additional Discord permissions are required for broadcasts and some role mentions. Never assume an unconfirmed announcement failed without checking the destination.

## 10. Super-user and operational safety

The project includes audited operator/super-user controls and runtime safeguards. Access is restricted by the bot's operator checks. A previously reported Discord 403 occurred while acknowledging a super-user interaction after a DM had already succeeded; the earlier hotfix prevents cascading acknowledgement attempts but cannot grant Discord permissions. An error from Discord does not prove that the external side effect did not happen.

The general recovery principle is: record intent before external side effects, inspect the actual server when the result is ambiguous, and reconcile only with appropriate permissions and a backup. Do not routinely clear reservations, repost panels, resend notices, create channels or repeat moderation actions merely because a response was lost. Sensitive channel privacy must fail closed. Automatic creation of new resources is not permission to modify or delete old ones.

## 11. Validation and known limits

The latest local suite passed **854 tests, 11 warnings** (`.venv/bin/python -m pytest -p no:cacheprovider -q`). The mocked `Bot.setup_hook` test verifies registration of unique command roots, both onboarding aliases and `/applications` without contacting Discord. Additive migrations, workflow state transitions and recovery paths have offline coverage; that is not live Discord verification or an upgrade of the operator's current runtime database. `.github/workflows/offline-tests.yml` runs the no-secret compile and complete offline suite. `scripts/backup_database.py` creates a consistent private SQLite backup; `scripts/release_preflight.py --rehearse-migrations` exercises upgrades on a temporary copy without modifying its source. These checks do not replace restoring a backup or testing against the operator's current data.

Still needed before a production release: staging-guild privacy/permission/UI/delivery testing; a restore rehearsal on a disposable copy of the current runtime database; the complete unified onboarding configuration experience and cross-feature readiness registry; diagnosis of the reported onboarding delivery issue and review of the unresolved giveaway-winner job against actual server state; then deployment and command-sync verification through the operator's process. Follow [`PRODUCTION-READINESS.md`](PRODUCTION-READINESS.md). This repository has not been deployed.

## 12. Project and handover files

- `README.md` — source status and safety notes.
- `V28.29-SETUP.txt` and `V28.29-RELEASE-NOTES.txt` — latest source-update setup and change notes; staging/deployment gates still apply.
- `V28.28-SETUP.txt` and `V28.28-RELEASE-NOTES.txt` — baseline configuration and release history.
- `docs/handover/REQUIREMENTS.md` and `TEST_PLAN.md` — outstanding requested behaviour and acceptance criteria.
- `docs/handover/ARCHITECTURE_AND_INTEGRATION.md` — intended integration design and safety constraints.
- `cogs/strikes.py`, `cogs/private_strikes.py`, `core/private_review_schema.py` — strike and appeal code in this update.
- `cogs/staff_onboarding*.py`, `cogs/onboarding_*.py`, `core/staff_onboarding*.py` — existing onboarding and delivery.
- `cogs/configuration.py`, `cogs/aio_update.py`, `cogs/setup_check.py` — existing configuration and readiness-related code.

This guide does not describe deployment or live-server status. Keep it private and inspect any staged changes for credentials and personal data before publishing or transferring it.
