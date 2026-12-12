# Discord staff management bot

This repository starts from the source-only v28.28 release. It contains the bot, core services, tests, release notes and the staff-management handover in `docs/handover/`. The handover's cog-only source matches the corresponding v28.28 working files; the complete core, startup and test sources are already present here.

The handover describes requested future work, **not a statement that it has all been implemented**. Strike DM appeals and atomic accept/deny decisions are implemented, and `/private-strikes review` no longer writes an ambiguous `reviewed` state. The experimental staff-application feature now has a Discord cog, durable panel/review/archive intents, an applicant-DM outbox, and safer role reconciliation. **That cog is not registered in `bot.py` and is not operational.** Onboarding now gates completion on configured required checklist tasks and can assign configured completion roles through a recoverable intent queue. The existing onboarding configuration menu and a focused readiness check remain, but the full guided onboarding redesign, comprehensive readiness dashboard, resumable AIO and remaining integrations are unfinished. No new Discord workflow has been live-tested. See `docs/WORK-IN-PROGRESS.md` for current status and `docs/handover/` for requirements and tests.

**Current status:** This is an unfinished work-in-progress. The experimental applications cog is not registered or operational; onboarding completion integration and other handover requirements remain incomplete. See `docs/WORK-IN-PROGRESS.md` for the latest status, which supersedes older guide and handover status claims.

## Safety

This is source code only. Do not commit tokens, `.env`, live databases, backups, staff records, transcripts or application/appeal content. Review staged files before each commit. Keep the upstream repository private unless the owner explicitly decides otherwise. Preserve existing data and privacy safeguards, and do not automatically retry ambiguous Discord side effects.

See `V28.28-SETUP.txt` and `V28.28-RELEASE-NOTES.txt` for current behaviour and limitations. No live Discord deployment or testing is represented by this repository. The live onboarding delivery problem has not been diagnosed.

## Tests

Install the dependencies in `requirements.txt` and the test runner, then run:

```sh
python -m pytest -p no:cacheprovider -q
```

The unmodified v28.28 release passed 778 tests in an extracted offline test run. This does not establish live Discord permissions or delivery.
