"""Bounded validation of the supported, generated JSON Schema vocabulary."""
import math
import re

from .contracts import PlatformError
from .request_schema import DOCUMENT


def matches(schema, value, depth=0):
    if depth > 32:
        return False
    if "$ref" in schema:
        return matches(DOCUMENT["$defs"][schema["$ref"].split('/')[-1]], value, depth + 1)
    if "oneOf" in schema:
        return sum(matches(item, value, depth + 1) for item in schema["oneOf"]) == 1
    kind = schema["type"]
    if kind == 'object':
        if type(value) is not dict or len(value) > schema.get('maxProperties', 9007199254740991) or not set(schema['required']).issubset(value):
            return False
        for key, item in value.items():
            if 'propertyNames' in schema and not matches(schema['propertyNames'], key, depth + 1):
                return False
            field = schema['properties'].get(key, schema['additionalProperties'])
            if field is False or not matches(field, item, depth + 1):
                return False
        return True
    if kind == 'array':
        return (type(value) is list and schema['minItems'] <= len(value) <= schema['maxItems'] and
                all(matches(schema['items'], item, depth + 1) for item in value))
    if kind == 'string':
        return (isinstance(value, str) and schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', 1000000) and
                not any(0xD800 <= ord(char) <= 0xDFFF for char in value) and
                ('pattern' not in schema or re.fullmatch(schema['pattern'], value) is not None) and
                ('enum' not in schema or value in schema['enum']))
    if kind in {'integer', 'number'}:
        return (type(value) in {int, float} and schema['minimum'] <= value <= schema['maximum'] and
                math.isfinite(value) and (kind != 'integer' or value % 1 == 0))
    if kind == 'boolean':
        return type(value) is bool and ('const' not in schema or value is schema['const'])
    if kind == 'null':
        return value is None
    raise ValueError('Unsupported request schema type')


def normalized(schema, value):
    if '$ref' in schema:
        return normalized(DOCUMENT['$defs'][schema['$ref'].split('/')[-1]], value)
    if 'oneOf' in schema:
        return normalized(next(item for item in schema['oneOf'] if matches(item, value)), value)
    if schema['type'] == 'integer':
        return int(value)  # JSON 1.0 and JavaScript 1 have the same integer meaning.
    if schema['type'] == 'object':
        return {key: normalized(schema['properties'].get(key, schema['additionalProperties']), item) for key, item in value.items()}
    if schema['type'] == 'array':
        return [normalized(schema['items'], item) for item in value]
    return value


def validate_request(surface, method, value):
    definitions = DOCUMENT['x-requests'][surface]
    if not isinstance(method, str) or method not in definitions:
        raise PlatformError('UNKNOWN_COMMAND', '未开放此应用命令')
    if not matches(definitions[method], value):
        # Never interpolate invalid values: these may include credentials.
        raise PlatformError('VALIDATION_ERROR', '请求字段、类型或范围无效')
    return normalized(definitions[method], value)


def bound_values(value, path):
    if value is None:
        return []
    if path.startswith('[]'):
        return [item for part in value for item in bound_values(part, path[3:])]
    name, _, rest = path.partition('.')
    if name.endswith('[]'):
        return [item for part in value[name[:-2]] for item in bound_values(part, rest)]
    child = value[name]
    return bound_values(child, rest) if rest else [child]


def validate_response(surface, method, value, request=None):
    schemas = DOCUMENT['x-responses'][surface]
    if method not in schemas or not matches(schemas[method], value):
        raise PlatformError('PROTOCOL_ERROR', '本地服务返回的数据不符合契约，原任务与记录已保留')
    if request is not None:
        for path, key in DOCUMENT['x-bindings'][surface].get(method, {}).items():
            expected = request.get(key)
            if isinstance(expected, str):
                expected = expected.strip()
            bind_null = path in DOCUMENT.get('x-null-bindings', {}).get(surface, {}).get(method, [])
            if (expected is not None or bind_null) and any(item != expected for item in bound_values(value, path)):
                raise PlatformError('PROTOCOL_ERROR', '本地响应不属于当前请求，原任务与记录已保留')
    return value


def validate_message(kind, value):
    if kind not in DOCUMENT['x-messages'] or not matches(DOCUMENT['x-messages'][kind], value):
        raise PlatformError('PROTOCOL_ERROR', '本地进程消息不符合契约')
    return normalized(DOCUMENT['x-messages'][kind], value)
