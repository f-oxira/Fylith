# Staff Management Rework — Handoff Package

## Purpose
This package gives the implementation AI source-grounded context for upgrading the Discord bot's staff management, applications, onboarding, strikes/appeals, and configuration systems.

## Contents
- `source/cogs.zip` — untouched original upload, retained as the baseline.
- `docs/EXISTING_SYSTEMS.md` — findings from the supplied cog source.
- `docs/REQUIREMENTS.md` — functional requirements for the requested rework.
- `docs/ARCHITECTURE_AND_INTEGRATION.md` — integration boundaries and implementation guidance.
- `docs/TEST_PLAN.md` — acceptance and regression test plan.
- `docs/MISSING_PROJECT_FILES.md` — files required before safe end-to-end implementation.
- `implementation/IMPLEMENTATION_PROMPT.md` — ready-to-use instructions for the coding AI.

## Handoff history and current checkout
This package was created from an initial source-context archive containing only `cogs/`; at that time it did not prove integration with `core/`, migrations, bot startup or tests. The complete project is now in this repository. The current checkout—not the old archive—is the source of truth for APIs, registration and behavior. Read `docs/WORK-IN-PROGRESS.md` for actual status and current release gates.

Do not request already-present files or invent unseen APIs. Inspect current source and run the tests before claiming integration. This handover remains an acceptance/design package, not proof of live Discord behavior or deployment.
