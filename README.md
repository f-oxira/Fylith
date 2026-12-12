# Discord staff management bot

This is the Core Discord Bot for staff management features including onboarding, strikes, tickets, LOA, giveaways, and more.

## Commands

- `/onboarding` - Staff onboarding configuration and management (duplicate `/staff-onboarding` removed)
- `/pstrike` - Private strike appeals and manager follow-up (renamed from `/private-strikes`)
- `/strike` - Regular strikes
- `/config aio` - Now sets up **everything**: ticket channels, onboarding channels, applications channels, health alerts, private/regular strike channels, LOA review, and writes the IDs into each feature's settings.
- And many others for tickets, events, moderation, etc.

## Setup

See `.env.example` for required environment variables. Install dependencies with:

```sh
pip install -r requirements.txt
```

Then run the bot (typically `python bot.py`).

Use `/config aio` (or the dashboard button) for full initial channel and feature setup after setting Manager roles.

## Notes

- Old version-specific setup and release notes have been removed as they are no longer needed.
- AIO now covers applications, onboarding, health, strikes, and LOA channels + settings (previously only tickets/logs).
- Applications remains a storage foundation; channels are now auto-configured.
- The bot uses Discord.py app commands (slash commands).
- Keep tokens and databases private.

## Tests

```sh
python -m pytest -p no:cacheprovider -q
```

Deep-improved version available in Google Drive under Discord folder as core-bot-deep-improved.zip.