"""Private parent pipe and owned-process cleanup shared by model workers."""

import contextlib
import json
import os
import sys
import threading

from .contracts import PlatformError
from .native import terminate_owned_processes
from .request_validation import validate_message


@contextlib.contextmanager
def parent_channel():
    line = sys.stdin.buffer.readline(16385)
    if len(line) > 16384:
        raise PlatformError("CREDENTIAL_CHANNEL_ERROR", "凭据通道无效")
    frame = json.loads(line)
    try:
        validate_message('credential', frame)
    except PlatformError:
        raise PlatformError("CREDENTIAL_CHANNEL_ERROR", "凭据通道无效")
    finished, parent_lost = threading.Event(), threading.Event()
    def watch():
        try:
            # A daemon must not hold Python's buffered-stdin lock at interpreter
            # shutdown while Main is still waiting for this worker to exit.
            os.read(sys.stdin.fileno(), 1)
        finally:
            parent_lost.set()
            if not finished.wait(3):
                terminate_owned_processes()
                os._exit(87)
    threading.Thread(target=watch, daemon=True).start()
    try:
        yield frame.pop("api_key"), parent_lost.is_set
    finally:
        finished.set()
