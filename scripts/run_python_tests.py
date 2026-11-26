"""Run offline Python regression with the same private environment as workers.

Windows patch.dict(os.environ) can remove empty variables from the native
environment while retaining them in Python's mapping. Inherited GIT_CONFIG_COUNT
then makes unrelated Git commands fail. Isolate the regression child process;
never edit the user's global Git configuration or weaken production checks.
"""
import os
import subprocess
import sys
from pathlib import Path


def main():
    allowed = {'PATH','PATHEXT','SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','LANG','LC_ALL'}
    env = {key:value for key,value in os.environ.items() if key.upper() in allowed}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    args = sys.argv[1:] or ['discover','-s','tests','-v']
    return subprocess.run([sys.executable,'-B','-m','unittest',*args],
                          cwd=Path(__file__).resolve().parents[1], env=env).returncode


if __name__ == '__main__':
    raise SystemExit(main())
