"""Local transcript storage. The bot does not need Google Drive credentials."""
from pathlib import Path
import asyncio
import os
import tempfile

class LocalStorage:
    def __init__(self, local_dir='data'):
        self.local_dir = Path(local_dir)
        self.available = True
        self._transcript_locks = {}

    async def init(self):
        self.local_dir.mkdir(parents=True, exist_ok=True)
        (self.local_dir / 'transcripts').mkdir(mode=0o700, exist_ok=True)

    async def sync_database(self, force=False):
        # SQLite commits locally; this compatibility method performs no backup.
        return True

    async def store_transcript(self, ticket_id, content):
        target = self.local_dir / 'transcripts' / f'ticket-{int(ticket_id)}.txt'
        def write():
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix='.transcript-')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    f.write(content)
                    f.flush()
                    os.fsync(f.fileno())
                import filecmp
                if target.exists() and not filecmp.cmp(str(target),tmp,shallow=False):
                    # Preserve previous closed/reopened conversation before
                    # replacing the canonical transcript. Never discard it if
                    # the archive copy cannot be written.
                    import shutil
                    old_fd,old_path=tempfile.mkstemp(dir=target.parent,prefix=f'ticket-{int(ticket_id)}-previous-',suffix='.txt')
                    try:
                        with os.fdopen(old_fd,'wb') as previous, target.open('rb') as current:
                            shutil.copyfileobj(current,previous)
                            previous.flush();os.fsync(previous.fileno())
                    except Exception:
                        if os.path.exists(old_path):os.unlink(old_path)
                        raise
                os.replace(tmp, target)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
        async with self._transcript_locks.setdefault(int(ticket_id),asyncio.Lock()):
            await asyncio.to_thread(write)
        return str(target)
