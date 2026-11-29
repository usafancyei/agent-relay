CREATE TABLE conversation_summaries (
    conversation_id TEXT PRIMARY KEY,
    title TEXT,
    workspace_uris TEXT,
    last_modified_time TEXT,
    step_count INTEGER,
    parent_conversation_id TEXT
);
INSERT INTO conversation_summaries VALUES
    ('agy-ref', '', '["file:///demo"]', '2026-11-26 01:02:03+08:00', 4, NULL);
