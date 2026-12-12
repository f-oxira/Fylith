# Existing Systems — Original Source Inspection Notes

These notes were written from the initial uploaded `cogs.zip` only and are historical. The complete project, including `core/`, `bot.py`, migrations and tests, is now present in this repository. Use the current source as the authority and treat these notes as a record of the original observed design and requirements—not as evidence that integrations are missing or APIs are unavailable.

## Project inventory
The archive contains 42 Python cog files. The largest relevant files are:
- `cogs/tickets.py` — 1,984 lines
- `cogs/giveaways.py` — 1,324 lines
- `cogs/staff_onboarding.py` — 921 lines
- `cogs/loa.py` — 879 lines
- `cogs/configuration.py` — 847 lines
- `cogs/strikes.py` — 409 lines
- `cogs/private_strikes.py` — 312 lines
- `cogs/staff_onboarding_commands.py` — 340 lines
- `cogs/setup_aio.py` — 134 lines
- `cogs/aio_update.py` — 267 lines

## Onboarding
Relevant files:
- `cogs/staff_onboarding.py`
- `cogs/staff_onboarding_commands.py`
- `cogs/onboarding_config_ui.py`
- `cogs/onboarding_resource_delivery.py`

Observed implementation:
- The command group is named `staff-onboarding`.
- The config UI is a separate module and imports `ResourceEditModal` and `PanelStyleModal` from `staff_onboarding_commands.py`.
- Existing configuration includes trigger roles, panel mode/title/channel, enabled state, panel and audit channels, and role-specific resource content.
- The onboarding UI has role selection and resource-section selection.
- Resource sections include welcome, guide, rules, training, responsibilities and support.
- The resource delivery module supports multipart content and persists delivery states such as `sending`, `sent`, `editing` and `uncertain`.
- The delivery code deliberately avoids blind retries after ambiguous Discord API outcomes.
- Existing onboarding tables referenced in cogs:
  - `staff_onboarding_settings`
  - `staff_onboarding_roles`
  - `staff_onboarding_role_triggers`
  - `staff_onboarding_members`
  - `staff_onboarding_events`
  - `staff_onboarding_resource_parts`

Observed UX issue:
- `setup_guide()` describes a multi-step configuration process using `/staff-onboarding configure`, `/staff-onboarding role`, `/staff-onboarding menu`, and `/staff-onboarding enable`.
- This confirms the existing setup is distributed across multiple commands and a separate menu. The requested rework should consolidate this experience, not discard its existing capabilities.

Migration caution:
- Renaming the command group to `/onboarding` requires checking startup registration, persistent component custom IDs, help text, docs and any integrations calling the old group. Preserve compatibility or provide a transition notice where practical.
- Preserve all existing onboarding tables and member/resource delivery history.

## Strikes and private appeals
Relevant files:
- `cogs/strikes.py`
- `cogs/private_strikes.py`

Observed implementation:
- `strikes.py` manages persistent staff strike records, expiry, logging and manager permissions.
- Tables referenced include:
  - `staff_strikes`
  - `staff_strike_events`
  - `staff_strike_removals`
  - `strike_settings`
  - `strike_alert_role_audit`
- `private_strikes.py` already implements a private strike appeal workflow and review channel privacy checks.
- Additional tables referenced:
  - `private_strike_appeals`
  - `private_strike_delivery`
  - `private_strike_notes`
  - `private_strike_settings`
- Existing appeal submission is a slash command `/private-strikes appeal` with a strike ID and reason.
- Existing manager review is `/private-strikes review`; the current review operation sets status to `reviewed`, stores reviewer/note/time, and explicitly does **not** change the strike.
- The user wants an interactive DM appeal entry point, accept/deny decisions, and acceptance to remove the associated strike.
- The existing `safe_review_channel()` performs privacy validation. Preserve and reuse this protection for appeal review delivery.
- `PrivateStrikeService.cog_load()` marks in-flight delivery rows as uncertain; do not replace this with unsafe blind retries.
- Review and strike removal must be one logically atomic operation, guarded against double decisions and concurrent reviews.

Important integration point:
- Reuse the existing `staff_strikes` record and the existing strike removal service/logic from `strikes.py`. Do not create a parallel strike ledger or merely adjust a displayed total.
- Before implementing, inspect the complete strike-removal method and database schema in the full project.

## Configuration
Relevant files:
- `cogs/configuration.py`
- `cogs/setup_aio.py`
- `cogs/aio_update.py`
- `cogs/setup_check.py`

Observed implementation:
- `configuration.py` defines an interactive configuration dashboard and category pages.
- Configuration is stored through `core.config_store` and `bot.db`.
- The dashboard has dedicated pages for tickets, giveaways, roles, channels, logs and permissions, with additional configuration views.
- The config command group includes `/config`, `/config aio`, `/config aio-status`, `/config check` and other page commands (inspect the complete file in the full project for exact registration).
- `setup_aio.py` is explicitly described as non-destructive, administrator-only ticket and logging setup. It checks for configured manager roles, creates/reuses selected resources, and saves channel IDs.
- `aio_update.py` is a separate confirmed, create-only setup/update workflow using durable create intents. It documents that existing IDs, messages, overwrites and positions are not modified, and uncertain creates are blocked pending investigation.
- `aio_update.py` defines a finite `SPECS` list of channel/category resources. This is not, by itself, proof that every bot feature is configured.
- `setup_check.py` should be inspected in the full project and incorporated into the final configuration readiness scan.

Required design:
- Do not bypass the existing non-destructive safeguards.
- `/config aio` should become a guided, resumable, idempotent setup workflow that inventories every supported feature, validates resources and permissions, and reports what remains.
- Distinguish “configuration value exists” from “feature is operational”.
- Do not create duplicate channels/categories or overwrite user choices.
- Do not silently alter existing channel permissions.
- Verify bot permissions, channel type, guild ownership, role hierarchy and effective privacy where relevant.

## Existing coding conventions visible in cogs
- Cogs commonly receive `bot` and use `bot.db`.
- Database wrapper usage includes `fetchone`, `fetchall`, `execute`, `execute_changed`, and in some files direct SQLite access through `db._lock` and `db._conn`.
- Many cogs define `async def setup(bot)` to register extensions; confirm exact conventions from all files and the main loader.
- Permission checks commonly use helpers from `core.checks`, `core.management_checks`, `core.config_store` and `cogs.private_strikes`.
- Persistent Discord interactions and delivery state are used in onboarding and strike systems.
- Use the existing helper APIs rather than creating alternative permission or database layers.
