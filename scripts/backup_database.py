"""Create a private, consistent SQLite online backup without touching source data."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import tempfile
import uuid

if __package__:
    from scripts.release_preflight import ROOT, copy_database, database_path, integrity_check
else:
    from release_preflight import ROOT, copy_database, database_path, integrity_check


def create_backup(source: Path, backup_dir: Path) -> Path:
    source = source.resolve()
    backup_dir = backup_dir.resolve()
    if not source.is_file():
        raise FileNotFoundError("Source database does not exist.")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if backup_dir.stat().st_mode & 0o077:
        raise PermissionError("Backup directory must not be accessible to group/other users.")
    if source.parent == backup_dir:
        raise ValueError("Store backups outside the database's immediate directory.")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = backup_dir / f"bot-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3"
    fd, temporary_name = tempfile.mkstemp(prefix=".backup-", suffix=".part", dir=backup_dir)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        os.chmod(temporary, 0o600)
        copy_database(source, temporary)
        if integrity_check(temporary) != "ok":
            raise RuntimeError("Backup failed SQLite integrity_check.")
        with temporary.open("rb") as copied:
            os.fsync(copied.fileno())
        os.replace(temporary, destination)
        os.chmod(destination, 0o600)
        directory_fd = os.open(backup_dir, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return destination
    finally:
        if temporary.exists():
            temporary.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", help="Source database (defaults to DATA_DIR/bot.sqlite3).")
    parser.add_argument("--output-dir", help="Private backup directory; defaults to DATA_DIR/backups.")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    source = database_path(args.database)
    if args.output_dir:
        output = Path(args.output_dir).expanduser().resolve()
    else:
        output = source.parent / "backups"
    try:
        backup = create_backup(source, output)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Backup failed: {exc}\n")
    print(f"Backup created and integrity-checked: {backup}")
    print("This contains SQLite data only; back up transcript files and runtime configuration separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
