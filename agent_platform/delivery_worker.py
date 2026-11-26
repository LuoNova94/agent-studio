"""One explicitly requested delivery command in a private supervised process."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .contracts import PlatformError, canonical
from .desktop_delivery import DesktopDelivery
from .storage import Store
from .worker_lifetime import parent_channel
from .request_validation import validate_message


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    store = None
    try:
        request = sys.stdin.buffer.readline(16385)
        if len(request) > 16384:
            raise PlatformError('REQUEST_LIMIT', '交付请求超过上限')
        request = json.loads(request)
        validate_message('delivery.request', request)
        with parent_channel() as (_, stopped):
            store = Store(args.state)
            value = DesktopDelivery(store, stop_check=stopped).execute(**request)
            result = {'ok': True, 'value': value}
        validate_message('delivery.response', result)
        encoded = canonical(result).encode('utf-8')
        if len(encoded) > 2_000_000:
            raise PlatformError('RESPONSE_LIMIT', '交付结果超过桌面上限；状态已保留，请重新核对')
        code = 0
    except (PlatformError, OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        encoded = canonical({'ok': False, 'error': {'code': error.code if isinstance(error, PlatformError) else 'DELIVERY_FAILED',
            'message': str(error)[:2000] if isinstance(error, PlatformError) else '交付未完成，保留现场供核对'}}).encode('utf-8')
        code = 2
    finally:
        if store:
            store.close()
    sys.stdout.buffer.write(encoded + b'\n'); sys.stdout.buffer.flush()
    return code


if __name__ == '__main__':
    raise SystemExit(main())
