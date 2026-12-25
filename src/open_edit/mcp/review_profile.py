"""Restricted stdio surface for editors who want to approve each proposed edit.

A connection policy, not OS isolation. The regular editor and trusted direct
connections remain independent. Use an allowlist so future tools cannot become
available to this profile by accident.
"""
from __future__ import annotations

import re
from pathlib import Path

from open_edit.agent_contract import instructions
from open_edit.mcp.adapters import dispatch_mcp_tool

QUERIES = frozenset({'describe', 'get_editing_context', 'get_studio', 'get_history',
                     'inspect_media', 'list_assets', 'get_pending_notes', 'get_edit_proposals'})
PROPOSE = 'propose_studio_changes'
_PROPOSE_PARAMS = frozenset({'expected_revision', 'label', 'changes', 'ops'})
_STALE_REV_RE = re.compile(r'stale graph revision:\s*expected\s+(\d+),\s*current\s+(\d+)', re.IGNORECASE)
INSTRUCTIONS = instructions('review')


def _denied(message: str | None = None, *, error_code: str = 'review_first') -> dict:
    return {
        'ok': False,
        'status': 'error',
        'error_code': error_code,
        'error': message or (
            'This connection allows only local inspection and propose_studio_changes; '
            'the editor must approve timeline edits.'
        ),
        'allowed_queries': sorted(QUERIES),
        'allowed_operations': [PROPOSE],
    }


def schemas() -> list[dict]:
    return [
        {
            'name': 'query_project',
            'description': (
                'Read local editing context, assets, history, notes, or proposal status. '
                'Use query="describe" to list available capabilities or params={"name": ...} for help.'
            ),
            'input_schema': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['query'],
                'properties': {
                    'query': {'type': 'string', 'enum': sorted(QUERIES)},
                    'params': {
                        'type': 'object',
                        'additionalProperties': True,
                        'description': 'Optional query-specific parameters. Call query="describe" for fields.',
                    },
                },
            },
        },
        {
            'name': 'edit_project',
            'description': (
                'Stage a named edit batch for human review without applying it. '
                'Pass expected_revision, label, and 1-100 changes/ops. '
                'Check approval state via query_project(query="get_edit_proposals", params={"proposal_id": ...}).'
            ),
            'input_schema': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['operation', 'params'],
                'properties': {
                    'operation': {'type': 'string', 'enum': [PROPOSE]},
                    'params': {
                        'type': 'object',
                        'additionalProperties': False,
                        'required': ['expected_revision', 'label'],
                        'properties': {
                            'expected_revision': {
                                'type': 'integer',
                                'minimum': 0,
                                'description': 'Current graph revision from get_editing_context or get_history.',
                            },
                            'label': {
                                'type': 'string',
                                'minLength': 1,
                                'maxLength': 256,
                                'description': 'Short human-readable summary of the proposed edit.',
                            },
                            'changes': {
                                'type': 'array',
                                'items': {'type': 'object'},
                                'description': 'Studio object changes (1-100 combined with ops).',
                            },
                            'ops': {
                                'type': 'array',
                                'items': {'type': 'object'},
                                'description': 'IR ops attributed to the agent (author="ai", status="applied").',
                            },
                        },
                    },
                },
            },
        },
    ]


def _normalize_stale_revision(result: dict) -> dict:
    if result.get('status') == 'error' and isinstance(result.get('error'), str):
        match = _STALE_REV_RE.search(result['error'])
        if match and 'error_code' not in result:
            return {
                **result,
                'ok': False,
                'error_code': 'stale_revision',
                'expected_revision': int(match.group(1)),
                'graph_revision': int(match.group(2)),
            }
    return result


async def dispatch(name: str, arguments: dict | None, project_path: Path) -> dict:
    if not isinstance(arguments, dict):
        return _denied('arguments must be an object', error_code='schema_validation_failed')
    field = {'query_project': 'query', 'edit_project': 'operation'}.get(name)
    if not field:
        return _denied(
            f'Tool {name!r} is unavailable on a review-first connection; '
            'use query_project or edit_project(operation="propose_studio_changes").'
        )
    unexpected = sorted(arguments.keys() - {field, 'params'})
    if unexpected:
        return _denied(
            f'Unexpected arguments {unexpected} on a review-first connection; '
            f'only {field!r} and optional "params" are allowed.'
        )
    params = arguments.get('params', {})
    if not isinstance(params, dict):
        return _denied('params must be an object', error_code='schema_validation_failed')
    if 'project_path' in params or 'project_id' in params:
        return _denied(
            'project_path and project_id are pinned server-side and cannot be supplied by the caller.'
        )
    value = arguments.get(field)
    if not isinstance(value, str) or (value not in QUERIES if field == 'query' else value != PROPOSE):
        return _denied(
            f'{field} {value!r} is unavailable on a review-first connection.'
        )
    if field == 'query' and value == 'describe':
        if not params:
            return {'status': 'ok', 'queries': sorted(QUERIES), 'operations': [PROPOSE], 'generators': []}
        requested = params.get('name')
        if params.keys() != {'name'} or not isinstance(requested, str):
            return _denied(
                'describe accepts either empty params or {"name": "<capability>"}.',
                error_code='schema_validation_failed',
            )
        if requested in ('query_project', 'edit_project'):
            # Never describe direct-mode operations or its unrelated generators
            # on the review-first connection.
            card = next(t for t in schemas() if t['name'] == requested)
            return {'status': 'ok', 'name': requested, 'documentation': card['description'],
                    'parameters': card['input_schema']}
        if requested == 'describe':
            return {
                'status': 'ok',
                'name': requested,
                'documentation': 'List capabilities or inspect parameters for a capability on this connection.',
                'parameters': {'name': 'optional capability from this connection'},
            }
        if requested not in QUERIES | {PROPOSE}:
            return _denied(f'Capability {requested!r} is unavailable on a review-first connection.')
    if field == 'operation' and value == PROPOSE:
        extra_params = sorted(params.keys() - _PROPOSE_PARAMS)
        if extra_params:
            return _denied(
                f'Unsupported propose_studio_changes parameters {extra_params}; '
                f'allowed: {sorted(_PROPOSE_PARAMS)}.',
                error_code='schema_validation_failed',
            )
        if 'expected_revision' not in params or 'label' not in params:
            missing = [k for k in ('expected_revision', 'label') if k not in params]
            return {
                **_denied(
                    f'propose_studio_changes requires {missing}; read expected_revision from get_editing_context.',
                    error_code='schema_validation_failed',
                ),
                'expected_keys': missing,
            }
    result = await dispatch_mcp_tool(name, arguments, project_path)
    return _normalize_stale_revision(result) if isinstance(result, dict) else result
