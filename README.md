# Core-Bot

**A privacy-conscious Discord bot for staff operations and community management.** Core-Bot brings applications, onboarding, moderation, tickets, and server administration into one self-hosted bot, with a focus on controlled access, traceable actions, and recoverable workflows.

> [!WARNING]
> **Release candidate — staging required.** The current source is `v28.29-rc1`. Automated tests pass, but this repository has not been live-tested in a staging guild, upgraded against the operator's current database, or deployed. Do not treat a passing test suite as production approval.

## Contents

- [What Core-Bot does](#what-core-bot-does)
- [How its workflows are designed](#how-its-workflows-are-designed)
- [Getting started](#getting-started)
- [Documentation](#documentation)
- [Development and tests](#development-and-tests)
- [Security and operational limits](#security-and-operational-limits)

## What Core-Bot does

Core-Bot is built for servers that need staff workflows alongside everyday community tools. Features are organized around the work moderators and managers do:

| Area | Capabilities |
| --- | --- |
| **Staff applications** | Configurable application questions, saved DM drafts, private review, information requests, decisions, archives, role assignment, and optional onboarding handoff. Submissions start **closed** and must be explicitly configured and opened. |
| **Onboarding and notebooks** | Consent-based staff onboarding, role-specific private notebooks, guide links, checklists, progress tracking, and manager recovery tools. Notebook channels use the `【📗】username-notebook` naming convention. |
| **Strikes and appeals** | Staff strike records, private appeal intake and review, audit history, and explicit recovery for uncertain message delivery. |
| **Community operations** | Ticket handling, giveaways, events, suggestions, moderation, staff records, and leave-of-absence workflows. |
| **Server configuration** | Read-only `/config check` and confirmation-first `/config aio` setup assistance. AIO is create-only: it does not silently move or re-permission existing channels. |

See the [project guide](docs/BOT-GUIDE.md) and [current source status](docs/WORK-IN-PROGRESS.md) for implementation details and known gaps.

## How its workflows are designed

The bot treats privacy and external Discord actions as first-class concerns:

- Sensitive application, appeal, and staff information belongs only in verified private destinations.
- Privileged commands and buttons check authorization server-side.
- Risky operations should be auditable, and an uncertain send or role change should be inspected before anyone retries it.
- Configuration helpers prefer previews and confirmation; existing resources and server data should not be changed implicitly.

These safeguards reduce risk, but they do not make a Discord server private from its owner or administrators. See [Security and operational limits](#security-and-operational-limits) before deployment.

## Getting started

Core-Bot is a self-hosted Python application. Run it in a **separate staging bot and private test guild first**; do not experiment on a production data directory.

### Prerequisites

- Python 3.11 or newer and a Linux/Unix host.
- A Discord application with the required intents enabled and appropriate bot permissions/role hierarchy.
- A durable, private local data directory. Run only one bot process per SQLite data directory; do not use a multi-writer/network filesystem.

### Install and configure

Follow the [v28.29-rc1 installation guide](INSTALL-V28.29-RC1.md) for the complete fresh-install and upgrade-rehearsal procedure. In brief:

1. Create an isolated virtual environment and install `requirements.txt`.
2. Configure the bot token and an absolute `DATA_DIR` locally; keep `.env` protected and outside version control.
3. Start the bot in staging and inspect startup logs, command registration, restored views, and Discord permissions.
4. Complete the [staging acceptance checklist](docs/STAGING-ACCEPTANCE.md) before considering any production release.

The bot starts with applications closed. Review their readiness and privacy before opening them. For backup, migration rehearsal, deployment, and rollback steps, use the [production readiness runbook](docs/PRODUCTION-READINESS.md).

## Documentation

| Document | Use it for |
| --- | --- |
| [Install v28.29-rc1](INSTALL-V28.29-RC1.md) | Requirements, fresh staging setup, and safe upgrade rehearsal. |
| [Bot project guide](docs/BOT-GUIDE.md) | Feature overview, command behavior, and implementation notes. |
| [Work in progress](docs/WORK-IN-PROGRESS.md) | Current source status, local validation, and release blockers. |
| [Staging acceptance](docs/STAGING-ACCEPTANCE.md) | Live guild checklist for workflows, permissions, privacy, and recovery. |
| [Production readiness](docs/PRODUCTION-READINESS.md) | Backups, migration rehearsal, deployment, monitoring, and rollback. |
| [Bot ideas](docs/BOT-IDEAS.md) | Proposed future features; ideas listed there are not implemented commitments. |
| [v28.29 setup](V28.29-SETUP.txt) · [release notes](V28.29-RELEASE-NOTES.txt) | Version-specific setup steps and change summary. |

## Development and tests

Create an environment and install the project dependencies:

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

Run the offline test suite:

```sh
python -m pytest -p no:cacheprovider -q
```

The latest recorded local result is **878 passed, 11 warnings**. These tests cover offline behavior and mocked command registration; they cannot verify live Discord permissions, real delivery, production database safety, or deployment. The repository's GitHub Actions workflow also runs the offline checks.

## Security and operational limits

This is a private-source project, not a hosted service. Runtime data may contain sensitive staff or applicant information. Never commit or share bot tokens, `.env` files, live databases, backups, transcripts, staff records, application answers, or appeal content. Keep runtime data and backups access-controlled and separate from the source checkout.

Before an upgrade, stop the running bot, take and verify a complete backup, rehearse migrations on a disposable copy, and test restore and behavior in staging. Do not blindly retry an ambiguous Discord action: check the actual server state and use the documented manager reconciliation path. Channel overwrites cannot restrict the server owner or Discord administrators.

The unified guided setup/readiness inventory is not complete. The previously reported onboarding delivery issue and giveaway-winner job still require investigation against actual server-side state. No production deployment or live Discord fix is claimed by this repository.
