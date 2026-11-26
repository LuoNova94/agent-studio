"""Tool-free model reviewer. Input and output are copies; no database is opened."""
import json
import sys

from .contracts import PlatformError, canonical, text
from .evaluation_model import BUNDLE_LIMIT, review
from .models import DeepSeekAdapter


def main(adapter_factory=None):
    try:
        raw = sys.stdin.buffer.readline(BUNDLE_LIMIT + 10001)
        if len(raw) > BUNDLE_LIMIT + 10000:
            raise PlatformError('EVALUATION_LIMIT', '评价输入超过上限')
        frame = json.loads(raw)
        if not isinstance(frame, dict) or set(frame) != {'model', 'api_key', 'bundle'}:
            raise PlatformError('VALIDATION_ERROR', '评价进程输入格式错误')
        model = text(frame['model'], 'model', 100)
        key = text(frame.pop('api_key'), 'api_key', 4096)
        adapter = (adapter_factory or (lambda model, key: DeepSeekAdapter(
            model=model, api_key=key, max_output_tokens=4000)))(model, key)
        key = None
        report = review(frame['bundle'], adapter)
        output = {'ok': True, 'subject_hash': frame['bundle']['subject_hash'], 'report': report}
        code = 0
    except (PlatformError, OSError, ValueError, TypeError, KeyError):
        # Neither raw model content nor credential/input frames enter diagnostics.
        output, code = {'ok': False, 'code': 'EVALUATION_WORKER_FAILED'}, 2
    sys.stdout.buffer.write(canonical(output).encode('utf-8') + b'\n')
    sys.stdout.buffer.flush()
    return code


if __name__ == '__main__':
    raise SystemExit(main())
