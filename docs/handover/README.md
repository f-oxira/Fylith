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

## Important status
This is a source-context and implementation handoff package, **not a claim that the bot has already been rebuilt**. The supplied ZIP contains only `cogs/` Python files. It does not contain `core/`, the database implementation/schema migrations, bot startup/extension loader, or dependency/version files. Those are required to safely wire in new cogs, migrations, command registration and runtime behaviour.

The implementation AI should request the complete project before changing production code. It should not invent missing APIs or claim tests passed without running them.
