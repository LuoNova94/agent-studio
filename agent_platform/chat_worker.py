"""Private one-turn model worker. Credentials enter once via an anonymous pipe."""

import argparse
import json
import sys
from pathlib import Path

from .chat import ChatService
from .contracts import PlatformError, canonical
from .models import DeepSeekAdapter
from .storage import Store
from .worker_lifetime import parent_channel
from .request_validation import validate_message


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--turn", required=True)
    args = parser.parse_args()
    store = None
    try:
        with parent_channel() as (key, parent_lost):
            store = Store(args.state)
            service = ChatService(store)
            row = service._get(args.turn)
            config = json.loads(row["model_config"])
            adapter = DeepSeekAdapter(model=config["model"], api_key=key)
            key = None
            result = service.execute(args.turn, adapter, stop_check=parent_lost)
            output = {"type": "finished", "ok": True, "turn_id": args.turn, "state": result["state"]}
            code = 0
    except (PlatformError, OSError, ValueError, TypeError, KeyError) as error:
        output = {"type": "finished", "ok": False, "turn_id": args.turn,
                  "code": error.code if isinstance(error, PlatformError) else "WORKER_FAILED"}
        code = 2
    finally:
        if store:
            store.close()
    validate_message('chat.finished', output)
    sys.stdout.buffer.write(canonical(output).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
