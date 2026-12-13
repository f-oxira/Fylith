"""Offline production preflight and disposable SQLite migration rehearsal.

This never edits the configured source database. Use the migration rehearsal
against a current production backup before any deployment; live Discord staging
checks remain a separate release gate.
"""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def database_path(value: str | None) -> Path:
    if value:
        path = Path(value).expanduser()
    else:
        data_dir = Path(os.getenv("DATA_DIR", "data")).expanduser()
        if not data_dir.is_absolute():
            data_dir = ROOT / data_dir
        path = data_dir / "bot.sqlite3"
    return path.resolve()


def integrity_check(path: Path) -> str:
    uri = path.as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=10) as connection:
        result = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError("SQLite integrity_check failed; no migration was attempted.")
        return result


def copy_database(source: Path, destination: Path) -> None:
    """Make a consistent online backup (including WAL) without modifying source."""
    source_uri = source.as_uri() + "?mode=ro"
    with sqlite3.connect(source_uri, uri=True, timeout=30) as original:
        with sqlite3.connect(destination, timeout=30) as backup:
            original.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Disposable database copy failed its integrity check.")


async def rehearse_migrations(source: Path) -> None:
    """Upgrade only a private temporary copy, then verify integrity and shutdown."""
    from core.database import Database

    with tempfile.TemporaryDirectory(prefix="core-bot-migration-rehearsal-") as directory:
        copy_path = Path(directory) / "rehearsal.sqlite3"
        copy_database(source, copy_path)
        os.chmod(copy_path, 0o600)
        database = Database(str(copy_path))
        try:
            await database.init()
            check = await database.fetchone("PRAGMA integrity_check")
            if not check or check[0] != "ok":
                raise RuntimeError("Upgraded disposable copy failed its integrity check.")
        finally:
            await database.close()
        integrity_check(copy_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", help="SQLite database path (defaults to DATA_DIR/bot.sqlite3).")
    parser.add_argument(
        "--rehearse-migrations",
        action="store_true",
        help="Upgrade an online backup in a temporary directory; never mutate the source database.",
    )
    parser.add_argument(
        "--require-token",
        action="store_true",
        help="Fail unless DISCORD_BOT_TOKEN is present; never display it.",
    )
    args = parser.parse_args(argv)

    failures = []
    if sys.version_info < (3, 11):
        failures.append("Python 3.11 or newer is required for the supported release environment.")
    try:
        import discord
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
        version = tuple(int(part) for part in discord.__version__.split(".")[:2])
        if not (2, 7) <= version < (3, 0):
            failures.append("Installed discord.py version is outside the supported 2.7.x+ major range.")
    except (ImportError, ValueError):
        failures.append("Required runtime dependencies are missing or could not be inspected.")

    if args.require_token and not os.getenv("DISCORD_BOT_TOKEN"):
        failures.append("DISCORD_BOT_TOKEN is not configured (its value is never printed).")

    path = database_path(args.database)
    if not path.is_file():
        failures.append(f"Runtime database does not exist: {path}")
    else:
        try:
            integrity_check(path)
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            failures.append(f"Database integrity check failed: {exc}")
        else:
            print("PASS · source database opens read-only and passes SQLite integrity_check")
            try:
                mode = path.stat().st_mode & 0o777
                if mode & 0o077:
                    failures.append("Database file is accessible to group/other users; restrict host permissions before production.")
                parent_mode = path.parent.stat().st_mode & 0o777
                if parent_mode & 0o077:
                    failures.append("Database directory is accessible to group/other users; restrict host permissions before production.")
            except OSError as exc:
                failures.append(f"Could not verify database filesystem permissions: {exc}")
            if args.rehearse_migrations:
                try:
                    asyncio.run(rehearse_migrations(path))
                except Exception as exc:  # fail closed; exception text is local, never includes DB content
                    failures.append(f"Disposable migration rehearsal failed: {type(exc).__name__}: {exc}")
                else:
                    print("PASS · current source database copied online; migrations completed on disposable copy; upgraded copy passed integrity_check")

    if failures:
        for failure in failures:
            print(f"BLOCKER · {failure}", file=sys.stderr)
        return 1
    print("PASS · offline preflight checks completed; live Discord staging and restore verification are still required")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
