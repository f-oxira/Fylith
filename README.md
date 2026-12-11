# Discord staff management bot

This repository starts from the source-only v28.28 release. It contains the bot, core services, tests, release notes and the staff-management handover in `docs/handover/`. The handover's cog-only source matches the corresponding v28.28 working files; the complete core, startup and test sources are already present here.

The handover describes requested future work, **not a statement that it has all been implemented**. This is an intermediate update: strike DM appeals and atomic accept/deny decisions are implemented, `/onboarding` aliases the existing commands, and an additive role-specific checklist has been added. Checklist progress is not yet tied to the existing onboarding completion state. A transactional staff-application storage foundation exists, but it is not connected to any Discord commands, review interface, delivery or role-assignment worker. The complete application system, guided onboarding redesign, comprehensive readiness and integrations remain unfinished. No new functionality has been live-tested. See `docs/BOT-GUIDE.pdf` and `docs/NEXT-CHAT-HANDOVER.md` for status and next steps.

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
