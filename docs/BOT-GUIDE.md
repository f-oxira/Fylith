# Discord staff management bot — project guide

> Status note: See `docs/WORK-IN-PROGRESS.md` for the latest status; it supersedes older implementation claims below.

**Repository status:** local source based on v28.28, with an in-progress strike-appeal enhancement. The larger handover is not fully implemented. This guide describes the checked source and known project history, not a live server audit. No deployment, live Discord test, or diagnosis of the previously reported onboarding delivery failure is claimed.

**Privacy:** this guide intentionally contains no tokens, private configuration, database contents, staff records, appeal text, or transcripts. Server owners should keep those out of source control. Discord server administrators can bypass ordinary channel permission restrictions.

## 1. What this project is

A Python/discord.py bot combining ticket handling, giveaways, staff administration, moderation, staff onboarding, strikes, and operational tools. `bot.py` is the entry point; `cogs/` contains Discord feature modules; `core/` contains storage, schema, security checks, and recovery services; `tests/` holds the automated tests. `docs/handover/` records the requested future work and design constraints. The original handover described a cog-only archive; its 41 non-initializer cog files were compared with the full v28.28 source and matched. The complete local repository also has startup and core files.

The bot requests member, message-content and reaction intents. Its runtime data lives under `DATA_DIR`, defaulting to `data/` relative to the bot source. SQLite stores guild configuration and operational records; local storage also holds runtime files. Keep that directory durable and private. Before changing versions, take a consistent backup of the whole runtime data and configuration; keep a separate copy and the previous working version. A source archive is not a database backup.

## 2. Status at a glance

- **Existing v28.28 functionality:** available in source, with offline tests. See `V28.28-SETUP.txt` and `V28.28-RELEASE-NOTES.txt` for version-specific details.
- **Strike appeal enhancement:** implemented in this working update and tested offline. Issuance DMs contain an appeal button; private authorised accept/deny decisions, atomic strike removal on acceptance, audit records and durable outcome-DM state have been added. These changes have not been deployed or live tested. A recovery interface for uncertain outcome DMs is not yet implemented.
- **Staff applications:** an offline-tested database/state-machine foundation has been added, but the requested Appy-inspired system is not usable yet: it has no Discord commands, forms, review UI, permission/privacy enforcement, notification delivery or role-assignment worker. Existing ticket questions and leave-of-absence applications are different systems, not a substitute.
- **Onboarding redesign:** `/onboarding` is now an alias of the existing `/staff-onboarding` commands. Role-specific required/optional checklist tasks, private progress and audited manager overrides have been added. Checklist progress is independent of the existing notebook/resource completion state; the guided redesign and completion integration remain incomplete.
- **Configuration readiness:** the existing dashboard, checks and confirmation-first create-only `/config aio` exist. The requested comprehensive, resumable, cross-feature operational-readiness wizard is not complete.
- **Cross-system integrations:** application-to-role and optional application-to-onboarding integration have not been implemented.

Do not treat handover requirements as a list of already delivered functionality. Review `docs/handover/REQUIREMENTS.md` and `TEST_PLAN.md` for the full remaining scope.

## 3. Configuration and safe setup

`/config dashboard` links configuration areas, including moderation, onboarding, announcements and the update workflow. Related standalone configuration commands remain available. `/config aio` previews missing resources and requires confirmation before creating them. The v28.28 update path is create-missing-only: it does not automatically move, delete, edit or re-permission existing channels, and does not automatically replace existing panel messages. Stale IDs, ambiguous names and uncertain creates require review rather than guessing. Check `/config aio-status` and use the documented `/config aio-resolve` process only after inspecting Discord state. Discord does not support nested categories.

Configured IDs alone do not demonstrate operational readiness. Check resource existence and channel type, effective permissions, role hierarchy, bot access and privacy yourself. Administrators can see otherwise restricted channels. Review server permissions and the bot console in a controlled test server before a production rollout.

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

Managers can use `/onboarding task-add` and `task-remove` for role-specific required or optional tasks. Members with an active matching onboarding record and trigger role can view `/onboarding progress` and use `task-check`. Managers can use `task-override` with a reason, recorded in the onboarding event history. Retired tasks retain history. Progress persists in SQLite and is separate from the legacy notebook/resource completion state: it does not yet block completion or grant roles.

## 7. Strikes and private appeals

Strikes record the affected staff member, issuer, amount, reason, expiry, active balance and audit events. The configured strike log and its permissions are required by the issuance workflow. DM delivery is optional under strike settings: a failure or uncertain DM must not cause the issuer to create a duplicate strike. Discord may block the DM.

In the in-progress enhancement, a new issuance DM includes an **Appeal this strike** button. The DM interaction is restricted to the affected user, validates membership and the exact strike on submission, and uses the same private-review channel checks as the existing `/private-strikes appeal` command. A pending duplicate for the same strike is rejected. If privacy cannot be verified, no appeal is submitted; the user should contact a manager privately. Older strike DMs do not gain a new button retroactively; the slash-command path remains available.

A new private review message provides Accept and Deny controls. The controls recheck manager authorisation, the message and channel identity, and effective review-channel privacy. `/private-strikes decide` is the command alternative. Both require a decision note. Acceptance atomically updates the appeal and removes the remaining amount of the exact active strike through the canonical strike ledger, recording removal and audit events. Denial keeps the strike unchanged. Concurrent decisions cannot both win. If the strike is no longer active, acceptance fails closed for manager review.

An outcome DM is reserved after the decision commits. It can be pending, sending, sent, failed, or uncertain; an ambiguous send is not automatically retried. A manager receives the immediate state when deciding. Managers can inspect outcome delivery with `/private-strikes outcome-dms` and explicitly reconcile it with `/private-strikes resolve-outcome-dm`; uncertain sends are not blindly retried. The older `/private-strikes review` command still deliberately records `reviewed` without changing the strike; it is not equivalent to accept or deny. `/private-strikes appeal-info`, notes, delivery and resolve commands remain separate. Server administrators can bypass normal review-channel restrictions.

## 8. Announcements and mentions

`/announce config` and the dashboard manage the optional broadcast, allowed roles and users. Announcements default to no mentions; an authorised actor must opt in separately for an individual announcement. Additional Discord permissions are required for broadcasts and some role mentions. Never assume an unconfirmed announcement failed without checking the destination.

## 9. Super-user and operational safety

The project includes audited operator/super-user controls and runtime safeguards. Access is restricted by the bot's operator checks. A previously reported Discord 403 occurred while acknowledging a super-user interaction after a DM had already succeeded; the earlier hotfix prevents cascading acknowledgement attempts but cannot grant Discord permissions. An error from Discord does not prove that the external side effect did not happen.

The general recovery principle is: record intent before external side effects, inspect the actual server when the result is ambiguous, and reconcile only with appropriate permissions and a backup. Do not routinely clear reservations, repost panels, resend notices, create channels or repeat moderation actions merely because a response was lost. Sensitive channel privacy must fail closed. Automatic creation of new resources is not permission to modify or delete old ones.

## 10. Validation and known limits

The original v28.28 extracted source passed 778 offline tests. This working update passed 797 offline tests, including strike-appeal, checklist and applications-foundation tests, with 42 warnings; this is not live Discord verification. On a disposable copy of the original database backup, initialization preserved row counts in 39 pre-existing tables and passed SQLite integrity checking with the additive application and checklist schema. That test is not a substitute for the operator's own current backup and staging upgrade.

Still needed: wire the application storage foundation into a complete Discord UI with reviewer authorisation, private delivery, multistep forms, role-assignment recovery and optional onboarding; finish the guided onboarding redesign and connect checklist requirements to completion; comprehensive readiness and resumable configuration; cross-system integration; recovery tools and acceptance/regression tests for the complete handover; live Discord testing and diagnosis of the earlier onboarding problem. The current source is an intermediate update, not a finished handover release.

## 11. Project and handover files

- `README.md` — source status and safety notes.
- `V28.28-SETUP.txt` — detailed configuration and operational recovery guidance for the baseline.
- `V28.28-RELEASE-NOTES.txt` — what changed in the baseline.
- `docs/handover/REQUIREMENTS.md` and `TEST_PLAN.md` — outstanding requested behaviour and acceptance criteria.
- `docs/handover/ARCHITECTURE_AND_INTEGRATION.md` — intended integration design and safety constraints.
- `cogs/strikes.py`, `cogs/private_strikes.py`, `core/private_review_schema.py` — strike and appeal code in this update.
- `cogs/staff_onboarding*.py`, `cogs/onboarding_*.py`, `core/staff_onboarding*.py` — existing onboarding and delivery.
- `cogs/configuration.py`, `cogs/aio_update.py`, `cogs/setup_check.py` — existing configuration and readiness-related code.

This guide does not describe deployment or live-server status. Keep it private and inspect any staged changes for credentials and personal data before publishing or transferring it.
