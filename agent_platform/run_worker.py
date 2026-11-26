"""Private task worker: no inherited credentials, no automatic execution replay."""

import argparse
import sqlite3
import sys
import threading
import time
from pathlib import Path

from .contracts import PlatformError, canonical
from .models import DeepSeekAdapter, ScriptedAdapter
from .runtime import Harness
from .storage import Store
from .worker_lifetime import parent_channel
from .request_validation import validate_message


def heartbeat(root, run_id, epoch, elapsed, started, finished):
    store = None
    try:
        store = Store(root)
        store.db.execute("PRAGMA busy_timeout=500")
        while not finished.wait(.5):
            try:
                with store.transaction():
                    changed = store.db.execute("UPDATE runs SET elapsed=max(elapsed,?) WHERE id=? AND epoch=? AND state IN ('running','recovering')",
                        (elapsed + time.monotonic() - started, run_id, epoch)).rowcount
                    if changed:
                        store.event(run_id, "run.worker.heartbeat", {"elapsed": store.get("runs", run_id)["elapsed"], "epoch": epoch})
            except sqlite3.OperationalError:
                continue
    except (OSError, sqlite3.Error, PlatformError):
        pass
    finally:
        if store:
            store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--execution-id", required=True)
    args = parser.parse_args()
    store = None
    finished = threading.Event()
    monitor = None
    try:
        with parent_channel() as (key, parent_lost):
            store = Store(args.state)
            harness = Harness(store)
            run = store.get("runs", args.run)
            config = harness.model_config(args.run)
            if run["adapter"] == "deepseek":
                if config is None:
                    raise PlatformError("MODEL_NOT_CONFIGURED", "旧运行需要明确绑定模型版本")
                adapter = DeepSeekAdapter(model=config["model"], api_key=key)
            else:
                adapter = ScriptedAdapter()
            key = None
            monitor = threading.Thread(target=heartbeat, args=(args.state, args.run, run["epoch"] + 1,
                run["elapsed"], time.monotonic(), finished), daemon=True)
            monitor.start()
            result = harness.execute(args.run, adapter, execution_id=args.execution_id, stop_check=parent_lost)
            output = {"type": "finished", "ok": True, "run_id": args.run, "state": result["run_state"]}
            code = 0
    except (PlatformError, OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        output = {"type": "finished", "ok": False, "run_id": args.run,
                  "code": error.code if isinstance(error, PlatformError) else "WORKER_FAILED"}
        code = 2
    finally:
        finished.set()
        if monitor:
            monitor.join(timeout=1)
        if store:
            store.close()
    validate_message('run.finished', output)
    sys.stdout.buffer.write(canonical(output).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
