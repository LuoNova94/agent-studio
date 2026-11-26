"""Supervise the fixed read-only model worker; secrets use stdin only."""
import json
import os
import subprocess
import sys
from pathlib import Path

from .contracts import PlatformError, canonical
from .evaluation_model import validate_report


def run_review(bundle, model, api_key):
    allowed = {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL'}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    try:
        process = subprocess.run([sys.executable, '-B', '-m', 'agent_platform.evaluation_worker'],
            cwd=Path(__file__).resolve().parents[1], env=env,
            input=canonical({'model': model, 'api_key': api_key, 'bundle': bundle}).encode('utf-8') + b'\n',
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        if process.returncode or len(process.stdout) > 100000:
            raise ValueError()
        value = json.loads(process.stdout)
        if set(value) != {'ok', 'subject_hash', 'report'} or value['ok'] is not True or value['subject_hash'] != bundle['subject_hash']:
            raise ValueError()
        return validate_report(value['report'], bundle)
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        raise PlatformError('EVALUATION_WORKER_FAILED', '独立评价未完整结束，未记作通过') from None
