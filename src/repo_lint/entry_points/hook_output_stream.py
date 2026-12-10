"""Writing a hook's answer to stdout so it arrives whatever the stream's encoding or state."""

from __future__ import annotations

import os
import sys
from typing import TextIO


def _write_utf8(stream: TextIO, text: str) -> None:
    """Write `text` as UTF-8 whatever the stream's own encoding, and flush it."""
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        stream.write(text)
    else:
        stream.flush()
        buffer.write(text.encode("utf-8", errors="surrogateescape"))
    stream.flush()


def _silence_process_stdout() -> None:
    """Point the process's stdout at the null device so a failed write is not reported at exit."""
    try:
        if sys.stdout is not None:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except Exception:
        return


def write_utf8_or_silence(stream: TextIO, text: str, *, is_process_stdout: bool) -> None:
    """Write `text` as UTF-8 and flush it; a stream that cannot take it is given up on quietly.

    Nothing is raised when the write fails. With `is_process_stdout` the process's stdout is
    then pointed at the null device, so the interpreter does not report the failure at exit.
    """
    try:
        _write_utf8(stream, text)
    except Exception:
        if is_process_stdout:
            _silence_process_stdout()
