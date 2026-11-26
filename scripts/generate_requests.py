"""Generate protocol types, JSON Schema and sandbox-compatible Preload validation."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent_platform.request_schema import DOCUMENT


def validate_schema(schema):
    if '$ref' in schema:
        assert set(schema) == {'$ref'} and schema['$ref'].split('/')[-1] in DOCUMENT['$defs']
        return
    if 'oneOf' in schema:
        assert set(schema) == {'oneOf'} and schema['oneOf']
        for item in schema['oneOf']:
            validate_schema(item)
        return
    vocabulary = {
        'object': {'type', 'properties', 'required', 'additionalProperties', 'maxProperties', 'propertyNames'},
        'array': {'type', 'items', 'minItems', 'maxItems'},
        'string': {'type', 'minLength', 'maxLength', 'pattern', 'enum'},
        'integer': {'type', 'minimum', 'maximum'}, 'number': {'type', 'minimum', 'maximum'},
        'boolean': {'type', 'const'}, 'null': {'type'},
    }
    assert schema['type'] in vocabulary and set(schema) <= vocabulary[schema['type']], 'Unsupported validation vocabulary'
    if schema['type'] == 'object':
        assert set(schema['required']) <= schema['properties'].keys()
        if schema['additionalProperties'] is not False:
            assert schema['properties'] == {} and schema['required'] == []
            validate_schema(schema['additionalProperties'])
        if 'propertyNames' in schema:
            validate_schema(schema['propertyNames'])
        for item in schema['properties'].values():
            validate_schema(item)
    if schema['type'] == 'array':
        validate_schema(schema['items'])


def ts(schema):
    if '$ref' in schema:
        return schema['$ref'].split('/')[-1]
    if 'oneOf' in schema:
        return '(' + ' | '.join(ts(item) for item in schema['oneOf']) + ')'
    if 'enum' in schema:
        return ' | '.join(json.dumps(item) for item in schema['enum'])
    if 'const' in schema:
        return json.dumps(schema['const'])
    kind = schema['type']
    if kind == 'object':
        if schema['additionalProperties'] is not False:
            return '{ [key: string]: ' + ts(schema['additionalProperties']) + ' }'
        if not schema['properties']:
            return 'Record<string, never>'
        return '{ ' + '; '.join(json.dumps(key) + ('' if key in schema['required'] else '?') + ': ' + ts(value)
                                for key, value in schema['properties'].items()) + ' }'
    if kind == 'array':
        return 'Array<' + ts(schema['items']) + '>'
    return {'string': 'string', 'integer': 'number', 'number': 'number', 'boolean': 'boolean', 'null': 'null'}[kind]


def generated():
    for schema in [*DOCUMENT['$defs'].values(), *DOCUMENT['x-messages'].values(),
                   *(schema for group in ('x-requests', 'x-responses', 'x-envelopes') for surface in DOCUMENT[group].values() for schema in surface.values())]:
        validate_schema(schema)
    document = json.dumps(DOCUMENT, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    checksum = hashlib.sha256(document.encode()).hexdigest()
    types = '\n'.join('export type ' + name + ' = ' + ts(value) for name, value in DOCUMENT['$defs'].items())
    for group, suffix in [('x-requests', 'Requests'), ('x-responses', 'Responses')]:
        for surface, prefix in [('ipc', 'Ipc'), ('gateway', 'Gateway'), ('delivery', 'Delivery')]:
            types += '\nexport interface ' + prefix + suffix + ' {\n' + '\n'.join('  ' + json.dumps(key) + ': ' + ts(value)
                        for key, value in DOCUMENT[group][surface].items()) + '\n}'
    types += '\nexport interface ProtocolMessages {\n' + '\n'.join('  ' + json.dumps(key) + ': ' + ts(value)
                    for key, value in DOCUMENT['x-messages'].items()) + '\n}\n'
    types += '\nexport type DeliveryAction = keyof DeliveryRequests\n'
    types += '\nexport type Result<T> = { ok: true; value: T } | { ok: false; error: ErrorInfo }\nexport interface StudioApi {\n'
    for group, methods in DOCUMENT['x-api'].items():
        types += '  ' + group + ': {\n'
        for method, (channel, arguments) in methods.items():
            assert channel in DOCUMENT['x-requests']['ipc']
            if channel == 'delivery:command':
                types += '    command<A extends DeliveryAction>(id: string, action: A, params: DeliveryRequests[A]): Promise<Result<DeliveryResponses[A]>>\n'
            else:
                params = ', '.join(name + ': IpcRequests[' + json.dumps(channel) + '][' + json.dumps(name.rstrip('?')) + ']' for name in arguments)
                types += '    ' + method + '(' + params + '): Promise<Result<IpcResponses[' + json.dumps(channel) + ']>>\n'
        types += '  }\n'
    types += '}\n'
    runtime = (ROOT / 'scripts/request_validator.ts.in').read_text(encoding='utf-8')
    runtime = runtime.replace('__TYPES__', types).replace('__DOCUMENT__', document).replace('__HASH__', checksum)
    preload = ROOT / 'apps/desktop/electron/preload.cts'
    before, after = preload.read_text(encoding='utf-8').split('// BEGIN GENERATED REQUEST CONTRACT\n')
    _, after = after.split('// END GENERATED REQUEST CONTRACT\n')
    inline = runtime.replace('export ', '')
    return {
        ROOT / 'apps/desktop/electron/requests.cts': runtime,
        ROOT / 'apps/desktop/shared/requests.ts': '// Generated request types. Contract SHA-256: ' + checksum + '\n' + types,
        ROOT / 'agent_platform/request-schema.json': json.dumps(DOCUMENT, ensure_ascii=False, indent=2) + '\n',
        preload: before + '// BEGIN GENERATED REQUEST CONTRACT\n' + inline + '// END GENERATED REQUEST CONTRACT\n' + after,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    changed = []
    for path, content in generated().items():
        expected = content.encode('utf-8')
        if not path.exists() or path.read_bytes().replace(b'\r\n', b'\n') != expected:
            changed.append(path.relative_to(ROOT).as_posix())
            if not args.check:
                path.write_bytes(expected)
    if args.check and changed:
        print('Request contract outputs are stale; run npm run generate:requests. Files: ' + ', '.join(changed))
        return 1
    print('Request contracts ' + ('verified.' if args.check else 'generated.'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
