"""Bounded JSON-lines transport used privately by Electron Main, without shell/SQL."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .contracts import PlatformError, canonical, text
from .gateway import CommandGateway
from .storage import Store
from .request_schema import DEFINITIONS, GATEWAY
from .request_validation import matches, validate_message


MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 2_000_000


def response(request, gateway):
    if not isinstance(request, dict) or set(request) != {"schema_version", "id", "method", "params"}:
        raise PlatformError("VALIDATION_ERROR", "命令信封字段无效")
    if type(request["schema_version"]) not in {int, float} or request["schema_version"] != 1:
        raise PlatformError("VALIDATION_ERROR", "命令协议版本不支持")
    text(request["id"], "id", 200)
    identifier = request['id']  # Correlation identities must be echoed exactly.
    if isinstance(request['method'], str) and request['method'] not in GATEWAY:
        raise PlatformError('UNKNOWN_COMMAND', '未开放此应用命令')
    request = validate_message('bridge.request', request)
    value = gateway.dispatch(request["method"], request["params"])
    return {"schema_version": 1, "id": identifier, "ok": True, "value": value}


def serve(gateway, source, sink):
    while True:
        line = source.readline(MAX_REQUEST_BYTES + 1)
        if not line:
            break
        identifier = None
        oversized = len(line) > MAX_REQUEST_BYTES
        try:
            if oversized:
                raise PlatformError("REQUEST_LIMIT", "应用请求超过大小上限")
            request = json.loads(line)
            if isinstance(request, dict) and matches(DEFINITIONS['Identifier'], request.get('id')):
                identifier = request["id"]
            result = response(request, gateway)
            encoded = canonical(result).encode("utf-8")
            if len(encoded) > MAX_RESPONSE_BYTES:
                raise PlatformError("RESPONSE_LIMIT", "结果超过大小上限，请缩小分页")
        except (PlatformError, OSError, ValueError, TypeError, sqlite3.Error) as exc:
            code = exc.code if isinstance(exc, PlatformError) else "INVALID_REQUEST"
            message = str(exc)[:2000] if isinstance(exc, PlatformError) else "请求格式或持久化操作失败"
            encoded = canonical({"schema_version": 1, "id": identifier, "ok": False,
                                 "error": {"code": code, "message": message}}).encode("utf-8")
        sink.write(encoded + b"\n")
        sink.flush()
        if oversized:
            break  # Do not interpret the rest of a split oversized frame as new commands.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--project", action="append", default=None)
    parser.add_argument("--grant-repo", type=Path, action="append", default=[])
    args = parser.parse_args()
    store = None
    try:
        store = Store(args.state)
        gateway = CommandGateway(store, allowed_projects=args.project, repository_grants=args.grant_repo)
        serve(gateway, sys.stdin.buffer, sys.stdout.buffer)
        return 0
    except (PlatformError, OSError, sqlite3.Error) as exc:
        result = {"schema_version": 1, "id": None, "ok": False,
                  "error": {"code": exc.code if isinstance(exc, PlatformError) else "STARTUP_FAILED",
                            "message": str(exc)[:1000] if isinstance(exc, PlatformError) else "应用服务启动失败"}}
        sys.stdout.buffer.write(canonical(result).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
        return 2
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
