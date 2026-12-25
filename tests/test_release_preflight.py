import os
import tempfile
import unittest
from pathlib import Path

from core.database import Database
from scripts.backup_database import create_backup
from scripts.release_preflight import integrity_check, rehearse_migrations


class ReleasePreflightTests(unittest.IsolatedAsyncioTestCase):
    def test_backup_refuses_group_or_world_accessible_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "runtime.sqlite3"
            source.touch()
            backup_dir = root / "backups"
            backup_dir.mkdir(mode=0o700)
            os.chmod(backup_dir, 0o755)
            try:
                with self.assertRaises(PermissionError):
                    create_backup(source, backup_dir)
            finally:
                os.chmod(backup_dir, 0o700)

    async def test_migration_rehearsal_uses_a_copy_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "runtime.sqlite3"
            database = Database(str(source))
            await database.init()
            await database.execute(
                "INSERT INTO configs(guild_id,data,updated_at) VALUES(?,?,?)",
                ("guild-1", '{"roles":{"manager_role_ids":["123"]}}', "test"),
            )
            await database.close()

            self.assertEqual(integrity_check(source), "ok")
            backup = create_backup(source, Path(directory) / "secure-backups")
            self.assertEqual(integrity_check(backup), "ok")
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            await rehearse_migrations(backup)
            self.assertEqual(integrity_check(source), "ok")

            reopened = Database(str(source))
            await reopened.init()
            row = await reopened.fetchone("SELECT data FROM configs WHERE guild_id=?", ("guild-1",))
            self.assertEqual(row["data"], '{"roles":{"manager_role_ids":["123"]}}')
            await reopened.close()


if __name__ == "__main__":
    unittest.main()
