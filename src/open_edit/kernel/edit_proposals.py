"""Human review of project-local, revision-bound agent edits.

This is a cooperative alternative to trusted direct-edit tools, not an agent
sandbox. Proposal decisions are never registered as MCP operations.
"""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from open_edit.ir.ids import now_iso8601
from open_edit.kernel.edit_graph_service import open_store
from open_edit.kernel.studio_service import commit_studio
from open_edit.storage.edit_graph import GraphRevisionConflict

_MAX_ITEMS = 100
_MAX_BYTES = 192 * 1024
_MAX_PENDING = 24
_COLUMNS = 'proposal_id,base_revision,label,state,feedback,created_at'


def _revision(value):
    if type(value) is not int or value < 0:
        raise ValueError('expected_revision must be a nonnegative integer')
    return value


def _metadata(row, revision):
    return {**dict(row), 'stale': row['state'] == 'pending' and row['base_revision'] != revision}


def get_edit_proposals(project_path: Path, *, proposal_id: str | None = None) -> dict:
    """List pending proposals; pass proposal_id to read its exact changes or decision."""
    store = open_store(project_path)
    with store._conn() as conn:
        conn.execute('BEGIN')
        revision = store._revision_in(conn)
        if proposal_id is None:
            rows = conn.execute(f"SELECT {_COLUMNS} FROM edit_proposals WHERE state='pending' ORDER BY rowid DESC")
            return {'status': 'ok', 'graph_revision': revision, 'proposals': [_metadata(r, revision) for r in rows]}
        if not isinstance(proposal_id, str) or len(proposal_id) != 32:
            raise ValueError('Invalid proposal ID')
        row = conn.execute(f'SELECT {_COLUMNS},payload FROM edit_proposals WHERE proposal_id=?', (proposal_id,)).fetchone()
        if row is None:
            raise ValueError('Proposal not found in this project')
        item = _metadata(row, revision)
        payload = item.pop('payload')
        if payload is not None:
            item.update(json.loads(payload))
        return {'status': 'ok', 'graph_revision': revision, 'proposal': item}


def propose_studio_changes(project_path: Path, *, expected_revision: int, label: str,
                           changes: list[dict] | None = None, ops: list[dict] | None = None) -> dict:
    """Stage a named batch for human review without applying it.

    Use the same changes and ops as apply_studio_changes and the revision from
    get_editing_context. Get the decision via get_edit_proposals(proposal_id).
    A stale proposal must be reviewed again as a new proposal. Never replay it automatically.
    """
    _revision(expected_revision)
    if not isinstance(label, str) or not label.strip() or len(label) > 256:
        raise ValueError('Give the proposed edit a short, meaningful label (1-256 characters)')
    changes = [] if changes is None else changes
    ops = [] if ops is None else ops
    if (not isinstance(changes, list) or not isinstance(ops, list)
            or not 1 <= len(changes) + len(ops) <= _MAX_ITEMS
            or not all(isinstance(v, dict) for v in [*changes, *ops])):
        raise ValueError(f'Provide between 1 and {_MAX_ITEMS} changes/ops in total')
    # History state and provenance are not creative parameters. The application
    # will attribute all approved behavior to the agent, regardless of input.
    if any(op.get('status', 'applied') != 'applied' or op.get('author', 'ai') != 'ai' for op in ops):
        raise ValueError('A proposed operation must be an applied edit by the agent')
    payload = json.dumps({'changes': changes, 'ops': ops}, separators=(',', ':'), allow_nan=False)
    if len(payload.encode()) > _MAX_BYTES:
        raise ValueError('Proposal exceeds 192 KiB; propose smaller, reviewable edits')
    commit_studio(project_path, expected_revision=expected_revision, changes=changes, ops=ops,
                  label=label, author='ai', _preview=True)
    store = open_store(project_path)
    proposal_id = uuid4().hex
    with store._conn() as conn:
        conn.execute('BEGIN IMMEDIATE')
        actual = store._revision_in(conn)
        if actual != expected_revision:
            raise GraphRevisionConflict(expected_revision, actual)
        if conn.execute("SELECT count(*) FROM edit_proposals WHERE state='pending'").fetchone()[0] >= _MAX_PENDING:
            raise ValueError('Proposal inbox is full; review or reject pending items first')
        conn.execute("INSERT INTO edit_proposals(proposal_id,base_revision,label,payload,state,created_at) "
                     "VALUES(?,?,?,?, 'pending',?)", (proposal_id, expected_revision, label.strip(), payload, now_iso8601()))
        # Keep recent decision receipts for agents; never delete pending work.
        conn.execute("DELETE FROM edit_proposals WHERE state!='pending' AND rowid NOT IN "
                     "(SELECT rowid FROM edit_proposals WHERE state!='pending' ORDER BY rowid DESC LIMIT 128)")
    return {'status': 'ok', 'proposal_id': proposal_id, 'state': 'pending', 'changed': False,
            'graph_revision': expected_revision}


def decide_proposal(project_path: Path, *, proposal_id: str, decision: str, expected_revision: int,
                    feedback: str = '') -> dict:
    """Resolve a proposal from the editor. Approve never rebases onto new work."""
    _revision(expected_revision)
    if decision not in ('approve', 'reject'):
        raise ValueError('Decision must be approve or reject')
    if not isinstance(feedback, str) or len(feedback) > 500:
        raise ValueError('Feedback must be at most 500 characters')
    found = get_edit_proposals(project_path, proposal_id=proposal_id)
    item = found['proposal']
    if item['state'] != 'pending':
        raise ValueError('This proposal was already reviewed')
    if decision == 'reject':
        store = open_store(project_path)
        with store._conn() as conn:
            conn.execute('BEGIN IMMEDIATE')
            result = conn.execute("UPDATE edit_proposals SET state='rejected',payload=NULL,feedback=? "
                                  "WHERE proposal_id=? AND state='pending'", (feedback.strip(), proposal_id))
            if result.rowcount != 1:
                raise ValueError('This proposal was already reviewed')
            revision = store._revision_in(conn)
        return {'status': 'ok', 'state': 'rejected', 'changed': False, 'graph_revision': revision}
    if feedback:
        raise ValueError('Feedback is supported for rejection, not approval')
    if item['base_revision'] != expected_revision:
        raise ValueError('Decision must identify the original proposal revision')
    if found['graph_revision'] != expected_revision:
        raise GraphRevisionConflict(expected_revision, found['graph_revision'])
    result = commit_studio(project_path, expected_revision=expected_revision, label=item['label'],
                           request_id='proposal:' + proposal_id, author='ai', changes=item['changes'],
                           ops=item['ops'], _proposal_id=proposal_id)
    return {**result, 'state': 'approved'}
