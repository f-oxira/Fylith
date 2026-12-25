# Install v28.29-rc1 (release candidate)

This is an installable source release candidate for testing. It is **not a production-certified deployment**: the full guided setup/readiness registry is still incomplete, no live Discord staging test was performed by this project, and no operator database was rehearsed/restored here. Use a separate staging bot and private test guild first. Keep the current working bot available for rollback.

## Requirements

- Linux/Unix host with Python 3.11 or newer.
- One process per SQLite data directory on local durable storage (not a network/multi-writer filesystem).
- A Discord application/bot and a private staging guild. Enable the Members and Message Content privileged intents in the Developer Portal, and grant the required bot permissions/role hierarchy.
- Secure host-side access to the private GitHub release. Do not put a token, real `.env`, database, transcript, or backup in this archive or in chat.

## Fresh staging install

1. Open the private GitHub prerelease and download its generated **Source code (zip)** archive, then unpack it. This contains the exact tagged source, including this installation guide; no custom binary or asset download is required.
2. From the extracted project directory:

   ```sh
   python3.11 -m venv .venv
   . .venv/bin/activate
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   cp .env.example .env
   chmod 600 .env
   ```

3. Create a dedicated runtime directory outside the source tree, owned only by the bot service account, and restrict it before first start (for example, `mkdir -p /absolute/private/path && chmod 700 /absolute/private/path`). Edit `.env` locally using a protected editor. Set `DISCORD_BOT_TOKEN` and set `DATA_DIR` to that absolute directory. On POSIX, startup fails closed if an existing `DATA_DIR` is accessible to group/other users; fix its permissions with `chmod 700 /absolute/private/path`. Do not paste the token into a shell command or commit `.env`.
4. Set up that new bot in the private staging guild. Keep applications closed until their own readiness command passes. Configure onboarding only after reviewing the privacy notes and `/onboarding readiness` output.
5. Start the bot with `.venv/bin/python bot.py`. Review its logs for startup errors, command registration, persistent view restoration, and API permission failures. Verify commands in Discord; global command updates may take time.

## Upgrade rehearsal for an existing installation

1. Do not run a second bot process against the same data directory. Stop the current process cleanly and preserve its exact runtime configuration.
2. Back up the entire data directory, including transcripts, and verify a restore in isolation. Keep SQLite backups private; they contain sensitive staff/application data.
3. Install this source in a separate directory and use the old runtime `DATA_DIR` only for a rehearsal after taking a verified backup:

   ```sh
   .venv/bin/python scripts/backup_database.py
   .venv/bin/python scripts/release_preflight.py --database "/absolute/path/to/the-verified-backup.sqlite3" --rehearse-migrations --require-token
   ```

   The backup script reads `DATA_DIR` from the process environment or protected project `.env`; it prints the created backup path. Supply that exact path to the rehearsal command. Migrations in the preflight run only on a temporary copy. Then restore the backup into a separate isolated data directory and test startup using [`docs/STAGING-ACCEPTANCE.md`](docs/STAGING-ACCEPTANCE.md) against staging. A passing rehearsal does not establish that the operator's live Discord permissions, external side effects, or restore process are correct.
4. Only after backup/restore and staging sign-off should the operator follow `docs/PRODUCTION-READINESS.md` to plan any production upgrade. Do not upgrade production based solely on this release archive.

## Behavior notes

- `/applications` is closed by default; explicitly configure and verify it before opening.
- `/config aio` is create-only. It does not replace a complete setup wizard or change existing channel permissions.
- Never retry uncertain Discord sends, role changes, or resource creation blindly. Inspect actual Discord state and use the documented manager reconciliation flow.
- Discord administrators/owners can bypass ordinary channel privacy restrictions.
