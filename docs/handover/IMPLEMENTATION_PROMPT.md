# Coding AI Implementation Prompt

You are implementing a staff management rework in an existing Discord bot. Read the current status and requirements in `docs/` before changing code, especially `WORK-IN-PROGRESS.md`, `handover/REQUIREMENTS.md`, and `handover/TEST_PLAN.md`. The old initial archive was cog-only, but this checkout includes the complete project; treat `MISSING_PROJECT_FILES.md` and the source-inspection notes as historical context, and inspect actual current code rather than requesting files already present.

## Source integrity
The original handoff archive did not contain the complete project, but the current repository does. Inspect the real database, configuration, permission, startup and Discord.py APIs. Do not invent APIs or claim a feature is integrated or tested until it is.

## Deliverable
Once the complete project is available:
1. Inspect the complete application and trace existing onboarding, strikes, private appeals, config and setup code.
2. Implement the Appy-inspired staff applications system.
3. Rework onboarding into a simple `/onboarding` guided panel while preserving current resources, member history, delivery safety and existing data.
4. Extend the existing strike appeal workflow so strike DMs offer an appeal and reviewers can accept (remove the exact strike) or deny (leave it unchanged).
5. Rebuild `/config` and `/config aio` as a central, resumable, idempotent configuration and readiness experience.
6. Integrate applications, onboarding and staff records where configured.
7. Add safe migrations, tests and documentation.
8. Return the modified project plus a concise change report and test results.

## Non-negotiable requirements
- Preserve existing functionality and guild data.
- Do not create duplicate parallel strike/onboarding/config systems.
- Reuse existing permission, database, config and interaction helpers.
- Protect private applications and appeals.
- Enforce server-side permissions for every privileged component interaction.
- Prevent concurrent/double application and appeal decisions.
- Accepted appeals must invoke the canonical strike removal logic, not merely alter a count or status.
- `/config aio` must validate operational readiness, not merely create a fixed list of channels.
- Do not overwrite existing channels, permissions, IDs or settings without explicit confirmation.
- Persist state before external Discord side effects and reconcile ambiguous outcomes safely.
- Keep the old onboarding command compatible during a transition if possible.
- Report anything that still needs manual setup.

## Acceptance criteria
Use `docs/TEST_PLAN.md`. Include actual test commands and outcomes. Clearly separate completed work, partially completed work and blocked work. If a required integration is impossible because project files or credentials are unavailable, explain exactly what is missing rather than fabricating success.
