"""Recover checkpoint state from the append-only journal, never by replaying effects."""

import json

from .contracts import PlatformError, digest


FIXED_FIELDS = ('id', 'task_id', 'workspace', 'base_head', 'profile_version',
                'adapter', 'max_steps', 'max_seconds', 'created_at')
CHECKED_FIELDS = (*FIXED_FIELDS, 'transcript', 'expected_manifest', 'steps')


def _state(store, event, fields):
    payload = store.load_json(event['run_id'], event['payload'])
    data = payload['data']
    if (payload['schema_version'] != 1 or set(data) != fields or
            data['id'] != event['run_id'] or digest(data) != payload['hash']):
        raise ValueError('state journal hash/schema')
    # Parse durable references now; malformed JSON cannot become a fresh checkpoint.
    if not isinstance(store.load_json(event['run_id'], data['transcript']), list) or not isinstance(json.loads(data['expected_manifest']), dict):
        raise ValueError('state references')
    return payload


def _verify_operation_references(store, run_id):
    operations = {row['id']: row for row in store.db.execute('SELECT * FROM operations WHERE run_id=?', (run_id,))}
    try:
        for event in store.db.execute(
                "SELECT type,payload FROM events WHERE run_id=? AND type IN ('tool.requested','tool.completed') ORDER BY sequence",
                (run_id,)):
            payload = store.load_json(run_id, event['payload'])
            operation = operations[payload['operation_id']]
            if event['type'] == 'tool.requested':
                checksum = digest({'name': operation['name'], 'args': json.loads(operation['args'])})
                if operation['name'] != payload['name'] or checksum != operation['args_hash']:
                    raise ValueError('operation identity')
                for field, actual in (('call_id', operation['call_id']), ('args_hash', checksum),
                                      ('pre_manifest_hash', digest(json.loads(operation['pre_manifest'])))):
                    if field in payload and payload[field] != actual:
                        raise ValueError('operation request reference')
            elif (operation['status'] != payload['status'] or
                  store.load_json(run_id, operation['result']) != payload['result']):
                raise ValueError('operation result reference')
    except (KeyError, TypeError, ValueError):
        raise PlatformError('CHECKPOINT_CORRUPT', '检查点引用的工具记录缺失或与审计日志不一致') from None


def verify_checkpoint(store, run_id):
    live = dict(store.get('runs', run_id))
    checkpoints = store.db.execute(
        'SELECT * FROM checkpoints WHERE run_id=? ORDER BY sequence DESC', (run_id,)).fetchall()
    skipped = []
    anchor = None
    for checkpoint in checkpoints:
        try:
            saved = store.load_json(run_id, checkpoint['data'])
            if (set(saved) != set(live) or saved['id'] != run_id or digest(saved) != checkpoint['hash']):
                raise ValueError('checkpoint hash/schema')
            water = store.db.execute('SELECT * FROM events WHERE run_id=? AND sequence=?',
                                     (run_id, checkpoint['event_sequence'])).fetchone()
            metadata = store.load_json(run_id, water['payload'])
            if water['type'] != 'checkpoint.created' or metadata['sequence'] != checkpoint['sequence']:
                raise ValueError('checkpoint watermark')
            previous = None
            if metadata.get('state_event_sequence') is not None:
                previous = store.db.execute('SELECT * FROM events WHERE run_id=? AND sequence=?',
                                            (run_id, metadata['state_event_sequence'])).fetchone()
                state = _state(store, previous, set(live))
                if (previous['type'] != 'run.state.saved' or previous['sequence'] + 1 != water['sequence'] or
                        state['data'] != saved or digest(state) != metadata['state_hash']):
                    raise ValueError('checkpoint journal reference')
            anchor = checkpoint
            break
        except (KeyError, TypeError, ValueError):
            skipped.append(checkpoint['sequence'])
    if anchor is None:
        raise PlatformError('CHECKPOINT_CORRUPT', '找不到有效检查点；保留原记录并停止自动恢复')

    replayed = 0
    cursor = anchor['event_sequence']
    pending = None
    relocation = None
    try:
        for event in store.db.execute('SELECT * FROM events WHERE run_id=? AND sequence>? ORDER BY sequence',
                                      (run_id, cursor)):
            if event['sequence'] != cursor + 1:
                raise ValueError('event sequence gap')
            cursor = event['sequence']
            if event['type'] == 'run.state.saved':
                state = _state(store, event, set(live))
                if (pending is not None or
                        state['previous_sequence'] != (previous['sequence'] if previous else None) or
                        state['previous_hash'] != (digest(store.load_json(run_id, previous['payload'])) if previous else None)):
                    raise ValueError('journal chain')
                next_state = state['data']
                if (any(saved[key] != next_state[key] for key in FIXED_FIELDS if key != 'workspace') or
                        next_state['workspace'] != (relocation or saved['workspace']) or
                        any(next_state[key] < saved[key] for key in ('steps', 'elapsed', 'epoch'))):
                    raise ValueError('state identity/counter regression')
                saved = next_state
                previous = event
                pending = event
                relocation = None
                replayed += 1
            elif event['type'] == 'checkpoint.created':
                metadata = store.load_json(run_id, event['payload'])
                if (pending is None or metadata['state_event_sequence'] != pending['sequence'] or
                        event['sequence'] != pending['sequence'] + 1 or
                        metadata['state_hash'] != digest(store.load_json(run_id, pending['payload']))):
                    raise ValueError('replayed checkpoint reference')
                pending = None
            elif pending is not None:
                raise ValueError('incomplete state transaction')
            elif event['type'] == 'workspace.relocated':
                metadata = store.load_json(run_id, event['payload'])
                if relocation is not None or metadata['from'] != saved['workspace'] or not metadata['to']:
                    raise ValueError('workspace relocation reference')
                relocation = metadata['to']
        if pending is not None or relocation is not None:
            raise ValueError('incomplete state transaction')
    except (KeyError, TypeError, ValueError):
        raise PlatformError('CHECKPOINT_CORRUPT', '检查点后的状态日志损坏或引用缺失；停止自动恢复') from None
    if (any(saved[key] != live[key] for key in CHECKED_FIELDS) or
            live['elapsed'] < saved['elapsed'] or live['epoch'] < saved['epoch']):
        raise PlatformError('CHECKPOINT_CORRUPT', '运行状态与检查点不一致；停止自动恢复')
    _verify_operation_references(store, run_id)
    if replayed:
        def record():
            store.event(run_id, 'checkpoint.recovered', {
                'anchor_sequence': anchor['sequence'], 'skipped_sequences': skipped,
                'replayed_states': replayed, 'through_event_sequence': cursor, 'state_hash': digest(saved)})
        if store.db.in_transaction:
            record()
        else:
            with store.transaction():
                record()
