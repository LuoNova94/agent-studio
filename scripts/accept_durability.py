"""External process-kill acceptance for SQLite transactions, WAL and migration.

Only new disposable fixtures are created. This is not a physical power-cut test.
"""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import platform
from queue import Queue
import sqlite3
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_platform.cli import fixture
from agent_platform.contracts import ARCHITECT, BACKEND_EXAMPLE, canonical, digest
from agent_platform.models import ScriptedAdapter
from agent_platform.runtime import Harness
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import MIGRATION_12, SCHEMA, Store


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def settings(db):
    return {name: db.execute('PRAGMA ' + name).fetchone()[0]
            for name in ('journal_mode', 'synchronous', 'fullfsync', 'foreign_keys', 'busy_timeout')}


def park(frame):
    print(json.dumps(frame), flush=True)
    threading.Event().wait()  # remain live until the parent forcibly kills us


def worker(directory, mode):
    ids = json.loads((directory / 'ids.json').read_text(encoding='utf-8'))
    if mode == 'migration':
        original = Store._script

        def script(store, source):
            original(store, source)
            if source == MIGRATION_12:
                park({'stage': 'migration-ddl-uncommitted', 'transaction_open': store.db.in_transaction})

        Store._script = script
        Store(directory / 'state')
        raise RuntimeError('Migration fault point was not reached')
    store = Store(directory / 'state')
    store.db.execute('PRAGMA wal_autocheckpoint=0')
    store.db.execute('PRAGMA cache_size=8')
    with store.transaction():
        store.db.execute("UPDATE runs SET state='running' WHERE id=?", (ids['run_id'],))
        store.transition(ids['task_id'], 'running', 'durability acceptance atomic group')
        for index in range(32):
            store.message(ids['project_id'], ids['conversation_id'], 'user',
                          'durability-fixture:' + str(index) + ':' + 'x' * 8192)
        store.event(ids['run_id'], 'durability.fixture', {'mode': mode})
        store.remember('durability-atomic', {'mode': mode}, 'accepted')
        store.checkpoint(ids['run_id'])
        if mode == 'before-commit':
            park({'stage': mode, 'transaction_open': store.db.in_transaction, 'settings': settings(store.db)})
    checkpoint = list(store.db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()) if mode == 'pinned-reader' else None
    park({'stage': mode, 'transaction_open': store.db.in_transaction, 'settings': settings(store.db), 'checkpoint': checkpoint})


def seed(directory, mode):
    directory.mkdir()
    repo = directory / 'repo'
    fixture(repo)
    state = directory / 'state'
    if mode == 'migration':
        state.mkdir()
        with closing(sqlite3.connect(state / 'state.sqlite')) as db:
            db.executescript(SCHEMA)
            db.execute('INSERT INTO schema_migrations VALUES(1,?)', (digest(SCHEMA),))
            db.execute('INSERT INTO projects VALUES(?,?,?)', ('legacy-project', str(repo), 'legacy-time'))
            db.execute("INSERT INTO agents VALUES('legacy-architect','legacy-project','architect',1)")
            db.execute("INSERT INTO profiles VALUES('legacy-architect',1,?)", (canonical(ARCHITECT),))
            db.commit()
        ids = {'project_id': 'legacy-project', 'architect_id': 'legacy-architect'}
    else:
        with closing(Store(state)) as store:
            project = store.project(repo)
            agent = store.create_agent(project, BACKEND_EXAMPLE, 'create-engineer')
            harness = Harness(store)
            task = harness.create_task(project, agent, 'Fix add after interrupted transaction',
                                       [sys.executable, '-B', '-m', 'unittest'], 'create-task', ['calculator.py'])
            run = harness.start(task, 'fake')
            conversation = store.db.execute('SELECT id FROM conversations WHERE agent_id=?', (agent,)).fetchone()[0]
            ids = {'project_id': project, 'agent_id': agent, 'task_id': task, 'run_id': run, 'conversation_id': conversation,
                   'baseline_counts': counts(store.db), 'source_hash': digest((repo / 'calculator.py').read_bytes().hex())}
    (directory / 'ids.json').write_text(json.dumps(ids, indent=2) + '\n', encoding='utf-8')
    return ids


def counts(db):
    return {table: db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
            for table in ('tasks', 'task_events', 'messages', 'events', 'checkpoints', 'receipts')}


def kill_at_marker(directory, mode):
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'LANG', 'LC_ALL'}}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    argv = [sys.executable, '-B', str(Path(__file__).resolve()), '--directory', str(directory), '--worker', mode]
    with (directory / 'worker.stderr').open('w', encoding='utf-8') as error:
        child = subprocess.Popen(argv, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=error, text=True, encoding='utf-8')
        line = Queue(maxsize=1)
        reader = threading.Thread(target=lambda: line.put(child.stdout.readline()), daemon=True)
        reader.start()
        try:
            ready = line.get(timeout=25)
            require(bool(ready), 'Worker exited before fault point; inspect worker.stderr')
            frame = json.loads(ready)
            require(child.poll() is None, 'Worker must be confirmed live at its fault point')
            child.kill()
            child.wait(timeout=10)
            require(child.returncode != 0, 'Worker was not externally terminated')
            frame.update(pid=child.pid, exit_code=child.returncode, externally_killed=True, argv=argv)
            (directory / 'termination.json').write_text(json.dumps(frame, indent=2) + '\n', encoding='utf-8')
            return frame
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
            child.stdout.close()
            reader.join(timeout=1)


def verify_case(directory, mode):
    ids = seed(directory, mode)
    pinned = None
    if mode == 'pinned-reader':
        pinned = sqlite3.connect(directory / 'state/state.sqlite', isolation_level=None)
        pinned.execute('BEGIN')
        require(pinned.execute('SELECT count(*) FROM messages').fetchone()[0] == ids['baseline_counts']['messages'], 'Reader baseline mismatch')
    try:
        termination = kill_at_marker(directory, mode)
        require((directory / 'state/state.sqlite-wal').is_file(), 'No WAL remained at the crash point')
        wal_hash = hashlib.sha256((directory / 'state/state.sqlite-wal').read_bytes()).hexdigest()
        if pinned is not None:
            result = termination['checkpoint']
            require(result[1] > result[2] >= 0, 'Reader did not prevent a complete checkpoint')
            require(pinned.execute('SELECT count(*) FROM messages').fetchone()[0] == ids['baseline_counts']['messages'], 'Old reader saw a partial/new transaction')
        with closing(sqlite3.connect(directory / 'state/state.sqlite')) as db:
            require(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'SQLite integrity failed')
            require(db.execute('PRAGMA foreign_key_check').fetchall() == [], 'Orphan foreign key after crash')
            if mode == 'migration':
                require(db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0] == 1, 'Partial migration version survived')
                require('applied_at' not in [row[1] for row in db.execute('PRAGMA table_info(schema_migrations)')], 'Uncommitted timestamp column survived')
                require(db.execute("SELECT 1 FROM sqlite_master WHERE name='project_tool_policies'").fetchone() is None, 'Partial migration DDL survived')
                require(db.execute('SELECT count(*) FROM profiles').fetchone()[0] == 1, 'Legacy identity changed')
            elif mode == 'before-commit':
                require(counts(db) == ids['baseline_counts'], 'Uncommitted related records survived')
                require(db.execute('SELECT state FROM runs').fetchone()[0] == 'created', 'Uncommitted Run state survived')
            else:
                after = counts(db)
                expected = dict(ids['baseline_counts'])
                for table, extra in {'task_events': 1, 'messages': 32, 'events': 3, 'checkpoints': 1, 'receipts': 1}.items():
                    expected[table] += extra
                require(after == expected, 'Committed group was partially lost/duplicated')
                require(db.execute("SELECT result FROM receipts WHERE request_id='durability-atomic'").fetchone()[0] == 'accepted', 'Committed receipt lost')
        if pinned is not None:
            pinned.close()
            pinned = None
        with closing(Store(directory / 'state')) as store:
            effective = settings(store.db)
            require(effective == {'journal_mode': 'wal', 'synchronous': 2, 'fullfsync': 1, 'foreign_keys': 1, 'busy_timeout': 5000}, 'Durability settings changed')
            if mode == 'migration':
                require(store.db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0] == 15, 'Migration retry did not finish')
                times = store.db.execute('SELECT version,applied_at FROM schema_migrations ORDER BY version').fetchall()
                require(times[0]['applied_at'] is None and all(row['applied_at'] for row in times[1:]), 'Migration times lost or fabricated')
                require(store.db.execute("SELECT count(*) FROM agents WHERE kind='architect'").fetchone()[0] == 1, 'Architect duplicated')
                backups = list((store.root / 'migration-backups').glob('*.sqlite'))
                require(backups, 'Missing pre-upgrade consistent backup')
                with closing(sqlite3.connect(backups[0])) as backup:
                    require(backup.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'Migration backup corrupt')
                    require(backup.execute('SELECT max(version) FROM schema_migrations').fetchone()[0] == 1, 'Backup is not the pre-upgrade state')
            else:
                harness = Harness(store)
                status = harness.execute(ids['run_id'], ScriptedAdapter())
                require(status['run_state'] == 'completed' and status['task_state'] == 'verifying', 'Original Run did not recover')
                require(store.db.execute("SELECT count(*) FROM operations WHERE name='file_patch'").fetchone()[0] == 1, 'Duplicate patch')
                require(digest((directory / 'repo/calculator.py').read_bytes().hex()) == ids['source_hash'], 'Original source changed')
                SnapshotService(store).create(directory / 'snapshot')
                SnapshotService.verify(directory / 'snapshot')
        if mode != 'migration':
            SnapshotService.restore(directory / 'snapshot', directory / 'restored')
            with closing(Store(directory / 'restored')) as restored:
                require(Harness(restored).status(ids['run_id'])['task_state'] == 'verifying', 'Restored task differs')
                require(restored.db.execute('PRAGMA foreign_key_check').fetchall() == [], 'Restored foreign key failure')
        return {'ok': True, 'ids': ids, 'termination': termination, 'remaining_wal_sha256': wal_hash,
                'settings_after_reopen': effective, 'original_run_completed': mode != 'migration',
                'snapshot_verified_and_restored': mode != 'migration'}
    finally:
        if pinned is not None:
            pinned.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--worker', choices=('before-commit', 'after-commit', 'pinned-reader', 'migration'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    directory = args.directory.resolve()
    if args.worker:
        worker(directory, args.worker)
        return
    directory.mkdir(parents=True, exist_ok=False)
    summary = {'platform': platform.platform(), 'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
               'provider_calls': 0, 'physical_power_loss_tested': False, 'cases': {}}
    try:
        for mode in ('before-commit', 'after-commit', 'pinned-reader', 'migration'):
            summary['cases'][mode] = verify_case(directory / mode, mode)
            print(mode + ': passed', flush=True)
    finally:
        (directory / 'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(json.dumps({'ok': True, 'cases': len(summary['cases']), 'evidence': str(directory / 'summary.json')}))


if __name__ == '__main__':
    main()
