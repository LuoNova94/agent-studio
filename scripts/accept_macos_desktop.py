"""在有桌面会话的 Mac 上构建并验收 Agent Studio 的本地预览。"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / 'apps' / 'desktop'
PROJECT = 'macOS 中文验收项目'
TASK = '修复加法并运行测试'
MESSAGE = '这是 macOS 离线验收消息，退出重开后应保留。'

SEED = '''
import json, shutil, sqlite3, ssl, sys
from contextlib import closing
from pathlib import Path
import agent_platform.bridge as bridge
from agent_platform.application import ApplicationService
from agent_platform.cli import fixture
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.models import ScriptedAdapter
from agent_platform.runtime import Harness
from agent_platform.storage import Store

profile = Path(sys.argv[1])
repo = profile.parent / '可信 中文仓库'
resources = Path(sys.executable).resolve().parents[2]
assert resources.name == 'Resources' and sys.flags.isolated
assert all(path and Path(path).resolve().is_relative_to(resources) for path in sys.path)
assert Path(bridge.__file__).resolve().is_relative_to(resources / 'backend')
assert shutil.which('python3') is None and shutil.which('python') is None
project_name, task_name, message_text = sys.argv[2:]
fixture(repo)
with closing(Store(profile / 'state')) as store:
    service = ApplicationService(store)
    project = service.register_project(repo, project_name, 'register')['project_id']
    architect = service.agents(project)[0]
    message = service.send(project, architect['conversation_id'], message_text, 'seed-message')
    member = store.create_agent(project, {**BACKEND_EXAMPLE, 'name': '离线验收工程师'}, 'member')
    harness = Harness(store)
    task = harness.create_task(project, member, task_name, [sys.executable, '-B', '-m', 'unittest'], 'task', ['calculator.py'])
    run = harness.start(task, 'fake')
    result = harness.execute(run, ScriptedAdapter())
    assert result['run_state'] == 'completed', result
    assert store.get('tasks', task)['state'] == 'verifying'
    assert (repo / 'calculator.py').read_text().endswith('return a - b\\n')
    assert store.db.execute('PRAGMA foreign_key_check').fetchall() == []
    print(json.dumps(dict(project_id=project, task_id=task, run_id=run, message_id=message['id'],
                          task_state='verifying', run_state='completed', python=sys.version.split()[0],
                          isolated_python=True, system_python_on_path=False)))
'''

CHECK_STATE = '''
import json, sqlite3, sys
from contextlib import closing
from pathlib import Path

profile = Path(sys.argv[1])
ids = json.loads(sys.argv[2])
assert (profile / 'browser').is_dir(), 'Electron did not create the isolated browser profile'
db = profile / 'state' / 'state.sqlite'
with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
    for table, expected in [('projects', sys.argv[3]), ('tasks', 'verifying'),
                            ('runs', 'completed'), ('messages', sys.argv[4])]:
        column = {'projects': 'name', 'messages': 'content'}.get(table, 'state')
        actual = conn.execute(f'SELECT {column} FROM {table} WHERE id=?', (ids[table],)).fetchone()
        assert actual == (expected,), (table, actual)
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
print('Fixture project, message, task and run IDs verified after shutdown.')
'''

CHECK_WINDOWS_SNAPSHOT = '''
import json, shutil, sqlite3, subprocess, sys
from contextlib import closing
from pathlib import Path
from agent_platform.snapshots import SnapshotService

original, copied, recovered = map(Path, sys.argv[1:])
shutil.copytree(original, copied)
expected = json.loads((copied / 'manifest.json').read_bytes())
# Archive tools can mask Unix permission bits. Restore the synthetic fixture's
# recorded data-file modes on the copy before validating the original hashes.
for relative, item in expected['inventory'].items():
    path = copied / relative
    assert path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(copied.resolve())
    assert item['mode'] == 0o666
    path.chmod(item['mode'])
SnapshotService.verify(copied)
result = SnapshotService.restore(copied, recovered)
assert result['projects'] == 1 and result['runs'] == 3 and not result['automatic_execution']
with closing(sqlite3.connect((recovered / 'state.sqlite').as_uri() + '?mode=ro', uri=True)) as conn:
    repo_id = expected['projects'][0]['id']
    repo = Path(conn.execute('SELECT repo_path FROM projects WHERE id=?', (repo_id,)).fetchone()[0])
    assert repo.is_relative_to(recovered)
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
assert head == expected['projects'][0]['head']
subprocess.run([sys.executable, '-I', '-B', '-m', 'unittest', 'discover', '-v'], cwd=repo, check=True)
print(json.dumps(dict(ok=True, projects=result['projects'], runs=result['runs'], head=head,
                      foreign_key_check=True, original_workspace_modes_verified=True)))
'''


class AcceptanceError(RuntimeError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def evidence_summary(log):
    for line in reversed(log.read_text(encoding='utf-8', errors='replace').splitlines()):
        if line.startswith('{'):
            return json.loads(line)
    raise AcceptanceError(f'缺少验收结果，请看 {log.name}。')


def accept(output, report, save):
    env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL', 'TMPDIR') if key in os.environ}
    env.setdefault('PATH', os.defpath)
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')

    def run(name, label, args, *, cwd=ROOT, command_env=env, timeout=180):
        report['current_step'] = name
        log = output / (name + '.log')
        step = {'log': log.name, 'exit_code': None}
        report['commands'][name] = step
        save()
        print(f'{label}（日志 {log.name}）', flush=True)
        with log.open('xb') as stream:
            result = subprocess.run(args, cwd=cwd, env=command_env, stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
        step['exit_code'] = result.returncode
        save()
        if result.returncode:
            raise AcceptanceError(f'{label}失败，退出码 {result.returncode}。请看 {log.name}。')
        return log

    if not sys.stdin.isatty():
        raise AcceptanceError('请在 Mac 桌面会话的终端运行，以便现场确认两次窗口。')
    if sys.version_info < (3, 11):
        raise AcceptanceError('需要 Python 3.11 或更新版本。')
    architecture = platform.machine()
    if architecture not in {'arm64', 'x86_64'}:
        raise AcceptanceError('需要 Apple Silicon 或 Intel Mac。')
    programs = {name: shutil.which(name, path=env['PATH']) for name in ('python3', 'git', 'node', 'npm')}
    missing = [name for name, location in programs.items() if not location]
    if missing:
        raise AcceptanceError('请先安装并配置 ' + '、'.join(missing) + '。')
    # Vite reads mode-specific env files from its own working directory.
    if any(item.name == '.env' or (item.name.startswith('.env.') and item.name != '.env.example')
           for item in DESKTOP.iterdir()):
        raise AcceptanceError('桌面目录有环境配置文件。请使用新的验收源码副本。')
    if not (DESKTOP / 'package-lock.json').is_file():
        raise AcceptanceError('源码副本缺少 apps/desktop/package-lock.json。')

    versions = {'architecture': architecture, 'script_python': platform.python_version()}
    for name, args in {
        'macos': ['/usr/bin/sw_vers'],
        'uname': ['/usr/bin/uname', '-m'],
        'xcode_tools': ['/usr/bin/xcode-select', '-p'],
        'python3': [programs['python3'], '-B', '--version'],
        'git': [programs['git'], '--version'],
        'node': [programs['node'], '--version'],
        'node_arch': [programs['node'], '-p', 'process.arch'],
        'npm': [programs['npm'], '--version'],
    }.items():
        log = run(name, f'检查 {name}', args)
        versions[name] = log.read_text(encoding='utf-8').strip()
    report['versions'] = versions
    save()
    if tuple(map(int, versions['python3'].split()[1].split('.')[:2])) < (3, 11):
        raise AcceptanceError('终端通过 python3 找到的版本必须是 3.11 或以上。')
    if tuple(map(int, versions['node'].lstrip('v').split('.')[:2])) < (22, 12):
        raise AcceptanceError('需要 Node.js 22.12 或更新版本。')
    if versions['node_arch'] != {'arm64': 'arm64', 'x86_64': 'x64'}[architecture]:
        raise AcceptanceError('Node.js 与运行验收脚本的 Python 架构不同。请使用同一架构。')

    npm = programs['npm']
    npm_env = {**env, 'NPM_CONFIG_USERCONFIG': os.devnull, 'NPM_CONFIG_GLOBALCONFIG': os.devnull}
    run('npm-ci', '按锁定版本安装桌面依赖', [npm, 'ci', '--no-audit', '--no-fund'],
        cwd=DESKTOP, command_env=npm_env, timeout=1200)
    run('python-tests', '运行完整离线 Python 回归，可能需要较长时间',
        [sys.executable, '-B', 'scripts/run_python_tests.py'], timeout=7200)
    run('desktop-build', '构建桌面应用', [npm, 'run', 'build'], cwd=DESKTOP, command_env=npm_env)
    tests = sorted(path.relative_to(DESKTOP).as_posix() for path in (DESKTOP / 'tests').glob('*.test.cjs'))
    if not tests:
        raise AcceptanceError('未找到桌面回归测试。')
    run('desktop-tests', '运行桌面 Node.js 回归', [programs['node'], '--test', '--test-concurrency=1', *tests],
        cwd=DESKTOP, timeout=900)
    log = run('electron-boundaries', '在 Electron 中检查窗口和请求边界',
              [npm, 'run', 'test:boundaries'], cwd=DESKTOP, command_env=npm_env)
    boundary = evidence_summary(log)
    if boundary.get('actual_preload_request') is not True or boundary.get('ok') is not True:
        raise AcceptanceError(f'未核对到实际窗口边界结果，请看 {log.name}。')
    print('接下来会检查系统钥匙串。若系统弹出访问提示，请在 Mac 上处理。', flush=True)
    log = run('electron-vault', '在 Electron 中检查系统钥匙串、重开及受控轮换',
              [npm, 'run', 'test:vault:os'], cwd=DESKTOP, command_env=npm_env, timeout=600)
    vault = evidence_summary(log)
    if not (vault.get('standalone_reopen') is True and vault.get('post_maintenance_reopen') is True
            and vault.get('production', {}).get('ok') is True):
        raise AcceptanceError(f'未核对到钥匙串测试及重开结果，请看 {log.name}。')
    run('electron-permissions', '在 Electron 中检查权限及重开后的设置',
        [npm, 'run', 'test:permissions'], cwd=DESKTOP, command_env=npm_env, timeout=300)

    app = output / 'AgentStudio.app'
    run('macos-package', '制作此 Mac 架构的预览包',
        [sys.executable, '-B', 'scripts/package_macos.py', '--out', str(app)], command_env=npm_env, timeout=1200)
    working = output / '验收 工作区'
    working.mkdir()
    relocated = working / 'Agent Studio 中文预览.app'
    run('relocate', '复制预览包到含中文和空格的路径', ['/usr/bin/ditto', str(app), str(relocated)])
    run('relocated-signature', '核对移动后预览包本地签名',
        ['/usr/bin/codesign', '--verify', '--deep', '--strict', str(relocated)], cwd=working)
    profile = working / '隔离 用户状态'
    bundled_python = relocated / 'Contents' / 'Resources' / 'python' / 'bin' / 'python3'
    git_bin = working / 'git-bin'
    git_bin.mkdir()
    (git_bin / 'git').symlink_to(Path(programs['git']).absolute())
    smoke_env = {**env, 'PATH': str(git_bin), 'PYTHONPATH': str(ROOT)}
    log = run('packaged-python', '用内置 Python 执行真实离线样例任务',
              [str(bundled_python), '-I', '-B', '-c', SEED, str(profile), PROJECT, TASK, MESSAGE],
              cwd=working, command_env=smoke_env)
    fixture = evidence_summary(log)
    report.update(app=str(app), relocated_app=str(relocated), profile=str(profile), fixture=fixture)
    windows_snapshot = ROOT / 'fixtures' / 'windows-offline-snapshot'
    if windows_snapshot.is_dir():
        log = run('restore-windows-snapshot', '用内置 Python 恢复 Windows 离线样例的快照',
                  [str(bundled_python), '-I', '-B', '-c', CHECK_WINDOWS_SNAPSHOT, str(windows_snapshot),
                   str(working / '复制的 Windows 快照'), str(working / '恢复的 Windows 状态')],
                  cwd=working, command_env=smoke_env, timeout=300)
        report['windows_snapshot_restore'] = evidence_summary(log)
    save()
    ids = {table: fixture[key] for table, key in (('projects', 'project_id'), ('tasks', 'task_id'),
                                                ('runs', 'run_id'), ('messages', 'message_id'))}
    for index, label in enumerate(('首次启动', '退出后重开'), 1):
        print(f'请在窗口中核对「{PROJECT}」和架构师独立会话中的「{MESSAGE}」', flush=True)
        print(f'进入「任务记录」，确认「{TASK}」显示「候选待审阅」和「离线脚本 · 候选完成」。', flush=True)
        print('看完请按 Command-Q 退出应用，再回到终端。', flush=True)
        run(f'packaged-launch-{index}', label,
            ['/usr/bin/open', '-n', '-W', '-a', str(relocated), '--args', f'--data-dir={profile}'],
            cwd=working, timeout=None)
        run(f'packaged-state-{index}', '验收退出后核对工作区记录',
            [str(bundled_python), '-I', '-B', '-c', CHECK_STATE, str(profile), json.dumps(ids), PROJECT, MESSAGE],
            cwd=working, command_env=smoke_env)
        confirmation = input(f'{label}确认已看到项目、消息和任务，并用 Command-Q 退出。请输入 yes 并回车（其他输入终止） ')
        if confirmation.strip() != 'yes':
            raise AcceptanceError(f'未确认{label}的窗口检查。')
        report['manual_confirmations'].append({'launch': index, 'confirmed_at': utc_now(),
                                               'project_visible': True, 'message_visible': True,
                                               'task_visible': True, 'quit_with_command_q': True})
        save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path, help='尚不存在的验收证据目录')
    args = parser.parse_args()
    if sys.platform != 'darwin':
        parser.exit(2, '这项验收需要在实际 Mac 上运行。\n')
    output = args.output.expanduser().absolute()
    try:
        output.mkdir(mode=0o700, parents=True)
    except OSError as error:
        parser.exit(2, f'无法创建新的验收目录 {output}（{error.strerror}）。\n')
    output = output.resolve()

    report = {'format': 1, 'scope': 'offline_desktop_preview', 'status': 'incomplete',
              'started_at': utc_now(), 'provider_calls': 0,
              'current_step': 'prerequisites', 'commands': {}, 'manual_confirmations': []}

    def save():
        temporary = output / '.macos-acceptance.json.tmp'
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        temporary.replace(output / 'macos-acceptance.json')

    save()
    try:
        accept(output, report, save)
    except (KeyboardInterrupt, EOFError):
        report['reason'] = '用户取消或终端输入结束。'
    except subprocess.TimeoutExpired:
        report['reason'] = f'{report["current_step"]} 超时。请查看对应日志。'
    except AcceptanceError as error:
        report['reason'] = str(error)
    except (OSError, ValueError, KeyError) as error:
        report['reason'] = f'{report["current_step"]} 出错（{type(error).__name__}）。请查看对应日志。'
    else:
        report.update(status='passed', current_step=None)
    report['finished_at'] = utc_now()
    save()
    if report['status'] != 'passed':
        print(f'验收未完成。{report["reason"]} 证据目录 {output}', file=sys.stderr)
        return 1
    print(f'macOS 本地预览验收通过。证据目录 {output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
