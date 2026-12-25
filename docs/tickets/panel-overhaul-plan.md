# Ticket panel overhaul plan

**Status:** planning only — no implementation has been made from this plan.

**Scope:** replace the existing ticket-panel posting command with `/sendpanel` and `/multipanel`, and introduce independently configurable ticket panels.

## Goal

Let a server define multiple ticket panels, each with its own destination category, access policy, panel presentation, and ticket-opening experience. Staff should be able to publish one panel with `/sendpanel`, or assemble a multi-panel message with `/multipanel`, choose which configured panels it contains, and arrange their order before publishing.

This should borrow the *general product idea* of panel-specific configuration and clear ticket routing—not Tickety's source code, wording, or branding. The current Tickety documentation describes per-panel support roles/categories and a ticket-management dashboard; its current bot source was not found publicly. A separate public repository named Tickety is an archived, older Discord.js project and should not be treated as the source for the current tickety.top product.

## Requested behaviour

- Remove the existing panel-posting command and add top-level `/sendpanel` and `/multipanel` commands.
- `/sendpanel` publishes one configured panel.
- `/multipanel` opens an ephemeral setup flow that lets staff choose from the server's configured panels and order the chosen panels before publishing them together.
- A panel can be configured independently: at minimum its category, access/permission policy, panel embed/message, button/selector presentation, and ticket form.
- A selected panel must create a ticket using that panel's own configuration—not the configuration of another panel in the same multi-panel message.

## Existing FyLith behaviour and constraints

The current implementation is in `cogs/tickets.py`:

- The actual command is currently **`/ticket panel`**, a subcommand of the `/ticket` group—not a top-level `/panel` command. It posts either the fixed General Support panel or Staff Report panel.
- The two built-in types use fixed button custom IDs (`panel:general` and `panel:staff_report`) and fixed embed content. Their panel channel and message IDs live in the per-guild config (`channels.general_panel_channel_id`, `channels.staff_panel_channel_id`, `tickets.panel_message_general`, and `tickets.panel_message_staff`).
- The button callback selects a ticket type from its custom ID and checks the configured panel channel. It loads questions by the clicked message ID.
- `ticket_panel_questions` is currently keyed by guild and panel **message ID**, not by a durable panel definition. The question commands accept only the two currently configured message IDs.
- Ticket creation, ticket-type privacy, ticket ownership, transcripts, claims, category moves, and ticket records are handled across `cogs/tickets.py`, `core/ticket_permissions.py`, `core/database.py`, `cogs/ticket_categories.py`, `cogs/test_tickets.py`, and the ticket assistance/category-refresh modules.
- `core/ticket_permissions.py` rejects public parent categories and provides helpers to copy category overwrites and restore individual ticket-owner access. The new panel system must preserve those privacy safeguards and the stricter rules for staff reports, winner tickets, test tickets, and Manager-only reopened tickets.

### Confirmed command-name interpretation

The user confirmed that “remove `/panel`” means removing the current **`/ticket panel`** subcommand, then replacing it with **top-level `/sendpanel`** plus **top-level `/multipanel`**. Do not remove unrelated panel commands.

## Proposed user experience

### Panel definition and administration

Publishing commands need existing panel definitions to choose from. Add a Manager+-only panel-management flow, tentatively a `/ticket-panel` command group, with:

- `create`: create a named panel and set its essential properties.
- `edit`: change a selected panel's settings.
- `list`: show configured panels, enabled state, and publication locations.
- `disable` / `enable`: stop or resume new ticket creation without deleting history.
- `delete`: remove a panel only after confirming it has no unresolved interactions or active-ticket dependency; otherwise disable it and keep its historical definition.
- Question-management commands should select a **panel ID/name**, not require a Discord message ID.

The exact command names and whether this is a slash-command wizard or dashboard are a product decision. No panel editor UI currently exists, so this is a required part of “fully customisable,” not just an implementation detail.

### `/sendpanel`

1. Manager+ selects an enabled panel and destination text channel.
2. FyLith renders the panel using that panel's saved presentation and publishes a standalone entry point.
3. The publication is recorded against the durable panel ID and message ID.
4. Confirmation is ephemeral and identifies the panel and published message.

Repeated use should have an explicit choice: publish another copy, or update/replace a previously recorded copy. Never silently post duplicates or overwrite a message without confirmation.

### `/multipanel`

1. Manager+ chooses a destination channel.
2. An ephemeral multi-select lists enabled panels in this server. It should support selecting all panels, a subset, and deselecting choices.
3. After selection, a separate reorder step lets staff move entries up/down or choose their slot. Do not assume Discord preserves the order in which items were selected in a multi-select.
4. Show a preview of the final order and require confirmation before publishing.
5. Publish one combined panel message with a server-configured outer title/description and a selector listing the chosen panels in the confirmed order. Selecting an option routes to that panel's own form and ticket configuration.
6. Record the multi-panel publication and its ordered panel membership.

Discord select menus support at most 25 options. If a server has more configured panels, paginate the configuration selector or apply an explicit limit with a clear error; do not silently omit panels. Also keep the ticket-creation selector within Discord's component limits.

### Per-panel customization

Recommended first version settings:

| Setting | Behaviour |
| --- | --- |
| Name and description | Used in admin lists, selection labels, and accessible user-facing text. |
| Ticket category | Category used for tickets from this panel. Validate category belongs to the guild and is not public to `@everyone`. |
| Security/access class | General support or confidential staff report. A panel setting must not weaken report privacy or bypass special winner/test/reopen rules. |
| Staff/access roles | Per-panel roles allowed to view/manage/claim tickets, validated against the panel's security class. |
| Panel presentation | Embed title, description, color, optional image/thumbnail, button or selector label, style, and emoji. Validate Discord length and component limits. |
| Ticket welcome message | Separate per-panel content/embed posted inside the created ticket. This is distinct from the public panel embed. |
| Intake form | Per-panel questions, labels, required flags, text style, and length limits. Validate the Discord modal's component limits and the combined answer size. |
| Open-ticket limit and pings | Optional per-panel overrides, with a documented fallback to server defaults. Mentions must use explicit allowlists. |
| Transcript/close policy | Prefer server defaults initially; only add per-panel overrides with explicit privacy and retention checks. |

Keep the public panel embed, multi-panel outer embed, and in-ticket welcome embed as separate concepts. A shared multi-panel message cannot simultaneously display a different full embed for every dropdown choice; the selected panel's own welcome embed can be shown after its ticket is created.

## Data and architecture plan

### Durable panel identity

Create a per-guild panel registry with a stable panel ID. Do not use message IDs, names, or category IDs as the panel's identity. Names can change, messages can be reposted, and multiple panels may use the same category.

Suggested logical records (final schema to be designed during implementation):

- **Panel definition:** guild ID, stable panel ID, unique display name/key, enabled state, sort order, security class, category ID, staff-role policy, presentation settings, form settings, and timestamps/actor IDs for audit.
- **Publication:** guild ID, message ID, channel ID, publication kind (`single` or `multi`), outer presentation settings, state, and timestamps.
- **Publication items:** publication ID, panel ID, and explicit position/order. This supports a panel appearing in more than one publication without duplicating its definition.
- **Panel questions:** panel ID and question position, rather than message ID.

Use a versioned/additive SQLite migration. Preserve the existing two panel configurations and question sets when upgrading; do not require operators to recreate their panels or invalidate existing tickets.

### Interaction routing

- Use stable, versioned component IDs that refer to a panel/publication identity, not just `general` or `staff_report`.
- On every interaction, re-fetch the authoritative publication and panel records by guild, verify the message is a recorded active publication, verify the panel is enabled and part of that publication, then apply blacklist, ticket-limit, permission, and privacy checks.
- Treat old panel messages as legacy. Keep their existing fixed custom IDs working during a migration/deprecation period, or provide a deliberate republish path. Do not let a stale message silently create a ticket under an unrelated new panel configuration.
- Continue writing the canonical ticket record and existing ticket type/security metadata so existing close, claim, transcript, reopen, reporting, and statistics flows remain compatible.

### Permission and privacy rules

- Start with the selected panel's category overwrites using `category_ticket_overwrites`; refuse public categories and unresolved role overwrites.
- Restore explicit access for the ticket opener and bot after applying the category permissions.
- Apply panel staff-role grants only after validating the configured roles and the panel's security class. Staff-report access remains Manager+-restricted regardless of an accidentally broad role configuration.
- Keep special categories reserved for reports, winner tickets, tests, and manager-only recreated tickets where applicable.
- Enforce Discord's overwrite-count limit and the bot's actual channel/category permissions before publishing or creating tickets.
- Escape user-controlled Markdown where appropriate and use `AllowedMentions` allowlists/none rather than allowing arbitrary panel text or form answers to ping roles.

## Migration and rollout sequence

1. **Inventory contracts:** map every consumer of the current two panel IDs and message-keyed questions, including config/setup dashboards, health checks, test tickets, persistent view registration, ticket creation, and tests.
2. **Define schema and migration:** add durable panel/publication records and migrate the existing General Support and Staff Report definitions and questions. Add migration tests for both fresh databases and databases with existing panel settings.
3. **Build shared rendering/routing:** render standalone and multi-panel publications from the same panel definition; validate component IDs and config on every interaction.
4. **Build panel management:** create/list/edit/disable/delete and panel-keyed question management; audit security-sensitive settings.
5. **Build `/sendpanel`:** publish one saved panel with duplicate/update confirmation and durable publication tracking.
6. **Build `/multipanel`:** selection, explicit reordering, preview, confirmation, publication persistence, and paging for more than 25 panels.
7. **Migrate legacy command:** remove `/ticket panel` only after `/sendpanel` works and migration preserves the two existing built-in panels. Provide a clear replacement notice for any old workflow, and retain old message callbacks through the agreed compatibility window.
8. **Update integrations and docs:** config dashboard/setup checks, ticket tests, README/guide command map, and operator setup instructions.
9. **Release safely:** run the full suite, test with a staging guild and at least three distinct panels, verify permissions as a regular member/staff/Manager+/administrator, restart the bot to test persistent controls, and verify old panel messages and existing open tickets.

## Acceptance criteria

- `/ticket panel` (or the currently named legacy panel command) is no longer exposed after the agreed migration; `/sendpanel` and `/multipanel` are registered as top-level commands.
- A Manager+ can create several panels with different names, categories, staff roles, questions, and presentation; settings remain isolated between panels.
- `/sendpanel` publishes exactly the selected panel and records the channel/message association.
- `/multipanel` can choose all or a subset of configured panels, lets staff explicitly order them, previews the order, then publishes that exact order.
- Selecting a multi-panel option uses the correct panel's form, category, staff permissions, welcome message, ticket limits, and audit context.
- Unauthorized staff/users cannot edit panels; ordinary users cannot create a ticket through a disabled, deleted, stale, or foreign-guild panel.
- Public categories, unresolved role IDs, excessive overwrite counts, invalid text lengths, missing bot permissions, and privacy-policy conflicts fail safely before ticket creation.
- Existing two-panel configs, panel questions, published messages, and open tickets survive migration without data loss.
- Persistent controls still work after bot restart, or old controls fail with a clear, safe explanation during deprecation.
- Tests cover database migration, panel separation, ordering, pagination, permissions/privacy, stale messages, duplicate publication handling, and modal/component validation.

## Decisions needed before implementation

1. Should the final multi-panel message use a **dropdown** for members to choose a ticket type, or buttons? (This plan recommends a dropdown for a large configurable list.)
2. Should panel management be slash-command forms/wizards, a Discord dashboard, or both? No web dashboard currently exists in this repository.
3. Which settings must be customizable in the first release: panel category/roles/embed/questions only, or also pings, ticket limits, transcripts, closing, and logs?
4. Can staff publish the same panel in multiple channels, and should `/sendpanel` update an existing publication or always make a new one?
5. Is a single shared outer embed for `/multipanel` acceptable, with each panel's distinct welcome embed appearing inside its created ticket?
6. What compatibility period should old General Support and Staff Report panel messages receive after the new command ships?

## Reference notes

- Current local implementation: `cogs/tickets.py`, `cogs/ticket_categories.py`, `core/ticket_permissions.py`, `core/config_store.py`, `core/database.py`, `cogs/test_tickets.py`, and ticket assistance/category-refresh modules.
- Public Tickety material consulted: [Ticket panel documentation](https://tickety.top/docs/tickets/ticket-panel) and [Ticket Management documentation](https://tickety.top/docs/tickets/logs). These document features and workflows, not current backend source.
- A separately named, archived project exists at [Aayush-683/Tickety](https://github.com/Aayush-683/Tickety). It is an older Discord.js v13 implementation and has not been established as the source of the current tickety.top service.
