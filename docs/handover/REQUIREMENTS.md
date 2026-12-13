# Functional Requirements

## 1. Staff applications — Appy-inspired workflow
Build a complete native Discord application system.

### Configuration
Per guild, configure:
- Submission/panel channel
- Pending review channel
- Accepted archive channel
- Denied archive channel
- Reviewer roles/permissions
- Role(s) assigned on acceptance
- Optional onboarding trigger
- Open/closed status
- Cooldown and resubmission policy
- Question set and application instructions

### Form builder
Administrators can add, edit, remove, reorder and preview questions. Support required/optional questions, character limits and Discord-supported input types. Validate Discord modal limits and avoid promising unlimited form length. If an application needs more questions than one modal can support, use a clear multi-step interaction flow.

### Applicant workflow
- Apply button on a configurable panel.
- Eligibility and cooldown validation.
- Persist draft/submission and answers.
- Unique application ID.
- Confirmation to applicant.
- Pending review message with controls.
- Request-more-information flow.
- Accept and deny with required decision reason where appropriate.
- DM applicant, while handling closed DMs gracefully.
- Archive/update review message and status.

### Review integrity
- Only configured reviewers may review.
- Server-side permission check on every interaction.
- Prevent simultaneous/double decisions with an atomic database state transition.
- Record reviewer, decision, timestamps and reason.
- Do not grant staff roles until acceptance is committed and validated.
- If Discord role assignment fails after decision commit, record a retryable/attention-needed state and surface it to managers.
- Keep application content private to authorised reviewers.
- Do not leak application answers into public channels or logs.

### Suggested command group
`/applications`
- `setup`
- `panel`
- `questions`
- `open`
- `close`
- `view`
- `stats`
- `config`

Use the project's established app command registration patterns.

## 2. Onboarding redesign
Rename the primary command group to `/onboarding`, preserving the old command during a transition if feasible.

Create one guided configuration panel:
- Overview/readiness
- General settings
- Trigger roles and their notebook categories
- Optional welcome messages and resources
- Optional checklist/tasks
- Completion requirements
- Active onboarding sessions
- Preview/test flow

Keep role-specific resources optional and ordered when configured:
1. Show welcome and instructions when configured.
2. Show any configured resources in a clear order.
3. Show a checklist and progress when tasks are configured.
4. Explain outstanding requirements.
5. Confirm completion once the private notebook and any configured required tasks are ready.

Enabling onboarding must not require welcome/guide/rules/training text; a valid trigger role and its notebook category are the required per-role settings.

Preserve existing features and tables, including role-specific resource content, multipart delivery, private notebooks/audit and recovery states. Do not replace robust existing delivery safeguards with a simpler but less safe implementation.

Support role-specific onboarding, optional/required tasks, restart recovery, duplicate-session prevention, permission validation, deleted-resource handling and auditable manual overrides.

## 3. Strike DM and appeal flow
Extend the existing strike system:
- On strike issuance, DM the affected staff member with strike ID, reason, current active total and expiry (if any).
- Include an Appeal button or secure interaction entry point.
- If DMs are closed, strike issuance and logging must still succeed; report DM delivery failure to the issuer/manager.
- Appeal form captures a reason and references the exact strike.
- Prevent multiple pending appeals for the same strike unless explicitly configured.
- Send appeal to the existing verified private review channel.
- Review controls: Accept appeal / Deny appeal.
- Require reviewer authorisation and decision note.
- Accept: remove the exact associated strike through the existing strike removal service, record appeal decision and audit event.
- Deny: preserve the strike unchanged and record decision.
- Prevent double review and concurrent decisions.
- Notify applicant of outcome, handling DMs safely.
- Keep appeal history searchable and private.

The current `/private-strikes review` behaviour only marks the appeal reviewed and does not alter the strike. Replace/extend this deliberately; do not accidentally keep the old ambiguous “reviewed” status as the only outcome.

## 4. Configuration and `/config aio`
One central dashboard with categories:
- General
- Staff management
- Applications
- Onboarding
- Strikes
- Tickets
- Giveaways
- Events
- Suggestions
- Moderation
- Logging
- Roles and permissions

Each feature should show:
- Ready
- Needs attention
- Not configured

Readiness must be based on required settings **and** operational checks: valid resources, correct types, effective permissions, role hierarchy, and required dependencies.

`/config aio` should:
- Inventory all supported cogs/features.
- Identify missing/invalid settings and permission issues.
- Guide administrators through setup.
- Create only safe, explicitly approved resources.
- Reuse valid resources.
- Avoid duplicates.
- Preserve existing channel IDs, permissions, messages and positions unless an administrator explicitly requests a change.
- Persist progress and recover after restart.
- Re-run safely and idempotently.
- Report created/reused resources, ready systems, warnings, blockers and manual steps.
- Never mark a feature ready just because a config value is non-empty.

## 5. Cross-system integrations
- Accepted application can trigger onboarding.
- Onboarding completion can assign configured completion role(s).
- Strike issue/appeal decisions update staff records and audit trail.
- Staff departure policy can close or retain active applications/onboarding data as configured.
- Integrations must be optional and configurable.

## 6. General standards
- Reuse existing database and permission helpers.
- Use safe migrations and preserve existing data.
- Keep guild data isolated.
- Use persistent views/components where appropriate.
- Handle restarts and Discord API failures.
- Avoid duplicate side effects.
- Log sensitive actions without exposing private application/appeal content.
- Use clear, consistent embeds and ephemeral admin controls.
- Do not make code changes outside the requested scope without documenting them.
