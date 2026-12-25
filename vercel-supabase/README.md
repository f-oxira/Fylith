# FyLith Vercel + Supabase interaction app

This folder is the separate, request-driven Discord interaction migration. It is not the persistent Gateway bot in [`../gateway-bot/`](../gateway-bot/).

## Contents

- `app.py` — FastAPI entrypoint for signed Discord HTTP interactions.
- `core/` — test-app command registration, operator parsing, and Supabase receipt client.
- `supabase/functions/fylith-receipts/` — Edge Function handlers.
- `supabase/migrations/` — schema migrations for the isolated FyLith schema.
- `tests/` — offline interaction, registration, and Supabase-client tests.
- `docs/` — migration plan and current deployment boundaries.
- `assets/`, `deliverables/`, and `google_drive/` — FyLith brand, promo, and reference assets (not runtime dependencies).

## Important command/runtime boundary

The local registration manifest contains only a small migration subset (`/ticket`, `/gw`, `/announce`, `/suggestions`, `/config`, and `/fylith`). Those names are not the full existing bot command inventory, and registering names without complete handlers would only create more broken commands. Gateway-only commands, components, listeners, and background workers remain in `gateway-bot/` until explicitly ported and staging-tested. There is no Gateway `/config sync` command in this runtime.

Read [`docs/VERCEL-SERVERLESS-STATUS.md`](docs/VERCEL-SERVERLESS-STATUS.md) before deployment. The test endpoint is not production-ready; do not point the production Discord application at it.

## Local development

```sh
cd vercel-supabase
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -p no:cacheprovider -q
```

For the optional FyLith promo/brief asset builders, install `requirements-assets.txt` separately.

## Deployment layout

Use this folder as the Vercel project root (`vercel-supabase`) and as the working directory for Supabase CLI function/migration operations. The connected `fylith` and `fylith-discord-staging` Vercel projects now both have Root Directory set to this folder. This configuration change does not itself deploy code or change Discord routing. Keep the test bot token, operator IDs, and Edge Function secrets in the appropriate host-side secret stores. Never put production credentials in Preview.
