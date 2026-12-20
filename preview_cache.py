"""Local versioned full-page renders. A cache failure must never block the catalogue."""
from hashlib import blake2b
import os
from pathlib import Path
import re
import shutil
import tempfile
import time


_LIMIT = 4 * 1024 ** 3
_FILENAME = re.compile(r"[0-9a-f]{40}-[1-9][0-9]*\.png")
_MAGIC = b"\x89PNG\r\n\x1a\n"


def version(path, modified, size):
    return (os.fspath(path), modified, size)


def file_key(row):
    return version(row["path"], row["modified"], row["size"])


def prefix(key):
    path, modified, size = key[:3]
    name = f"canvas-v1\0{os.path.normcase(path)}\0{modified}\0{size}"
    return blake2b(name.encode("utf-8","surrogatepass"), digest_size=20).hexdigest()


class PreviewCache:
    """A flat directory local to one catalogue. Readers never stat the network path."""
    def __init__(self, db_path):
        path = Path(db_path)
        self.root = path.with_name(path.name + ".previews")
        self.last_prune = 0

    def location(self, key):
        return self.root / f"{prefix(key)}-{int(key[3])}.png"

    def read(self, key):
        path = self.location(key)
        try:
            if path.stat().st_size > 64 * 1024**2:
                return b""
            data = path.read_bytes()
            if data.startswith(_MAGIC) and data[-8:-4] == b"IEND":
                try:
                    os.utime(path, None)
                except OSError:
                    pass
                return data
        except OSError:
            pass
        return b""

    def write(self, key, data):
        if not data or not data.startswith(_MAGIC) or data[-8:-4] != b"IEND":
            return False
        temp = None
        try:
            self.root.mkdir(exist_ok=True)
            if shutil.disk_usage(self.root).free < 1024**3 + len(data):
                return False
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False, prefix="render-", suffix=".part") as out:
                temp = Path(out.name)
                out.write(data)
            os.replace(temp, self.location(key))
            if time.monotonic() - self.last_prune > 90:
                self.prune()
            return True
        except OSError:
            return False
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def prune(self, valid=None, limit=_LIMIT):
        """Discard removed/changed versions, then the least recently used renders."""
        self.last_prune = time.monotonic()
        try:
            entries = []
            total = 0
            for item in self.root.iterdir():
                try:
                    if not _FILENAME.fullmatch(item.name):
                        if (re.fullmatch(r"render-[\w-]+\.part", item.name) and
                                time.time() - item.stat().st_mtime > 86400):
                            item.unlink()
                        continue
                    if valid is not None and item.name[:40] not in valid:
                        item.unlink()
                        continue
                    info = item.stat()
                    total += info.st_size
                    entries.append((info.st_mtime_ns, info.st_size, item))
                except OSError:
                    continue
            for _, size, item in sorted(entries):
                if total <= limit:
                    break
                try:
                    item.unlink()
                    total -= size
                except OSError:
                    continue
        except OSError:
            pass
