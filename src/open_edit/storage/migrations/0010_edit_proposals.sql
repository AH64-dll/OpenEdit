-- A pending proposal is not an edit: no graph revision or undo history changes.
CREATE TABLE IF NOT EXISTS edit_proposals (
    proposal_id TEXT PRIMARY KEY NOT NULL,
    base_revision INTEGER NOT NULL,
    label TEXT NOT NULL,
    payload TEXT,
    state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected')),
    feedback TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS edit_proposals_state ON edit_proposals(state);
