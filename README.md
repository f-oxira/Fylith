# Discord staff management bot

## Quick start

1. Set Manager roles in `/config`.
2. `/config aio` — creates channels and configures everything:
   - Tickets, logs, suggestions
   - Onboarding (channels + welcome panel)
   - Applications (channels + 12 default questions)
   - Health, strikes, LOA (review + panel + decision)
3. Then use main commands:
   - `/applications panel` or `/applications open` — post the application button
   - `/onboarding role` — add staff trigger roles
   - `/loa panel` — post the LOA panel

## Main commands

- `/applications` — panel, open, answer, submit, status (new real commands)
- `/onboarding` — role, menu, progress, etc. (channels pre-set by AIO)
- `/loa` — panel, role, etc.
- `/pstrike`, `/strikes`, `/ticket`, `/config`, etc.

Config is simpler because AIO handles the channel and default setup for all features.

## Notes

- Applications previously had no Discord commands; now it does.
- Default 12 application questions are seeded by AIO.
- Onboarding gets channels and a basic welcome panel.
- LOA gets review, apply panel, and decision channels.
- Keep tokens and databases private.

Full source: Google Drive `Discord` folder, `core-bot-full-aio.zip`.