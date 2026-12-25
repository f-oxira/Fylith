# Staging Acceptance Checklist

Use this checklist in a private Discord staging guild before any production release. It is an operator-run live test plan, not a substitute for the automated suite or a claim that a test has passed. Never put screenshots, message IDs, applicant answers, appeal text or other guild data in this repository.

## Prepare the staging environment

- [ ] Use a separate bot application and private staging guild; enable the required Discord intents.
- [ ] Restore a verified copy of the current runtime database into an isolated data directory, or use a clean test database if no copy is available.
- [ ] Confirm the bot's role hierarchy and effective permissions for each destination. Test manager-only channels with an ordinary member account.
- [ ] Record the exact source commit and database backup/rehearsal used in private operator notes.
- [ ] Run the full offline test suite and confirm the GitHub Actions check for the candidate commit passes.

## Applications

- [ ] Configure the panel, private review and archive destinations, reviewer/accepted roles and at least one question.
- [ ] Post multiple application panels and confirm each remains usable while applications are open.
- [ ] Open submissions; verify closed submissions reject new applications.
- [ ] Apply as a test user. Confirm the DM contains **Continue to questions** and question one is not sent until the button is pressed.
- [ ] Answer a required question using an ordinary DM message, without replying to an embed; verify the next question arrives only after the answer saves.
- [ ] Test optional skip, required-answer validation, answer-length limits, restart/resume and final submission.
- [ ] Confirm applicant answers are visible only to authorized reviewers in the verified private channel.
- [ ] Test unauthorized review, simultaneous review decisions, requested information, accept/deny reasons, role assignment and archive delivery.
- [ ] Close applications and confirm existing records and messages remain intact.
- [ ] Verify uncertain sends/DMs/role effects require inspection and explicit reconciliation rather than blind retry.

## Onboarding and notebooks

- [ ] Configure the onboarding panel and private audit channels, a trigger role and its notebook category. Configure optional role resources only if needed.
- [ ] Grant the trigger role to a test member. Confirm the personal consent panel appears in the configured onboarding channel by default and only the member or Manager+ can use it.
- [ ] Accept onboarding. Confirm the notebook name follows `【📗】username-notebook` and the new welcome embed uses the server name, help copy, guide link and hidden member mention.
- [ ] Run `/notebook guidechannel channel:` as Manager+; verify the configured guide link appears in the welcome embed and existing welcomes are refreshed through privacy checks. Confirm a non-manager is denied.
- [ ] Remove and re-grant a configured staff role. Confirm the supported re-grant flow creates a fresh panel without duplicating or deleting prior records.
- [ ] Verify notebook visibility for the member and authorized manager roles; verify an unrelated staff member cannot view it. Remember Discord administrators and the guild owner can bypass channel overwrites.
- [ ] With a disposable copy of legacy data, run the migration. Confirm the default notebook template and existing tracked welcome messages are queued for refresh, while custom name templates and historical records remain intact.
- [ ] If required checklist tasks or completion roles are configured, verify that tasks gate completion and role assignment waits for successful onboarding.
- [ ] Check restart recovery and ensure uncertain channel/message operations remain paused for manager review.

## Strikes, appeals and permissions

- [ ] Issue a test strike and verify its log, totals, expiry and applicant-owned appeal path.
- [ ] Submit an appeal as the affected user; confirm it goes only to the verified private review channel.
- [ ] Accept one appeal and deny another. Confirm accept removes only the exact matching strike, deny leaves the strike unchanged, and concurrent decisions cannot both win.
- [ ] Simulate DM failure or an interrupted operation where possible. Verify decisions are not reversed and ambiguous sends are not automatically repeated.
- [ ] Confirm manager-only review/audit access is enforced server-side, including against direct command/component invocation.

## Configuration and regression

- [ ] Review `/config check`, `/config aio` preview and feature-specific readiness output. Confirm create-only setup does not move or re-permission existing channels.
- [ ] Verify invalid/deleted channels, missing permissions, role hierarchy blockers and unsafe privacy are reported before external effects.
- [ ] Smoke-test existing tickets, giveaways, moderation, staff records, suggestions and persistent views after restart.
- [ ] Verify slash command registration and command visibility in Discord; a mocked registration test alone does not prove live sync.
- [ ] Inspect logs for secrets or private application/appeal content; verify backups and runtime directories remain private.

## Sign-off record

Record results outside GitHub, without personal or guild-sensitive data:

- Candidate commit:
- Staging guild / test window:
- Database backup and restore rehearsal:
- Offline test and CI results:
- Blockers or unresolved uncertain effects:
- Operator approval / deployment decision:
