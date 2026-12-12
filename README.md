# Discord staff management bot

This is the Core Discord Bot for staff management features including onboarding, strikes, tickets, LOA, giveaways, and more.

## Commands

- `/onboarding` - Staff onboarding configuration and management (duplicate `/staff-onboarding` removed)
- `/pstrike` - Private strike appeals and manager follow-up (renamed from `/private-strikes`)
- `/strike` - Regular strikes
- And many others for tickets, events, moderation, etc.

## Setup

See `.env.example` for required environment variables. Install dependencies with:

```sh
pip install -r requirements.txt
```

Then run the bot (typically `python bot.py`).

## Notes

- Old version-specific setup and release notes have been removed as they are no longer needed.
- The bot uses Discord.py app commands (slash commands).
- Keep tokens and databases private.

## Tests

```sh
python -m pytest -p no:cacheprovider -q
```

Improved version available in Google Drive under Discord folder as core-bot-improved.zip.