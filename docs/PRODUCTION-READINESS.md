# Production release readiness and operator runbook

This document is a gated runbook, not a claim that the current source has been deployed or live-verified. Do not promote a release until every required gate below has an owner and recorded result. Keep the repository private; never put secrets, guild data, transcripts or database copies in GitHub Actions artifacts.

## 1. Host and secrets

- Use a supported Python 3.11+ host and one bot process per SQLite data directory. Python 3.13+ needs the conditional `audioop-lts` compatibility dependency declared in `requirements.txt`; the offline workflow tests Python 3.11 and 3.13. Do not put this SQLite database on a multi-writer/network filesystem.
- Set `DATA_DIR` to an absolute path on a durable volume outside the checkout. Keep `DISCORD_BOT_TOKEN` in the host's secret/environment manager or a protected `.env`, never in command history, a ticket, or this repository.
- Restrict the data directory and secret file to the service account (`umask 077`, directory mode `0700`, database and secret file mode `0600`). Startup now refuses a POSIX `DATA_DIR` accessible to group/other users. Transcript storage enforces mode `0700` on its directory and writes transcript files privately; an intentional symlink to an external transcript volume is accepted only if the target directory is already private. `release_preflight.py` blocks on broad database or directory permissions and does not reveal the token.
- Create a separate Discord application and private staging guild for acceptance testing. Enable the bot's configured Members and Message Content privileged intents in the Developer Portal; grant only the required permissions and test role hierarchy.
- Run the bot under a supervisor that restarts on process failure, but alert on repeated restart loops. Keep stdout/stderr and disk usage monitored; avoid logging application answers or appeal content.

## 2. Before every schema/source upgrade

1. Announce a maintenance window and stop the bot cleanly so no other process writes the SQLite file.
2. Back up the whole runtime data set, not just the database. The database contains application and staff data; `data/transcripts/` and runtime configuration must be handled separately and protected equally.
3. Create a consistent, integrity-checked SQLite backup:

   ```sh
   umask 077
   python scripts/backup_database.py
   ```

   By default the tool reads `DATA_DIR` from the process environment or the protected project `.env`. For service-manager-only configuration, pass explicit absolute paths with `--database` and `--output-dir`.

   The script refuses a backup directory readable by group/other users, creates a private online SQLite copy, checks integrity and never deletes prior backups. Store another encrypted copy on a separate durable system according to the operator's retention policy.
4. Rehearse the current migrations against the actual backup (the source is opened read-only; migrations run only against a temporary copy):

   ```sh
   python scripts/release_preflight.py --database "/absolute/path/to/verified-backup.sqlite3" --rehearse-migrations --require-token
   ```

   Run this on the deployment host or a secure equivalent with the release dependencies and environment configured. The temporary copy is removed after checks. This is not a substitute for a restore rehearsal: restore the backup into an isolated data directory, start a staging bot against it, verify expected guild data and health, then discard that isolated instance securely.
5. Run the full offline suite and registration smoke tests on the exact candidate commit. The GitHub Actions `Offline tests` workflow performs the no-secret compile and test job; verify its result before deployment.
6. Apply the release to staging, not production. Complete [`STAGING-ACCEPTANCE.md`](STAGING-ACCEPTANCE.md), including privacy, permissions, applicant/reviewer journeys, appeal accept/deny, role changes, restart recovery, onboarding delivery and manual reconciliation of uncertain effects. Record screenshots/IDs only in the operator's private incident records; do not commit them.
7. Review every unresolved delivery/reconciliation job against actual Discord state. Never use a retry/resolve action based solely on a missing database marker.

## 3. Controlled deployment and rollback

- Confirm the staging backup restore and live checks pass; capture the exact release commit, migration/preflight results, backup identifier and operator approval.
- Stop the production process; confirm no second process is running; take and verify a fresh backup immediately before upgrade.
- Deploy only the reviewed source/dependency set. Start once and inspect logs for startup, migrations, extension/command registration, persistent view restoration and API failures. Verify the expected global and per-guild commands in Discord and inspect `/config check`, `/applications config`, and `/onboarding readiness` as an authorized manager.
- Applications start closed; Manager+ can explicitly open or close submissions at any time. Confirm questions, review privacy and channel permissions operationally before inviting applicants. Onboarding requires configured channels plus trigger roles and notebook categories; role-specific resource text is optional.
- For rollback, stop the process first. Restore the complete matching pre-upgrade database, transcripts and runtime configuration from a verified backup; do not point old code at a partially upgraded production database. Start the previous release in isolation first if possible, then verify Discord state and command registration. Preserve newer unresolved external side effects for manual reconciliation; a database restore does not undo messages, role changes, threads, or channels created in Discord.
- Monitor interaction failures, database/disk health, backup freshness, logs, and the operator's previously reported onboarding/giveaway jobs after release. Have a named operator available to pause public workflows and reconcile uncertain effects.

## 4. Current status / gates that cannot be certified offline

This checkout has an offline test and disposable-database rehearsal capability, but no operator's live database, staging guild, production token, host/service configuration or server-side incident evidence is available in this workspace. Therefore no one can honestly certify the production data migration, effective channel privacy, command visibility, Discord delivery, restore or post-deploy health from these source-only checks.

The requested comprehensive feature-owned readiness registry and resumable cross-feature setup wizard also remain incomplete. The implemented `/config check` and `/config aio` workflow summaries are explicitly partial. The reported onboarding non-delivery and previously noted giveaway-winner job still require reconciliation against actual Discord state. Treat these as release blockers, not as fixed by this code change.
