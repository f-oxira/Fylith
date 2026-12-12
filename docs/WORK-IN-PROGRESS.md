# Work-in-progress status

This status supersedes older implementation-status claims in the handover and guide. This is **not a finished or deployed release**. No live Discord tests have been performed.

- Strike appeal outcome DMs have manager-only listing and explicit resolution commands. Uncertain delivery is not automatically resent. The automated tests cover storage transitions; Discord interaction and live recovery still require verification.
- Applications have expanded storage and an experimental Discord cog at `cogs/applications.py`. **The cog is deliberately not registered in `bot.py`**: it has not received the privacy, side-effect/recovery and Discord UI review needed for production. Its presence does not mean applications are operational. Archive and review-message edits now recheck channel privacy. Experimental panel posting now reserves a durable intent and provides explicit manager recovery; it has only been tested offline and the cog remains disabled. Review and archive delivery, DM reconciliation, role assignment and the other UI paths still need complete recovery and security verification. Do not enable it on a live server without completing that review and the handover test plan.
- Onboarding remains the existing workflow with separate checklist tracking; completion-role assignment and checklist-gated completion are not implemented. The previously reported delivery issue is undiagnosed.
- Guided onboarding, configuration readiness, complete resumable AIO, cross-system integrations, documentation and end-to-end verification remain outstanding. See `docs/handover/REQUIREMENTS.md` and `TEST_PLAN.md`.

The local offline test suite passed 817 tests. This does not verify Discord permissions, UI, delivery, upgrades on the owner's database, or production behaviour. Back up runtime data before any upgrade, test in a private staging server, and inspect uncertain external effects rather than blindly retrying them.
