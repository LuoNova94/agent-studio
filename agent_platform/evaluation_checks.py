"""Execute explicitly approved checks on copies of exact evaluation inputs."""
import hashlib
import shutil
import tempfile
from pathlib import Path

from .contracts import PlatformError
from .workspace import file_inventory, permitted, run_tests


CHECK_KINDS = ('build', 'types', 'static')


def validate_commands(commands):
    if (not isinstance(commands, dict) or not commands or set(commands) - set(CHECK_KINDS) or
            any(not isinstance(argv, list) or not 1 <= len(argv) <= 30 or
                any(not isinstance(arg, str) or not arg or len(arg) > 1000 or '\x00' in arg for arg in argv) or
                not argv[0].strip() for argv in commands.values())):
        raise PlatformError('VALIDATION_ERROR', '独立检查需要程序和参数组成的非空文本数组')


def _copy_inputs(source, repo, subject, destination):
    from .integration import git_data

    snapshot = subject['snapshot']
    for relative, entry in snapshot['files'].items():
        target = permitted(destination, relative, allow_hidden=True)
        if 'sha256' not in entry or any(part.casefold().startswith('.env') for part in Path(relative).parts):
            raise PlatformError('FORBIDDEN', '独立检查副本不接受链接或 .env 文件')
        if subject['integration']:
            data = git_data(repo, 'show', snapshot['head'] + ':' + relative)
        else:
            data = permitted(source, relative, allow_hidden=True).read_bytes()
        if hashlib.sha256(data).hexdigest() != entry['sha256']:
            raise PlatformError('EVALUATION_STALE', '独立检查输入已变化，请重新批准')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(entry['mode'])
    if file_inventory(destination) != snapshot['files']:
        raise PlatformError('EVALUATION_STALE', '独立检查副本与批准的文件指纹不一致')


def _inputs_unchanged(root, files):
    for relative, entry in files.items():
        try:
            path = permitted(root, relative, allow_hidden=True)
            info = path.stat()
            if (not path.is_file() or info.st_size > 2_000_000 or info.st_mode & 0o777 != entry['mode'] or
                    hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256']):
                return False
        except (OSError, PlatformError):
            return False
    return True


def execute_checks(source, repo, subject, commands, stop_check):
    def ensure_running():
        if stop_check and stop_check():
            raise PlatformError('RUN_CANCELLED', '独立检查已中止，请重新批准检查')

    results = {}
    with tempfile.TemporaryDirectory(prefix='agentstudio-checks-') as directory:
        root = Path(directory)
        frozen = root / 'approved'
        frozen.mkdir()
        ensure_running()
        _copy_inputs(source, repo, subject, frozen)
        for kind in CHECK_KINDS:
            if kind not in commands:
                continue
            ensure_running()
            workspace = root / kind
            shutil.copytree(frozen, workspace)
            if file_inventory(workspace) != subject['snapshot']['files']:
                raise PlatformError('EVALUATION_STALE', '独立检查副本在启动前已发生变化')
            ensure_running()
            result = run_tests(workspace, commands[kind], stop_check=ensure_running)
            ensure_running()
            if not _inputs_unchanged(workspace, subject['snapshot']['files']):
                result['code'] = 'CHECK_INPUT_CHANGED'
            if len(result['output']) > 12000:
                result['output'] = result['output'][:12000]
                result['output_clipped'] = True
            results[kind] = result
    return results
