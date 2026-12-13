# Bot project — handover

## Current status

This repository contains the full v28.28-based bot plus the offline implementation described below. It remains **unverified for production**: no live Discord staging tests, no upgrade against the operator's current database, and no deployment have been performed. See `docs/WORK-IN-PROGRESS.md` for current test totals and open release gates.

The authoritative feature requirements are in `docs/handover/REQUIREMENTS.md`; acceptance and regression cases are in `docs/handover/TEST_PLAN.md`. The uploaded cog-only handoff has since been reconciled with the full repository, so use the actual `bot.py`, `core/`, cogs and tests rather than guessing APIs.

## Implemented source behavior

1. **Baseline bot:** v28.28 features remain present. Preserve tickets, giveaways, staff records, private delivery and existing runtime data.
2. **Strikes and appeals:** new issuance DMs can expose an appeal button; reviewer actions are permission/privacy checked and atomic. Acceptance uses canonical strike removal; denial leaves the strike unchanged. Outcome DMs have manager status and explicit reconciliation; uncertain sends are never blindly retried.
3. **Applications:** `/applications` is registered and **closed by default**. The cog includes setup, question editing/preview, sequential one-question-at-a-time DM embed forms with persisted drafts/resume, private review controls, information requests/responses through DMs, atomic decisions, archives, DM outbox, accepted roles, optional onboarding, statistics and manager recovery/status actions. Manager+ can open/close submissions at any time and repost panels; the configured panel channel may contain multiple active panels. Persistent review controls restore for pending and information-requested cases. Acceptance creates a durable optional onboarding intent atomically; dispatch waits until accepted roles are applied and uses the existing idempotent onboarding observer. Manager commands show/requeue skipped handoffs.
4. **Onboarding:** `/onboarding` and `/staff-onboarding` remain aliases. Required per-role setup is a trigger role and notebook category; welcome/guide/rules/training text is optional. Configured required checklist tasks still gate completion, and completion roles are durable/recoverable. New qualifying staff receive a personal consent panel; the target member or authorized Manager+ can use its buttons, with the actor recorded. `/onboarding readiness` checks operational channels, privacy, bot delivery permissions, Manager+ panel access, roles/categories and unresolved work; `/onboarding preview` is a paginated read-only view of the selected role's member journey. Configuration remains split across commands and a menu.
5. **Configuration:** `/config check` is read-only and `/config aio` is confirmation-first/create-only; it does not modify or delete existing resources. The comprehensive, feature-owned readiness registry and resumable setup wizard remain incomplete.

## Immediate remaining work

- Complete the unified guided onboarding/setup experience and comprehensive readiness inventory if full scope is still required.
- Run the entire test plan in a private staging guild. Verify effective privacy and permissions, application form/review/archive/DM/role flows, persistent views after restart, onboarding multipart delivery and completion recovery.
- Upgrade a disposable copy of the operator's current database and rehearse restore. Do not upgrade production without a verified backup.
- Verify the previously reported onboarding non-delivery against live server configuration/logs. The source panel-delivery and Manager+ button paths are covered offline, but no live Discord fix is claimed. A shared panel is personal per member and newly received trigger role; the private notebook and audit channel must remain private.
- Review the previously observed giveaway-winner job against actual Discord state. No marker absence alone proves a side effect did not happen. Never clear its reservation or force a retry without a backup and investigation.
- Deploy only through the operator's release process; verify Discord command sync and health after deployment. No deploy has been run from this workspace.

## Non-negotiable safety

- Preserve existing guild data, IDs, messages, permissions and positions unless an administrator explicitly authorizes a change.
- Persist intent before non-idempotent Discord effects. Never blindly retry uncertain message sends, DMs, role changes or resource creation; inspect and reconcile explicitly.
- Keep application/appeal content in verified private destinations, restrict every privileged interaction server-side, and use `AllowedMentions.none()` where appropriate.
- Discord administrators bypass ordinary channel restrictions. Do not promise privacy from server administrators or claim channel overwrites can constrain them.
- Do not commit `.env`, tokens, live databases, backups, staff records, transcripts or application/appeal content.

## Git destination

The private repository is `https://github.com/f-oxira/Core-Bot.git`; work only on the active branch `arena/c5cafdd6-core-bot`. Check `git status`, run the full offline suite, and push only that branch. Do not change branch names.
