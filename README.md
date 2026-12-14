# Discord staff management bot

This private repository contains the v28.28 baseline plus the v28.29-rc1 staff-applications/onboarding source update, bot core, tests, release notes, current operator runbooks and a proposed feature backlog.

The latest installable source candidate is **v28.29-rc1**; see [`INSTALL-V28.29-RC1.md`](INSTALL-V28.29-RC1.md) for setup. It implements and registers `/applications` (closed by default), hardens onboarding completion and accepted-application handoffs, adds a read-only onboarding journey preview, and extends strike appeal delivery recovery. See [`docs/WORK-IN-PROGRESS.md`](docs/WORK-IN-PROGRESS.md) for the authoritative feature status, [`docs/BOT-IDEAS.md`](docs/BOT-IDEAS.md) for proposed future features, and [`docs/PRODUCTION-READINESS.md`](docs/PRODUCTION-READINESS.md) for the gated backup, migration-rehearsal, staging and deployment runbook. `scripts/backup_database.py` creates an integrity-checked private SQLite backup; `scripts/release_preflight.py` checks host/database basics and can rehearse migrations on a temporary copy. The implementation is offline-tested; **no live Discord staging test, migration against the operator's current database, or deployment has been performed**. The full cross-feature configuration wizard/readiness registry and diagnosis of the previously reported live delivery issue remain outstanding.

## Safety

This repository contains source code only. Do not commit tokens, `.env` values, live databases, backups, staff records, transcripts, or application/appeal content. Keep the upstream repository private. Back up runtime data before upgrades. Preserve existing data and privacy safeguards, and do not automatically retry ambiguous Discord side effects.

See `V28.29-SETUP.txt` and `V28.29-RELEASE-NOTES.txt` for the current source update and safety gates; the v28.28 files describe the baseline behavior. The reported onboarding delivery issue has not been diagnosed; no deployment or live-server behavior is represented here.

## Offline tests

Install dependencies from `requirements.txt`, then run:

```sh
python -m pytest -p no:cacheprovider -q
```

Latest local result: **878 passed, 11 warnings**. Tests and mocked command registration do not establish live Discord permissions, delivery, production data-upgrade safety, or deployment readiness.
