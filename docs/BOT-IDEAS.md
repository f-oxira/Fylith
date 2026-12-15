# FyLith — Future Bot Ideas

This is a proposal backlog, not a list of implemented features. The ideas below are intended to build on FyLith's staff-management, ticketing, onboarding, application and moderation workflows without exposing private staff or applicant data.

## Design guardrails

- Keep private applications, appeal details, staff notebooks and manager-only notes private by default.
- Require explicit confirmation for actions that notify many people, change permissions, or affect roles and records.
- Make scheduled or external side effects auditable and recoverable. Never blindly retry an action whose Discord result is uncertain.
- Prefer opt-in, per-server settings and clear manager controls; do not add public rankings by default.

## Prioritized ideas

### 1. Ticket aging and response targets — medium / high value

Help managers spot tickets that have waited too long without closing tickets automatically.

- **First version:** per-category response targets, a private warning at a configurable age, and an escalation action for the claimant or assigned staff member.
- **Useful additions:** pause the clock while waiting on the user, show oldest tickets in `/ticket status`, and send a daily manager digest.
- **Guardrails:** distinguish "waiting on staff" from "waiting on user"; require a staff decision before closure; rate-limit reminders.

### 2. Staff availability and on-call rota — medium / high value

Give staff a simple way to tell the team when they are available and identify who is on call.

- **First version:** opt-in `/availability set` and `/availability clear`, plus a Manager+ configured on-call role and a private current-coverage view.
- **Useful additions:** time-zone-aware schedules, recurring shifts and coverage-gap alerts.
- **Guardrails:** store only the minimum schedule data, make visibility configurable, and avoid treating availability as activity or performance scoring.

### 3. Staff kudos and recognition — small / medium value

Allow staff to thank each other for helpful work, with a manager-controlled place to review or publish recognition.

- **First version:** `/kudos send member reason`, a cooldown and daily limit, plus a private moderation queue.
- **Useful additions:** monthly highlights or opt-in milestone cards.
- **Guardrails:** make public display opt-in, allow managers to remove abuse, and do not use kudos counts as an automatic promotion or disciplinary signal.

### 4. Private configuration-drift alerts — medium / high value

Alert managers when the bot can no longer verify important privacy or permission assumptions.

- **First version:** read-only checks for configured private review, audit and notebook channels; report changed visibility, missing bot access or a missing configured role to the manager-only alert channel.
- **Useful additions:** scheduled summaries and a before/after permission diff.
- **Guardrails:** never silently rewrite channel permissions. Require a manager to inspect and approve any repair; keep the alert channel private.

### 5. Staff knowledge search and FAQ routing — medium / medium value

Reduce repeated questions by making approved internal guides easier to find.

- **First version:** managers maintain short FAQ entries; staff use `/staff faq` to search titles and receive an ephemeral answer with a link to the configured guide channel.
- **Useful additions:** a private queue for unanswered questions, duplicate suggestions, and per-role FAQ visibility.
- **Guardrails:** return only content the requester is allowed to see. Keep the guide-channel link separate from role-specific private notebook resources.

### 6. Daily manager operations digest — small / medium value

Summarize outstanding work in one private message instead of requiring managers to check every status command.

- **First version:** configurable daily or weekly digest of unresolved ticket escalations, onboarding delivery issues, applications awaiting review and uncertain side effects.
- **Useful additions:** per-section opt-out, a jump link to each existing recovery command, and a dry-run preview before enabling.
- **Guardrails:** include counts and links rather than application or appeal contents. Never resolve, resend or change anything from the digest itself.

### 7. Approval-based announcement scheduler — medium / medium value

Prepare routine server announcements ahead of time while keeping a human in control of publication.

- **First version:** draft, preview and schedule a message; require a Manager+ approval before it can post.
- **Useful additions:** recurring event reminders, cancellation controls and a private preview of mentions and embeds.
- **Guardrails:** enforce allowed-mention limits, record approver and delivery status, and put uncertain sends into a review state rather than posting a duplicate.

## Suggested build order

1. **Ticket aging targets** — measure response delays before adding any automatic actions.
2. **Operations digest** — reuse existing status and recovery systems without duplicating their behavior.
3. **Configuration-drift alerts** — valuable once the exact channel and permission contracts are documented.

Before implementation, choose one idea, define its permission matrix and retention period, add a read-only design or preview, and write acceptance tests for authorization, privacy, duplicate delivery and recovery.
