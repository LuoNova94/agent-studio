"""Project-scoped immutable content objects, published before SQLite references."""
import hashlib
import json
import os
import stat
import tempfile
import re
import sqlite3
import base64
from contextlib import closing
from types import SimpleNamespace

from .contracts import PlatformError, canonical, digest, text
from .paths import permitted
from .storage import now, uid


JSON_LIMIT = 16_384
OBJECT_LIMIT = 64_000_000
INDEX_FIELDS = ('operation_id', 'delivery_id', 'execution_id', 'hash')
REFERENCE_FIELDS = ('id', 'project_id', 'storage_ref', 'sha256', 'size_bytes', 'kind')


def invalid(message):
    raise PlatformError('ARTIFACT_INVALID', message)


class ArtifactStore:
    def __init__(self, store):
        self.store = store

    def references(self):
        return [{key: row[key] for key in REFERENCE_FIELDS}
                for row in self.store.db.execute('SELECT * FROM artifacts ORDER BY id')]

    def pins(self):
        entries = []
        directory = permitted(self.store.root, 'artifacts/backups')
        if not directory.exists():
            return entries
        for item in sorted(directory.iterdir()):
            path = permitted(self.store.root, item.relative_to(self.store.root).as_posix())
            if re.fullmatch('pending-[a-z0-9_]{8}', path.name) and path.is_file():
                continue  # Unpublished backup pin; no backup can depend on it yet.
            if re.fullmatch('[0-9a-f]{32}\\.json', path.name) is None or not path.is_file() or path.stat().st_size > OBJECT_LIMIT:
                invalid('备份证据保留记录无效')
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
                if (set(value) != {'version', 'references', 'hash'} or value['version'] != 1 or
                        not isinstance(value['references'], list) or value['hash'] != digest(value['references'])):
                    invalid('备份证据保留记录校验失败')
                for reference in value['references']:
                    self._check_reference(reference)
                    actual = self._path(reference['sha256'])
                    if actual.relative_to(self.store.root).as_posix() != reference['storage_ref']:
                        invalid('备份证据位置无效')
                    self._read(actual, reference['sha256'], reference['size_bytes'])
                entries.append({'path': path.relative_to(self.store.root).as_posix(), 'references': value['references']})
            except (KeyError, TypeError, ValueError):
                invalid('备份证据保留记录损坏')
        return entries

    def retained_references(self, pins):
        live = {reference['id']: reference for reference in self.references()}
        retained = {}
        for pin in pins:
            for reference in pin['references']:
                existing = live.get(reference['id'], retained.get(reference['id']))
                if existing is not None and canonical(existing) != canonical(reference):
                    invalid('备份与当前证据身份不一致')
                if reference['id'] not in live:
                    retained[reference['id']] = reference
        return [retained[key] for key in sorted(retained)]

    def migration_backups(self):
        entries = []
        directory = permitted(self.store.root, 'migration-backups')
        if not directory.exists():
            return entries
        for item in sorted(directory.iterdir()):
            path = permitted(self.store.root, item.relative_to(self.store.root).as_posix())
            if not path.is_file() or path.suffix != '.sqlite':
                invalid('受管迁移备份包含未知文件')
            try:
                with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                    db.row_factory = sqlite3.Row
                    if (db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or
                            db.execute('PRAGMA foreign_key_check').fetchone()):
                        invalid('迁移备份损坏，不能完整核对引用')
                    references = []
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='artifacts'").fetchone():
                        objects = ArtifactStore(SimpleNamespace(root=self.store.root, db=db))
                        objects.verify_business_references()
                        references = objects.references()
                        for reference in references:
                            objects.read(reference['project_id'], reference)
                    entries.append({'path': path.relative_to(self.store.root).as_posix(), 'references': references})
            except sqlite3.Error:
                invalid('迁移备份无法读取，停止清理')
        return entries

    def verify_business_references(self):
        """Reject missing metadata before any object can be classified as orphan."""
        projects = {row[0]: row[1] for row in self.store.db.execute(
            'SELECT r.id,t.project_id FROM runs r JOIN tasks t ON t.id=r.task_id')}
        def scan(project, value, depth=0):
            if depth > 100:
                invalid('证据引用嵌套超过核对上限')
            if isinstance(value, list):
                for item in value:
                    scan(project, item, depth + 1)
            elif isinstance(value, dict):
                if (set(value) == set(REFERENCE_FIELDS) and type(value.get('size_bytes')) is int
                        and all(isinstance(value[key], str) for key in REFERENCE_FIELDS if key != 'size_bytes')):
                    self.read(project, value)
                else:
                    for key, item in value.items():
                        if key == 'transcript' and isinstance(item, str):
                            item = self.unpack(project, item)
                        scan(project, item, depth + 1)

        queries = ('SELECT id,transcript FROM runs', 'SELECT run_id,payload,type FROM events',
                   'SELECT run_id,args FROM operations', 'SELECT run_id,result FROM operations WHERE result IS NOT NULL',
                   'SELECT run_id,data FROM checkpoints', 'SELECT run_id,args FROM deliveries',
                   'SELECT run_id,result FROM deliveries WHERE result IS NOT NULL')
        try:
            for query in queries:
                for row in self.store.db.execute(query):
                    if row[0] not in projects:
                        invalid('证据引用缺少所属项目')
                    value = self.unpack(projects[row[0]], row[1])
                    if len(row) > 2 and row[2] == 'verification.tested':
                        if not isinstance(value, dict):
                            invalid('复验报告引用格式无效')
                        for report in value.get('reports', []):
                            self.read(projects[row[0]], report['artifact'])
                    scan(projects[row[0]], value)
            for table, column in (('discussion_messages', 'content'), ('decision_records', 'data'), ('integration_queue_events', 'payload'),
                                  ('evaluation_requests', 'data'), ('evaluation_records', 'data'),
                                  ('experiences', 'data'), ('experience_events', 'payload')):
                if self.store.db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
                    for row in self.store.db.execute(f'SELECT project_id,{column} FROM {table} WHERE {column} IS NOT NULL'):
                        scan(row[0], self.unpack(row[0], row[1]))
            if self.store.db.execute("SELECT 1 FROM sqlite_master WHERE name='evaluation_requests'").fetchone():
                from .evaluation import EvaluationService
                from .storage import Store
                view = SimpleNamespace(root=self.store.root, db=self.store.db, artifacts=self)
                view.get = lambda table, key: Store.get(view, table, key)
                view.load_json = lambda run_id, content: Store.load_json(view, run_id, content)
                evaluations = EvaluationService(view)
                for item in self.store.db.execute('SELECT id,project_id FROM evaluation_requests'):
                    evaluations._load(item['project_id'], item['id'])
                if self.store.db.execute("SELECT 1 FROM sqlite_master WHERE name='experiences'").fetchone():
                    from .learning import LearningService
                    learning = LearningService(view)
                    for item in self.store.db.execute('SELECT id,project_id FROM experiences'):
                        learning._load(item['project_id'], item['id'])
        except (ValueError, TypeError, KeyError):
            invalid('业务证据引用损坏，停止清理')

    def protect_backup(self):
        """A conservative durable pin survives restoring an older SQLite file."""
        if not self.store.db.execute("SELECT 1 FROM sqlite_master WHERE name='artifacts'").fetchone():
            return
        references = self.references()
        if not references:
            return
        for reference in references:
            self.read(reference['project_id'], reference)
        path = permitted(self.store.root, 'artifacts/backups/' + uid() + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        content = canonical({'version': 1, 'references': references, 'hash': digest(references)}).encode()
        handle, temporary = tempfile.mkstemp(prefix='pending-', dir=path.parent)
        try:
            with os.fdopen(handle, 'wb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, path)
        finally:
            os.unlink(temporary)
        if os.name != 'nt':
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)

    def audit(self, *, cleanup=False):
        if type(cleanup) is not bool:
            invalid('清理选项必须明确为布尔值')
        with self.store.transaction():
            self.verify_business_references()
            protected = set()
            for reference in self.references():
                self.read(reference['project_id'], reference)
                protected.add(reference['storage_ref'])
            for pin in self.pins():
                protected.update(reference['storage_ref'] for reference in pin['references'])
            for backup in self.migration_backups():
                protected.update(reference['storage_ref'] for reference in backup['references'])
            objects = permitted(self.store.root, 'artifacts/objects')
            orphans, pending = [], []
            pins = permitted(self.store.root, 'artifacts/backups')
            if pins.exists():
                for item in sorted(pins.iterdir()):
                    path = permitted(self.store.root, item.relative_to(self.store.root).as_posix())
                    if re.fullmatch('pending-[a-z0-9_]{8}', path.name) and path.is_file():
                        pending.append(path.relative_to(self.store.root).as_posix())
            if objects.exists():
                for prefix in sorted(objects.iterdir()):
                    folder = permitted(self.store.root, prefix.relative_to(self.store.root).as_posix())
                    if re.fullmatch('[0-9a-f]{2}', folder.name) is None or not folder.is_dir():
                        invalid('证据目录包含未知条目，停止清理')
                    for item in sorted(folder.iterdir()):
                        path = permitted(self.store.root, item.relative_to(self.store.root).as_posix())
                        if not path.is_file():
                            invalid('证据目录包含非普通文件')
                        relative = path.relative_to(self.store.root).as_posix()
                        if re.fullmatch('pending-[a-z0-9_]{8}', path.name):
                            pending.append(relative)
                        elif re.fullmatch('[0-9a-f]{64}', path.name) and path.name.startswith(folder.name):
                            self._read(path, path.name, path.stat().st_size)
                            if relative not in protected:
                                orphans.append(relative)
                        else:
                            invalid('证据目录包含未知文件，停止清理')
            removed = []
            if cleanup:
                for relative in (*orphans, *pending):
                    path = permitted(self.store.root, relative)
                    if not path.resolve().is_relative_to(permitted(self.store.root, 'artifacts')):
                        invalid('清理目标逃逸证据目录')
                    path.unlink()  # Only individually checked managed files; never recursive.
                    removed.append(relative)
            return {'protected_objects': len(protected), 'orphans': orphans, 'pending': pending, 'removed': removed}

    def _check_reference(self, reference):
        if (not isinstance(reference, dict) or set(reference) != set(REFERENCE_FIELDS)
                or any(not isinstance(reference[key], str) for key in REFERENCE_FIELDS if key != 'size_bytes')
                or any(re.fullmatch('[0-9a-f]{32}', reference[key]) is None for key in ('id', 'project_id'))
                or type(reference['size_bytes']) is not int or not 0 <= reference['size_bytes'] <= OBJECT_LIMIT):
            invalid('证据对象引用字段无效')

    def _path(self, checksum):
        if not isinstance(checksum, str) or len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum):
            invalid('证据对象哈希无效')
        return permitted(self.store.root, 'artifacts/objects/' + checksum[:2] + '/' + checksum)

    def _read(self, path, checksum, size):
        try:
            if (type(size) is not int or not 0 <= size <= OBJECT_LIMIT or
                    not stat.S_ISREG(path.stat().st_mode) or path.stat().st_size != size):
                invalid('证据对象大小或文件类型不符')
            with path.open('rb') as stream:
                content = stream.read(size + 1)
            if len(content) != size or hashlib.sha256(content).hexdigest() != checksum:
                invalid('证据对象内容校验失败')
            return content
        except OSError:
            invalid('证据对象缺失或无法读取')

    def put(self, project_id, kind, content):
        if not self.store.db.in_transaction:
            raise PlatformError('TRANSACTION_REQUIRED', '证据引用必须与业务记录在同一事务提交')
        self.store.get('projects', project_id)
        kind = text(kind, 'artifact kind', 100)
        if not isinstance(content, bytes) or len(content) > OBJECT_LIMIT:
            invalid('证据对象必须是预算内的字节内容')
        checksum = hashlib.sha256(content).hexdigest()
        path = self._path(checksum)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            self._read(path, checksum, len(content))
        else:
            handle, temporary = tempfile.mkstemp(prefix='pending-', dir=path.parent)
            try:
                with os.fdopen(handle, 'wb') as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    # link publishes the completed inode atomically without replacing
                    # another content identity. NTFS and normal POSIX filesystems support it.
                    os.link(temporary, path)
                except FileExistsError:
                    self._read(self._path(checksum), checksum, len(content))
                if os.name != 'nt':
                    folder = os.open(path.parent, os.O_RDONLY)
                    try:
                        os.fsync(folder)
                    finally:
                        os.close(folder)
            finally:
                os.unlink(temporary)
        row = self.store.db.execute('SELECT * FROM artifacts WHERE project_id=? AND sha256=? AND kind=?',
                                    (project_id, checksum, kind)).fetchone()
        if row is None:
            self.store.db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',
                (uid(), project_id, path.relative_to(self.store.root).as_posix(), checksum, len(content), kind, now()))
            row = self.store.db.execute('SELECT * FROM artifacts WHERE project_id=? AND sha256=? AND kind=?',
                                        (project_id, checksum, kind)).fetchone()
        reference = {key: row[key] for key in REFERENCE_FIELDS}
        self.read(project_id, reference)
        return reference

    def read(self, project_id, reference):
        self._check_reference(reference)
        row = self.store.db.execute('SELECT * FROM artifacts WHERE id=? AND project_id=?',
                                    (reference['id'], project_id)).fetchone()
        if row is None:
            raise PlatformError('FORBIDDEN', '证据对象不属于当前项目或引用尚未提交')
        expected = {key: row[key] for key in REFERENCE_FIELDS}
        if canonical(expected) != canonical(reference):
            invalid('证据对象引用与持久元数据不同')
        path = self._path(reference['sha256'])
        if reference['storage_ref'] != path.relative_to(self.store.root).as_posix():
            invalid('证据对象位置与内容身份不同')
        return self._read(path, reference['sha256'], reference['size_bytes'])

    def read_page(self, project_id, artifact_id, offset, limit, *, encoding='utf-8'):
        if (type(offset) is not int or not 0 <= offset <= 100_000_000 or
                type(limit) is not int or not 1 <= limit <= 2000 or encoding not in {'utf-8', 'base64'}):
            invalid('证据分页或编码参数无效')
        artifact_id = text(artifact_id, 'artifact_id', 32)
        row = self.store.db.execute('SELECT * FROM artifacts WHERE id=? AND project_id=?', (artifact_id, project_id)).fetchone()
        if row is None:
            raise PlatformError('FORBIDDEN', '证据对象不存在或不属于当前项目')
        content = self.read(project_id, {key: row[key] for key in REFERENCE_FIELDS})
        try:
            value = content.decode('utf-8') if encoding == 'utf-8' else base64.b64encode(content).decode('ascii')
        except UnicodeError:
            raise PlatformError('ARTIFACT_ENCODING', '二进制附件请显式使用 base64 编码读取') from None
        end = min(offset + limit, len(value))
        return {'artifact_id': artifact_id, 'sha256': row['sha256'], 'kind': row['kind'], 'size_bytes': row['size_bytes'],
                'encoding': encoding, 'content_fragment': value[offset:end], 'offset': offset,
                'next_offset': end if end < len(value) else None, 'total_chars': len(value)}

    def pack(self, project_id, kind, value):
        content = canonical(value)
        if len(content.encode()) <= JSON_LIMIT:
            return content
        reference = self.put(project_id, kind, content.encode())
        index = {key: value[key] for key in INDEX_FIELDS if isinstance(value, dict) and key in value}
        return canonical({'_artifact_v1': reference, **index})

    def unpack(self, project_id, content):
        value = json.loads(content)
        if not isinstance(value, dict) or '_artifact_v1' not in value:
            return value  # Existing inline records remain valid and unchanged.
        if not set(value).issubset({'_artifact_v1', *INDEX_FIELDS}):
            invalid('证据对象编码字段无效')
        try:
            original = json.loads(self.read(project_id, value['_artifact_v1']).decode('utf-8'))
        except (UnicodeError, ValueError):
            invalid('证据对象 JSON 格式损坏')
        index = {key: original[key] for key in INDEX_FIELDS if isinstance(original, dict) and key in original}
        if canonical({key: item for key, item in value.items() if key != '_artifact_v1'}) != canonical(index):
            invalid('证据对象检索字段与原始证据不同')
        return original
