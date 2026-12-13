# Acceptance and Regression Test Plan

The automated tests under `tests/` cover offline state transitions, concurrency, recovery and mocked command registration. They do not replace the staging/live and current-database-copy checks in the final sections. Current test totals are recorded in `docs/WORK-IN-PROGRESS.md`.

## Applications
- Admin configures all four channels and reviewer/accepted roles.
- Invalid channel type and cross-guild resource are rejected.
- Admin creates, edits, reorders and previews questions.
- Applicant submits a valid application.
- Required answer validation works.
- Closed applications reject new submissions.
- Applicant departure policy defaults to retain; configured close-open policy closes only drafts/pending applications and preserves answers/audit history.
- Cooldown and resubmission rules work.
- Application is persisted and receives a stable ID.
- Pending and information-requested review controls survive restart.
- Unauthorised user cannot review.
- Two reviewers act simultaneously; exactly one decision wins.
- Accept assigns the configured role once and optionally starts onboarding.
- Optional onboarding intent is created in the same decision transaction; dispatch waits for accepted-role intents and uses the existing idempotent onboarding observer.
- Optional onboarding integration fetches current membership, requires onboarding enabled/baselined and a matching configured trigger role, then dispatches through the existing onboarding service; unavailable/not-ready cases are audited without exposing application content. Explicit manager status/retry is available for skipped handoffs.
- Deny records reason and notifies applicant.
- Request-more-information preserves the original application.
- DM-closed and deleted-channel scenarios do not corrupt status.
- Private answers are not visible to unauthorised roles.

## Onboarding
- Existing guild settings and resource text survive migration.
- Old trigger roles still work.
- `/onboarding` configuration menu and read-only paginated `/onboarding preview` preserve role resources and checklist content without mutating data.
- Existing old command alias/transition behaves as documented.
- Role-specific resources remain distinct.
- Multipart resource delivery does not duplicate posts after restart.
- Uncertain delivery remains blocked for reconciliation.
- Progress and completion state persist across restart.
- Active required checklist tasks block completion until checked; optional tasks do not block.
- With no required tasks configured, existing notebook/resource completion remains compatible.
- Completion-role intents are created only after the private notebook and any configured required checklist tasks are complete; resource text is optional.
- Completion-role assignment is idempotent; a known failure requires explicit retry and an ambiguous result requires inspection before resolution.
- Completion roles are not granted if the member no longer holds the triggering role; invalid roles and hierarchy/Manage Roles blockers are surfaced.
- Existing onboarding role rows migrate additively with no completion roles by default.
- Missing channel/role permissions are clearly reported.
- Deleted resource/channel is handled without losing member history.
- Manual completion/restart/cancel is audited.

## Strikes and appeals
- Strike issue persists even if DM fails.
- DM includes correct strike ID, reason, total and expiry.
- Appeal references only a strike owned by the applicant in that guild.
- Appeal goes only to verified private review channel.
- Duplicate pending appeal is rejected or handled per config.
- Unauthorised reviewer is rejected.
- Accept removes the exact strike once and updates totals.
- Deny leaves the strike active and unchanged.
- Two reviewers cannot resolve the same appeal twice.
- Restart during review does not leave an ambiguous partial state.
- Appeal history and audit records are accurate.
- DM failure does not reverse the decision.

## Configuration
- Fresh guild setup.
- Partially configured guild setup.
- Already configured guild setup.
- Re-running setup creates no duplicates.
- Existing settings and channel permissions are not silently overwritten.
- Invalid channel IDs and deleted roles are detected.
- Bot permission and role hierarchy blockers are detected.
- Private-channel effective visibility is validated.
- Feature readiness reflects operational checks, not merely non-empty IDs.
- Setup can resume after restart.
- Final report distinguishes ready, warning, blocked and optional items.

## Regression
- Existing tickets, giveaways, events, suggestions, moderation and staff directory continue to load.
- Slash command registration succeeds.
- Persistent views register without duplicate custom IDs.
- Database migration works on a copy of existing data.
- No secrets or private staff content appear in logs.
- Run syntax checks, unit tests and integration tests; report exact commands/results.
