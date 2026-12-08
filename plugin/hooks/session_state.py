"""Read coherent snapshots and serialize updates to a private session JSON file."""
import fcntl
import json
import os


def read_json(path):
    if path is None:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding='utf-8') as source:
            return json.load(source)
    except (OSError, ValueError):
        return None


def update_json(path, change):
    """Publish change(previous) atomically. Returning None skips the update."""
    if path is None:
        return False
    import tempfile
    try:
        # The lock inode stays put while the JSON inode is replaced.
        fd = os.open(path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if path.is_symlink():
                return False
            state = change(read_json(path))
            if state is None:
                return False
            temp = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                               dir=path.parent, delete=False)
            try:
                with temp:
                    json.dump(state, temp)
                os.replace(temp.name, path)
            finally:
                if os.path.exists(temp.name):
                    os.unlink(temp.name)
        return True
    except OSError:
        return False
