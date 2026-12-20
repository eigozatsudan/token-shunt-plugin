"""Best-effort JSONL telemetry shared by the hook entry points."""
import json
import os
import stat


def append_record(target, record):
    if not target:
        return
    try:
        _append(target, record)
    except Exception:
        pass  # A diagnostic must never alter a hook decision.


def _append(target, record):
    data = (json.dumps(record, separators=(',', ':')) + '\n').encode()
    streams = []
    # Capture inherited descriptors before open can reuse an absent fd 3.
    for stream in (1, 2, 3):
        try:
            streams.append(os.fstat(stream))
        except OSError:
            pass
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND |
                 os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
    try:
        destination = os.fstat(fd)
        if not stat.S_ISREG(destination.st_mode):
            return
        for other in streams:
            if (destination.st_dev, destination.st_ino) == (other.st_dev, other.st_ino):
                return
        # O_APPEND protects existing records; short writes remain best effort.
        os.write(fd, data)
    finally:
        os.close(fd)
