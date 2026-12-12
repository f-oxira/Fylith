# Work-in-progress status

This file is the current source-status record and supersedes older claims in the guide and handover. The branch contains the v28.29-rc1 release candidate, but it is **not a verified deployment**: no live Discord staging tests or migration against the operator's current database have been performed, and the previously reported onboarding delivery issue cannot be diagnosed without server-side evidence.

## Implemented in source (offline tested)

- **Private strike appeals:** DM appeal entry, private reviewer controls and commands, atomic accept/deny handling, canonical strike removal on acceptance, audit history, and manager inspection/reconciliation for outcome DMs. Uncertain DMs are not blindly resent.
- **Staff applications:** `/applications` is registered and its workflow is closed by default. It includes configuration (including retain-by-default or close-open-on-departure policy), question CRUD/preview, multi-step applicant forms and persistent drafts, private review, request-information/responses, atomic decisions, private archives, role assignment, optional onboarding handoff, statistics and manager recovery/status commands. `/applications open` fails closed unless it verifies valid reviewer roles, an assignable accepted staff role and bot Manage Roles permission, active questions, panel permissions and live panel controls, plus private review and accepted/denied archive channels. Message sends use durable intents; notification DMs use an outbox; role assignments and onboarding handoffs are recoverable. Persistent review controls are restored for both pending and information-requested applications. Onboarding handoffs are recorded atomically with acceptance and wait for configured accepted-role intents to be applied before dispatch.
- **Onboarding:** both `/onboarding` and `/staff-onboarding` aliases remain. Required checklist tasks gate completion along with the existing private notebook/resources; configured completion roles use durable intents and explicit manager recovery. `/onboarding readiness` checks core operational configuration. `/onboarding menu` shows persisted guided setup progress and links the next steps; `/onboarding preview` provides a paginated, read-only member-journey preview without creating Discord messages or changing stored data. The setup remains command-led rather than a complete unified guided wizard.
- **Configuration:** the existing confirmation-first `/config aio` remains create-only and protects existing resources. `/config check` is read-only and now includes status summaries for roles, tickets, giveaways, suggestions, moderation, strikes, LOA, per-event setup, Applications open-state checks, onboarding, and private-strike review-channel verification alongside existing channel checks. Onboarding's aggregate and dedicated readiness commands now use the same operational checks for channels, privacy, permissions, role hierarchy, resources and unresolved effects. `/config aio` also shows this partial inventory beside its unchanged create-only channel plan. This is not a complete feature-contract registry/readiness inventory or resumable cross-feature setup wizard.
- **Data safety:** schema additions are additive/idempotent and preserve existing rows in offline migration tests. Ambiguous message, DM and role effects remain blocked for inspection or explicit manager resolution; onboarding handoff recovery is automatic only for its idempotent database-only dispatch transition.

## Verified locally

- `.venv/bin/python -m pytest -p no:cacheprovider -q` — **854 passed, 11 warnings** (existing deprecation/collection warnings).
- `scripts/backup_database.py` creates a mode-0600, online SQLite backup and verifies integrity; `scripts/release_preflight.py --rehearse-migrations` upgrades only a temporary copy. Both have offline regression coverage; neither proves restore or production-data safety.
- `python -m compileall -q bot.py cogs core scripts tests/test_release_preflight.py` — passed.
- The offline `Bot.setup_hook` registration smoke test passes with Discord command sync mocked. It verifies unique slash roots, both onboarding aliases, Applications registration, and the 25-subcommand limit without contacting Discord.
- These checks do not verify actual Discord API permissions, component behavior, delivery, production migrations, or deployment.

## Remaining release gates

1. Run the documented acceptance plan in a private staging guild: privacy/permission changes, forms, controls, archive/DM/role behavior, restart recovery, and onboarding delivery.
2. Upgrade a current disposable copy of the operator's runtime database; verify row preservation and integrity, and rehearse backup/restore. Do not run an unreviewed migration on production.
3. Finish the unified guided onboarding/configuration experience and comprehensive feature readiness inventory if those full requirements remain in release scope.
4. Diagnose the reported onboarding non-delivery and the previously reported giveaway-winner job only against actual server state; neither is claimed fixed.
5. After staging and migration sign-off, deploy through the operator's normal release process and verify command sync and health. No deployment has been performed from this workspace.

Back up runtime data before any upgrade. Keep the repository private; never commit tokens, live databases, backups, staff records, transcripts, or application/appeal content. Never blindly retry an uncertain Discord side effect.
