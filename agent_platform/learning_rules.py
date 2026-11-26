"""Small, explicit applicability rules; no semantic guessing or permission grants."""
import re

from .contracts import PlatformError, text
from .paths import permitted


def strings(value, name, minimum=0, maximum=20, limit=200):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise PlatformError('VALIDATION_ERROR', name + ' 的数量无效')
    return sorted({text(text(item,name,limit).casefold(),name,limit) for item in value})


def validate_data(root, value):
    if not isinstance(value, dict) or set(value) != {'title','kind','pattern','advice','scope'}:
        raise PlatformError('VALIDATION_ERROR', '经验字段无效')
    if not isinstance(value['kind'],str) or value['kind'] not in {'success','defect'}:
        raise PlatformError('VALIDATION_ERROR', '经验类别无效')
    scope = value['scope']
    if not isinstance(scope, dict) or set(scope) != {'direction','extensions','paths','include_terms','exclude_terms','version_markers'}:
        raise PlatformError('VALIDATION_ERROR', '经验适用条件字段无效')
    extensions = strings(scope['extensions'], 'extensions', 1, 20, 20)
    if any(re.fullmatch(r'\.[a-z0-9]{1,12}', item) is None for item in extensions):
        raise PlatformError('VALIDATION_ERROR', '文件类型需要 .py 等明确后缀')
    if not isinstance(scope['paths'], list) or not 1 <= len(scope['paths']) <= 30:
        raise PlatformError('VALIDATION_ERROR', '需要 1–30 个明确文件或目录范围')
    paths = sorted({permitted(root, item).relative_to(root.resolve()).as_posix() for item in scope['paths']})
    markers = scope['version_markers']
    if not isinstance(markers, list) or len(markers) > 10:
        raise PlatformError('VALIDATION_ERROR', '版本标记最多 10 项')
    versions = []
    for item in markers:
        if (not isinstance(item, dict) or set(item) != {'path','sha256'} or
                not isinstance(item['sha256'], str) or re.fullmatch('[0-9a-f]{64}', item['sha256']) is None):
            raise PlatformError('VALIDATION_ERROR', '版本标记需要准确路径和 SHA-256')
        versions.append({'path': permitted(root, item['path']).relative_to(root.resolve()).as_posix(), 'sha256': item['sha256']})
    if len({item['path'] for item in versions}) != len(versions):
        raise PlatformError('VALIDATION_ERROR', '版本标记路径不能重复')
    return {'title': text(value['title'], 'title', 100), 'kind': value['kind'],
        'pattern': text(value['pattern'], 'pattern', 2000), 'advice': text(value['advice'], 'advice', 2000),
        'scope': {'direction': text(text(scope['direction'], 'direction', 500).casefold(),'direction',500),
            'extensions': extensions, 'paths': paths,
            'include_terms': strings(scope['include_terms'], 'include_terms', 1),
            'exclude_terms': strings(scope['exclude_terms'], 'exclude_terms'),
            'version_markers': sorted(versions, key=lambda item: item['path'])}}


def match(scope, context):
    gaps = []
    if scope['direction'] != context['direction']:
        gaps.append('role_mismatch')
    if any(extension not in scope['extensions'] for extension in context['extensions']):
        gaps.append('file_type_mismatch')
    if any(not any(path == prefix or path.startswith(prefix.rstrip('/') + '/') for prefix in scope['paths'])
           for path in context['write_paths']):
        gaps.append('path_mismatch')
    goal = context['goal'].casefold()
    if any(term not in goal for term in scope['include_terms']):
        gaps.append('required_term_missing')
    if any(term in goal for term in scope['exclude_terms']):
        gaps.append('excluded_term')
    if any(context['markers'].get(item['path']) != item['sha256'] for item in scope['version_markers']):
        gaps.append('version_mismatch')
    return {'applies': not gaps, 'gaps': gaps}
