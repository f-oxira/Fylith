# Bot project — handover for the next chat

## Important: this is not finished

The repository is a **work-in-progress source snapshot**, not a complete implementation of `docs/handover/REQUIREMENTS.md`. It has not been deployed or live-Discord tested. Preserve the v28.28 release and back up the actual runtime database before any upgrade. Do not claim the remaining features work merely because a schema or backend function exists.

## Where to start

Open the WIP source ZIP from the project Drive's `01 - Current release` folder, or restore the accompanying Git bundle. This snapshot contains the complete v28.28 bot, current changes, tests, this handover, and `docs/BOT-GUIDE.pdf`. Use `docs/handover/REQUIREMENTS.md`, `ARCHITECTURE_AND_INTEGRATION.md`, and `TEST_PLAN.md` as the acceptance criteria. Keep the repository private and do not push online without the owner's explicit destination.

## Work already in the source

1. v28.28 existing features: per-command moderation roles and proof-thread logging; existing onboarding delivery/recovery, role-specific resources and long multipart content; opt-in announcement mentions; confirmation-first create-only `/config aio`.
2. Staff strike DM appeal button, private accept/deny controls, atomic canonical removal on acceptance, reviewer checks, auditable outcomes and durable outcome-DM states. Older `/private-strikes review` intentionally only records review. Outcome-DM recovery UI remains missing. Changes are offline-tested, not live tested.
3. `/onboarding` now aliases the existing `/staff-onboarding` commands, preserving the old name. Both expose `task-add`, `task-remove`, `progress`, `task-check` and `task-override`. Checklist tasks are role-specific, required/optional, persisted and audited. Self-marking and manager overrides do **not** currently control the legacy notebook/resource completion state or assign completion roles. The redesigned guided flow and full completion semantics are still missing.
4. `core/applications_schema.py` and `core/applications.py` provide a **non-Discord-facing storage foundation only**: question snapshots, draft saves, required validation, cooldown, single open application, request/response preservation, transactional decisions and pending acceptance role intents. Tests exercise these operations. No `/applications` commands, applicant panel, question builder, reviewer permission or privacy enforcement, review messages, delivery/reconciliation, role worker, archives, or onboarding integration are implemented. The core functions deliberately do not authorise Discord users or perform any side effects. Never expose them without server-side access and privacy checks.
5. Last offline full suite: `PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider -q` — **797 passed, 42 warnings** before the final documentation-only changes. On a disposable copy of the original database, initialization preserved row counts for all 39 pre-existing tables and `PRAGMA integrity_check` returned `ok`. This does not replace a current backup or live testing.

## Priority work remaining

- Complete staff applications end-to-end: configurable panel/review/archive channels, reviewer and accepted roles, secure question builder with multistep forms, persistent drafts, eligibility/cooldown, private review, request information, atomic decisions, durable Discord role assignment and notifications, recovery for uncertain side effects, optional onboarding integration, and rejection of invalid or cross-guild resources. The existing data-layer helpers are only a starting point. Snapshot and validate configuration, permissions, roles and effective review-channel privacy at the appropriate times. Avoid exposing answers in public logs or DMs to the wrong user.
- Finish guided onboarding configuration and member journey, including ordered role-specific resources, required and optional task progress, completion requirements, audit and restart recovery. Integrate checklist requirements with completion without corrupting historical members or weakening private notebooks/multipart delivery. Handle removed roles/resources and safe manual overrides. Design safe optional completion-role assignment with reconciliation.
- Build comprehensive `/config` readiness and resumable `/config aio` inventory. Validate resource types, effective permissions, hierarchy, privacy and dependencies; never equate nonempty IDs with readiness. Keep existing settings, channels, messages, permissions and positions; create only missing resources after confirmation, with persisted intents and no blind retry of uncertain outcomes.
- Finish optional cross-system/departure integrations, explicit outcome-DM reconciliation, migrations and the handover acceptance/regression tests. Update the guide honestly as behaviour changes. Test against the full suite and a disposable copy of current runtime data; perform controlled live permission and delivery tests before calling it production ready.

## Non-negotiable safety and open issues

- Never automatically move/delete channels, edit existing channel overwrites, or repost existing panels via AIO. Do not clear or retry an ambiguous external operation without investigation and backup.
- The prior onboarding non-delivery problem remains undiagnosed; no status/logs were provided. A shared personal panel is per member **and per newly received configured trigger role**, never a generic panel. Notebooks/audit must stay private; Discord administrators bypass channel restrictions.
- The previously observed giveaway-winner job remains unresolved; zero exact-marker matches do not prove no ticket exists. Never clear its reservation or force a retry without a backup and review of the real server.
- Discord cannot time out administrators/owner, and channel overwrites do not bypass Administrator. Do not remove roles without explicit permission or promise such a timeout will work.
- The user approved moving superseded bot release ZIPs to Drive Trash while retaining the original archive and latest baseline. Do not touch unrelated projects or Linux builds. A previous live super-user 403 concerned an acknowledgement after a successful DM; the hotfix cannot grant missing permissions.
- Do not commit `.env`, tokens, private configuration, runtime databases, backups, staff records, transcripts or appeal/application content. No GitHub connection/push has been made.
