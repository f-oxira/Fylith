# Original Handoff: Missing Files (Historical)

This checklist described the initial cog-only archive. The complete repository is now present in this checkout: `bot.py`, `core/`, database/schema code, configuration/permission helpers, dependencies and tests are available. Treat the checklist below as historical context, not as a request to stop implementation or assume those files are still missing. Reinspect the actual current checkout before making changes.

The uploaded archive contained only the `cogs/` folder. At that time, the following were not present and were required for a reliable implementation:

| Missing item | Why it matters |
|---|---|
| `core/database.py` and schema/migrations | Needed to add tables safely, understand transactions, locking and DB wrapper behaviour. |
| `core/config_store.py` | Needed to add settings/defaults and preserve guild configuration semantics. |
| `core/checks.py`, `core/management_checks.py` | Needed to use the bot's real permission model. |
| `core/interaction_errors.py` | Needed to preserve safe view/modal behaviour. |
| `core/onboarding_resources.py` | Needed to preserve multipart resource validation/delivery. |
| Main bot entry point / extension loader | Needed to register new cogs, persistent views and slash command groups. |
| Dependency/version file | Needed to know supported discord.py/UI APIs. |
| Tests | Needed to run and extend existing test suite. |

## What can be confirmed from the supplied archive
- Existing onboarding cog and command/UI modules.
- Existing strike and private appeal cogs.
- Existing configuration dashboard and two setup/update modules.
- Their visible SQL table names, command naming and some database wrapper calls.

## What cannot be confirmed
- Actual database table definitions and migration strategy.
- Whether direct SQLite connection access is supported outside the shown cog patterns.
- How extension loading and slash command syncing work.
- Exact Discord.py version.
- Whether any non-cog services or scheduled jobs participate in these workflows.
- Whether production configuration is stored in SQLite, a remote database, or synchronized storage beyond the comments visible in the cogs.

Upload the complete project with secrets, tokens, `.env` values and private credentials removed. Do not include live credentials in the handoff.
