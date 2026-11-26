"""Reproducible, credential-free P2 recovery evidence in a new disposable directory."""

import argparse
import json
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_platform.contracts import digest
from agent_platform.storage import Store


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    args = parser.parse_args()
    destination = args.directory.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    command_log = []

    def cli(state, *command, expected=0):
        argv = [sys.executable, '-B', '-m', 'agent_platform', '--state', str(state), *map(str, command)]
        result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=60)
        command_log.append({'argv': argv, 'exit_code': result.returncode,
                            'stdout': result.stdout, 'stderr': result.stderr})
        (destination / 'commands.json').write_text(json.dumps(command_log, ensure_ascii=False, indent=2), encoding='utf-8')
        require(result.returncode == expected, f'{command[0]}: expected {expected}, got {result.returncode}: {result.stderr}')
        return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]

    cases = {}
    candidate_text = []
    for name, fault in (('control', None), ('checkpoint-fallback', 'after_patch'), ('unknown-test', 'after_test')):
        case = destination / name
        state, repo = case / 'state', case / 'repo'
        extra = ['--crash', fault] if fault else []
        output = cli(state, 'demo', '--directory', repo, *extra, expected=86 if fault else 0)
        run = output[0]['run_id']
        if fault == 'after_patch':
            store = Store(state)
            try:
                with store.transaction():
                    trigger = store.db.execute("SELECT sql FROM sqlite_master WHERE name='immutable_checkpoints_update'").fetchone()[0]
                    store.db.execute('DROP TRIGGER immutable_checkpoints_update')
                    store.db.execute("UPDATE checkpoints SET hash='injected-storage-corruption' WHERE run_id=? AND sequence=(SELECT max(sequence) FROM checkpoints WHERE run_id=?)", (run, run))
                    store.db.execute(trigger)
            finally:
                store.close()
            cli(state, 'resume', '--run', run)
        elif fault == 'after_test':
            cli(state, 'resume', '--run', run, expected=2)
            view = cli(state, 'recovery-inspect', '--run', run)[0]
            operation = view['operations'][0]['operation_id']
            resolve = ('test-resolve', '--run', run, '--operation', operation,
                       '--expected-workspace-hash', view['workspace_hash'], '--confirm-processes-stopped',
                       '--reason', '专用 fixture 在测试进程树退出后注入崩溃，核对命令进程已终止',
                       '--request-id', 'fixture-resolution')
            first = cli(state, *resolve)[0]
            require(cli(state, *resolve)[0] == first, 'resolution is not idempotent')
            require(first['result']['outcome'] == 'unknown' and first['result']['exit_code'] is None,
                    'resolution fabricated a test outcome')
            cli(state, 'resume', '--run', run)
        status = cli(state, 'status', '--run', run)[0]
        require(status['run_state'] == 'completed' and status['task_state'] == 'verifying', 'candidate did not finish')
        source = (repo / 'calculator.py').read_text(encoding='utf-8')
        require('return a - b' in source, 'original source changed')
        candidate = (Path(status['workspace']) / 'calculator.py').read_text(encoding='utf-8')
        candidate_text.append(candidate)
        store = Store(state)
        try:
            writes = store.db.execute("SELECT * FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchall()
            require(len(writes) == 1, 'duplicate patch effect')
            events = [dict(row) for row in store.db.execute('SELECT * FROM events WHERE run_id=? ORDER BY sequence', (run,))]
            recovery = [json.loads(event['payload']) for event in events if event['type'] == 'checkpoint.recovered']
            if fault == 'after_patch':
                require(recovery and json.loads(writes[0]['result'])['reconciled'], 'fallback did not reconcile the patch')
                require(store.db.execute("SELECT 1 FROM checkpoints WHERE hash='injected-storage-corruption'").fetchone(),
                        'corrupt evidence was overwritten')
            if fault == 'after_test':
                require(sum(event['type'] == 'tool.test.resolved' for event in events) == 1, 'duplicate resolution')
            (case / 'events.json').write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding='utf-8')
            cases[name] = {'status': status, 'candidate_hash': digest(candidate), 'source_hash': digest(source),
                           'patch_operations': len(writes), 'checkpoint_recovery': recovery,
                           'steps': store.get('runs', run)['steps']}
        finally:
            store.close()
        print(name + ': passed', flush=True)

    require(len(set(candidate_text)) == 1, 'control and interrupted cases produced different fixture fixes')
    snapshot = destination / 'snapshot'
    state = destination / 'checkpoint-fallback' / 'state'
    cli(state, 'snapshot-create', '--target', snapshot)
    cli(state, 'snapshot-verify', '--snapshot', snapshot)
    restored = destination / 'restored'
    cli(state, 'snapshot-restore', '--snapshot', snapshot, '--target', restored)
    run = cases['checkpoint-fallback']['status']['run_id']
    status = cli(restored, 'status', '--run', run)[0]
    require(status['run_state'] == 'completed' and Path(status['workspace']).is_relative_to(restored), 'snapshot restore failed')
    summary = {'provider': 'fake', 'real_model_calls': 0, 'python': platform.python_version(),
               'platform': platform.platform(), 'cases': cases, 'snapshot_restored': True,
               'scope': 'P2 recovery subset; commit/integration and full product remain incomplete'}
    (destination / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print('evidence: ' + str(destination / 'summary.json'), flush=True)


if __name__ == '__main__':
    main()
