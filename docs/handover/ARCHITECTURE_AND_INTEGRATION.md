# Architecture and Integration Guide

> Historical handoff note: the first archive only contained `cogs/`, but the complete source is now in this repository. `bot.py`, `core/`, database migrations, dependencies and tests are present; inspect them directly before implementing. The list below records the original integration checklist and remains useful as a review guide, not as a reason to stop for missing files.

## First action: map the current project
The initial source archive only contained `cogs/`. For this checkout, verify the actual runtime modules and migrations directly, including:
- `core/` (especially database, config store, permission checks, interaction helpers, onboarding resource helpers)
- main bot entry point and extension loader
- database schema/migration code and existing database file or schema export
- `requirements.txt`, `pyproject.toml` or equivalent dependency lock/version file
- any shared UI/components/services
- tests and deployment configuration, with secrets removed

Do not guess the missing APIs.

## Integration sequence

### A. Map current runtime
1. Find how extensions are loaded and slash commands are synced.
2. Identify the exact Discord.py version and supported UI APIs.
3. Inspect `bot.db` implementation, transaction semantics and migration mechanism.
4. Inspect `core.config_store` defaults/schema and per-guild save semantics.
5. Inspect `core.management_checks`, `core.checks` and interaction safety wrappers.
6. Trace current strike issue/removal functions end-to-end.
7. Trace onboarding setup, role triggers, member lifecycle, persistent views and resource delivery.
8. Trace `/config aio`, `/config aio-status` and `/config check`.

### B. Implement applications
Prefer a service layer plus cog/UI:
- application service: state transitions, persistence, eligibility and audit
- application config/question editor
- public apply panel
- applicant form workflow
- private review UI
- manager commands/stats

Keep business rules out of Discord callbacks where possible. Make transitions atomic in the database. Use persistent IDs and register persistent views during startup.

### C. Rework onboarding
Do not rewrite the existing delivery engine without reason. First preserve and wrap it with a simpler configuration controller. Migrate the command group and help text. Retain existing data and old resource sections. Add a role-based readiness view and guided setup flow.

### D. Strike appeals
Use existing `private_strike_appeals` and strike records if their schema supports the required states. If not, add a safe migration. An accepted appeal must invoke the canonical strike removal path and must be atomic against duplicate decisions. Consider transaction boundaries and Discord API side effects separately: database decision, role effects (if any), notifications, and retry/reconciliation state must be explicit.

### E. Configuration readiness registry
Avoid another hard-coded, incomplete channel list. Define a feature readiness contract per cog/module:
- required config keys
- optional config keys
- resource resolvers
- required bot permissions
- role hierarchy checks
- privacy checks
- dependencies
- safe auto-create capability
- manual action descriptions

`/config aio` should aggregate these contracts. Each feature owns its readiness logic; the central wizard orchestrates it.

### F. Data migration
- Back up the database first.
- Make migrations idempotent.
- Preserve all old rows.
- Add indexes for guild/status and guild/user lookups.
- Add uniqueness constraints for duplicate pending applications/appeals where supported.
- Record migration version.
- Test upgrade from a copy of the existing database.
- Test rollback/restore procedure.

### G. Operational safety
- Do not automatically retry ambiguous Discord sends/creates without a reconciliation strategy.
- Persist intents before external side effects where the existing project follows that pattern.
- Distinguish failed, uncertain, completed and needs-manager-review states.
- Validate permissions at interaction time, not just when a panel is first created.
- Use allowed_mentions controls to avoid accidental mass mentions.
- Check effective privacy for private channels and review destinations.
