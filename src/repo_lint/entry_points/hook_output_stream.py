"""Writing a hook's answer to stdout so it arrives whatever the stream's encoding or state."""

from __future__ import annotations

import os
import sys
from typing import TextIO


def write_utf8(stream: TextIO, text: str) -> None:
    """Write `text` as UTF-8 whatever the stream's own encoding, and flush it."""
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        stream.write(text)
    else:
        stream.flush()
        buffer.write(text.encode("utf-8"))
    stream.flush()


def silence_process_stdout() -> None:
    """Point the process's stdout at the null device so a failed write is not reported at exit."""
    try:
        if sys.stdout is not None:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except Exception:
        return
