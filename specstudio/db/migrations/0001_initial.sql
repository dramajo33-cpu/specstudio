-- SpecStudio operational database: schema v1.
-- Relational source of truth. UUID text keys, explicit foreign keys, CHECK
-- constraints, and triggers that make history append-only (messages, answers,
-- questions, approvals, events, document versions are never deleted or
-- rewritten). Document *content* lives in the server file store; this schema
-- holds its path, size and checksum.

-- ---------------------------------------------------------------- identity
CREATE TABLE users (
  id            TEXT PRIMARY KEY CHECK (length(id) = 36),
  username      TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK (length(username) BETWEEN 3 AND 64),
  display_name  TEXT NOT NULL DEFAULT '',
  password_hash TEXT NOT NULL,
  is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
  created_at    TEXT NOT NULL,
  last_login_at TEXT
) STRICT;

CREATE TABLE sessions (
  id           TEXT PRIMARY KEY CHECK (length(id) = 36),
  user_id      TEXT NOT NULL REFERENCES users(id),
  token_hash   TEXT NOT NULL UNIQUE,
  csrf_token   TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  expires_at   TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
) STRICT;
CREATE INDEX idx_sessions_user ON sessions(user_id);
CREATE INDEX idx_sessions_expires ON sessions(expires_at);

-- AI provider settings. The API key is stored AES-256-GCM encrypted; the
-- master key never lives in this database.
CREATE TABLE ai_provider_settings (
  user_id                 TEXT NOT NULL REFERENCES users(id),
  provider                TEXT NOT NULL CHECK (provider IN ('edenai')),
  model                   TEXT NOT NULL,
  ciphertext              BLOB,
  nonce                   BLOB,
  key_id                  TEXT,
  key_hint                TEXT,
  fingerprint             TEXT,
  status                  TEXT NOT NULL DEFAULT 'not_configured' CHECK (status IN
                            ('not_configured','connected','invalid_api_key','network_error','rate_limited','provider_error')),
  last_test_at            TEXT,
  last_success_at         TEXT,
  last_error_code         TEXT,
  last_attempt_at         TEXT,
  last_attempt_status     TEXT,
  last_attempt_error_code TEXT,
  created_at              TEXT NOT NULL,
  updated_at              TEXT NOT NULL,
  PRIMARY KEY (user_id, provider),
  CHECK ((ciphertext IS NULL) = (nonce IS NULL) AND (ciphertext IS NULL) = (key_id IS NULL)),
  CHECK (ciphertext IS NOT NULL OR status = 'not_configured')
) STRICT;

-- ------------------------------------------------------------ skill registry
CREATE TABLE skill_versions (
  id                TEXT PRIMARY KEY CHECK (length(id) = 36),
  skill_id          TEXT NOT NULL,
  version           TEXT NOT NULL,
  pack_version      TEXT NOT NULL,
  source_repository TEXT NOT NULL,
  source_commit     TEXT NOT NULL,
  source_path       TEXT NOT NULL,
  license           TEXT NOT NULL,
  imported_at       TEXT NOT NULL,
  manifest          TEXT NOT NULL CHECK (json_valid(manifest)),
  checksum          TEXT NOT NULL,
  availability      TEXT NOT NULL DEFAULT 'available' CHECK (availability IN ('available','unavailable')),
  UNIQUE (skill_id, version)
) STRICT;

-- ----------------------------------------------------------------- projects
CREATE TABLE projects (
  id               TEXT PRIMARY KEY CHECK (length(id) = 36),
  owner_id         TEXT NOT NULL REFERENCES users(id),
  name             TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 200),
  initial_idea     TEXT NOT NULL CHECK (length(trim(initial_idea)) BETWEEN 1 AND 20000),
  current_stage_id TEXT REFERENCES stages(id) DEFERRABLE INITIALLY DEFERRED,
  status           TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','completed')),
  language         TEXT NOT NULL DEFAULT 'ar',
  skill_pack       TEXT NOT NULL,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  schema_version   INTEGER NOT NULL
) STRICT;
CREATE INDEX idx_projects_owner ON projects(owner_id, updated_at DESC);

CREATE TABLE stages (
  id                  TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id          TEXT NOT NULL REFERENCES projects(id),
  ordinal             INTEGER NOT NULL CHECK (ordinal BETWEEN 1 AND 4),
  stage_key           TEXT NOT NULL CHECK (stage_key IN ('interview','idea-refine','spec','planning')),
  skill_id            TEXT NOT NULL,
  skill_version_id    TEXT NOT NULL REFERENCES skill_versions(id),
  status              TEXT NOT NULL DEFAULT 'locked' CHECK (status IN ('locked','active','completed')),
  started_at          TEXT,
  completed_at        TEXT,
  approved_version_id TEXT REFERENCES document_versions(id) DEFERRABLE INITIALLY DEFERRED,
  runtime             TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(runtime)),
  UNIQUE (project_id, ordinal),
  UNIQUE (project_id, stage_key)
) STRICT;

CREATE TABLE conversations (
  id         TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id TEXT NOT NULL REFERENCES projects(id),
  stage_id   TEXT NOT NULL UNIQUE REFERENCES stages(id),
  status     TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE messages (
  id              TEXT PRIMARY KEY CHECK (length(id) = 36),
  conversation_id TEXT NOT NULL REFERENCES conversations(id),
  project_id      TEXT NOT NULL REFERENCES projects(id),
  stage_id        TEXT NOT NULL REFERENCES stages(id),
  role            TEXT NOT NULL CHECK (role IN ('user','assistant','system')),
  content         TEXT NOT NULL,
  sequence_number INTEGER NOT NULL CHECK (sequence_number >= 1),
  created_at      TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('saved','complete')),
  idempotency_key TEXT,
  kind            TEXT NOT NULL DEFAULT 'text',
  meta            TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(meta)),
  agent_run_id    TEXT REFERENCES agent_runs(id) DEFERRABLE INITIALLY DEFERRED,
  UNIQUE (conversation_id, sequence_number)
) STRICT;
CREATE UNIQUE INDEX uq_messages_idem ON messages(conversation_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX idx_messages_stage ON messages(stage_id, sequence_number);
CREATE INDEX idx_messages_project ON messages(project_id);

-- ------------------------------------------------------- questions & answers
CREATE TABLE questions (
  id              TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id      TEXT NOT NULL REFERENCES projects(id),
  stage_id        TEXT NOT NULL REFERENCES stages(id),
  conversation_id TEXT NOT NULL REFERENCES conversations(id),
  message_id      TEXT NOT NULL REFERENCES messages(id),
  question_text   TEXT NOT NULL CHECK (length(trim(question_text)) > 0),
  hypothesis      TEXT,
  guess           TEXT,
  reason          TEXT,
  confidence      INTEGER CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 100),
  status          TEXT NOT NULL CHECK (status IN ('draft','pending','answered','needs_clarification','skipped','cancelled')),
  source          TEXT NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','system','user')),
  topic           TEXT,
  ordinal         INTEGER NOT NULL DEFAULT 1,
  probe           INTEGER NOT NULL DEFAULT 0 CHECK (probe IN (0, 1)),
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
) STRICT;
CREATE INDEX idx_questions_stage ON questions(stage_id, status, created_at);
CREATE INDEX idx_questions_project ON questions(project_id);

CREATE TABLE answers (
  id              TEXT PRIMARY KEY CHECK (length(id) = 36),
  question_id     TEXT NOT NULL REFERENCES questions(id),
  project_id      TEXT NOT NULL REFERENCES projects(id),
  stage_id        TEXT NOT NULL REFERENCES stages(id),
  answer_text     TEXT NOT NULL CHECK (length(trim(answer_text)) > 0),
  classification  TEXT NOT NULL DEFAULT 'unreviewed' CHECK (classification IN ('unreviewed','confirmed','assumption','suggestion')),
  classified_by   TEXT NOT NULL DEFAULT 'system' CHECK (classified_by IN ('system','ai','user')),
  version         INTEGER NOT NULL CHECK (version >= 1),
  message_id      TEXT REFERENCES messages(id),
  created_at      TEXT NOT NULL,
  UNIQUE (question_id, version)
) STRICT;
CREATE INDEX idx_answers_project ON answers(project_id, stage_id);

-- ------------------------------------------------------------------- memory
CREATE TABLE project_memory (
  id            TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id    TEXT NOT NULL REFERENCES projects(id),
  stage_id      TEXT REFERENCES stages(id),
  memory_type   TEXT NOT NULL CHECK (memory_type IN
                  ('fact','assumption','suggestion','open_question','contradiction','constraint','hypothesis','intent','note')),
  content       TEXT NOT NULL,
  source_type   TEXT NOT NULL,
  source_id     TEXT NOT NULL,
  confidence    INTEGER CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 100),
  status        TEXT NOT NULL CHECK (status IN ('active','open','confirmed','rejected','resolved','superseded')),
  version       INTEGER NOT NULL DEFAULT 1,
  supersedes_id TEXT REFERENCES project_memory(id),
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
) STRICT;
CREATE INDEX idx_memory_project ON project_memory(project_id, memory_type, status);

CREATE TABLE decisions (
  id                  TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id          TEXT NOT NULL REFERENCES projects(id),
  stage_id            TEXT REFERENCES stages(id),
  decision_key        TEXT NOT NULL,
  title               TEXT NOT NULL CHECK (length(trim(title)) > 0),
  description         TEXT NOT NULL,
  rationale           TEXT NOT NULL DEFAULT '',
  status              TEXT NOT NULL CHECK (status IN ('proposed','approved','rejected','superseded')),
  source_message_id   TEXT REFERENCES messages(id),
  version             INTEGER NOT NULL DEFAULT 1,
  supersedes_id       TEXT REFERENCES decisions(id),
  modification_reason TEXT,
  created_by          TEXT NOT NULL DEFAULT 'assistant' CHECK (created_by IN ('assistant','user','system')),
  approved_at         TEXT,
  created_at          TEXT NOT NULL,
  UNIQUE (project_id, decision_key, version)
) STRICT;
CREATE INDEX idx_decisions_project ON decisions(project_id, status);

CREATE TABLE requirements (
  id               TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id       TEXT NOT NULL REFERENCES projects(id),
  requirement_type TEXT NOT NULL CHECK (requirement_type IN
                     ('functional','non_functional','security','data','api','architecture')),
  req_key          TEXT NOT NULL,
  description      TEXT NOT NULL,
  priority         TEXT NOT NULL DEFAULT 'P1' CHECK (priority IN ('P0','P1','P2','P3')),
  status           TEXT NOT NULL CHECK (status IN ('proposed','approved','superseded')),
  source_id        TEXT NOT NULL REFERENCES document_versions(id),
  version          INTEGER NOT NULL DEFAULT 1,
  created_at       TEXT NOT NULL,
  UNIQUE (project_id, req_key, source_id)
) STRICT;
CREATE INDEX idx_requirements_project ON requirements(project_id, status);

-- ---------------------------------------------------- documents & versions
CREATE TABLE documents (
  id                 TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id         TEXT NOT NULL REFERENCES projects(id),
  stage_id           TEXT NOT NULL REFERENCES stages(id),
  document_type      TEXT NOT NULL CHECK (document_type IN
                       ('statement_of_intent','idea_refinement','capability_map','specification','module_spec','plan','todo')),
  file_path          TEXT NOT NULL,
  title              TEXT NOT NULL,
  module_id          TEXT,
  current_version_id TEXT REFERENCES document_versions(id) DEFERRABLE INITIALLY DEFERRED,
  created_at         TEXT NOT NULL,
  UNIQUE (project_id, file_path)
) STRICT;
CREATE INDEX idx_documents_project ON documents(project_id, stage_id);

CREATE TABLE document_versions (
  id                 TEXT PRIMARY KEY CHECK (length(id) = 36),
  document_id        TEXT NOT NULL REFERENCES documents(id),
  project_id         TEXT NOT NULL REFERENCES projects(id),
  version_number     INTEGER NOT NULL CHECK (version_number >= 1),
  parent_version_id  TEXT REFERENCES document_versions(id),
  created_at         TEXT NOT NULL,
  created_by         TEXT NOT NULL CHECK (created_by IN ('assistant','user','system')),
  created_by_user_id TEXT REFERENCES users(id),
  change_summary     TEXT NOT NULL DEFAULT '',
  checksum           TEXT NOT NULL,
  size_bytes         INTEGER NOT NULL CHECK (size_bytes >= 0),
  storage_path       TEXT NOT NULL,
  approval_status    TEXT NOT NULL DEFAULT 'draft' CHECK (approval_status IN ('draft','review','approved','superseded')),
  agent_run_id       TEXT REFERENCES agent_runs(id) DEFERRABLE INITIALLY DEFERRED,
  skill_version_id   TEXT REFERENCES skill_versions(id),
  source_message_id  TEXT REFERENCES messages(id),
  validation         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(validation)),
  UNIQUE (document_id, version_number)
) STRICT;
CREATE INDEX idx_docver_project ON document_versions(project_id, approval_status);

-- The spec's "Document" shape (version / status / checksum of the current version).
CREATE VIEW v_documents AS
SELECT d.id, d.project_id, d.stage_id, d.document_type, d.file_path, d.title, d.module_id,
       v.version_number AS version, v.approval_status AS status, v.checksum, d.created_at
  FROM documents d LEFT JOIN document_versions v ON v.id = d.current_version_id;

-- Where each output came from: lets change-impact analysis be derived, not guessed.
CREATE TABLE provenance_links (
  id                  TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id          TEXT NOT NULL REFERENCES projects(id),
  document_version_id TEXT NOT NULL REFERENCES document_versions(id),
  source_type         TEXT NOT NULL CHECK (source_type IN ('document','answer','decision')),
  source_ref          TEXT NOT NULL,   -- document_id | question_id | decision_key
  source_version      INTEGER NOT NULL,
  created_at          TEXT NOT NULL,
  UNIQUE (document_version_id, source_type, source_ref)
) STRICT;
CREATE INDEX idx_prov_source ON provenance_links(project_id, source_type, source_ref);

-- ---------------------------------------------------- approvals & workflow
CREATE TABLE approvals (
  id                  TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id          TEXT NOT NULL REFERENCES projects(id),
  stage_id            TEXT NOT NULL REFERENCES stages(id),
  artifact_id         TEXT NOT NULL REFERENCES documents(id),
  artifact_version_id TEXT NOT NULL REFERENCES document_versions(id),
  artifact_version    INTEGER NOT NULL,
  approval_batch_id   TEXT NOT NULL,
  approved_by         TEXT NOT NULL REFERENCES users(id),
  approved_at         TEXT NOT NULL,
  approval_status     TEXT NOT NULL DEFAULT 'approved' CHECK (approval_status IN ('approved')),
  note                TEXT NOT NULL DEFAULT ''
) STRICT;
CREATE INDEX idx_approvals_project ON approvals(project_id, stage_id);

CREATE TABLE stage_transitions (
  id                TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id        TEXT NOT NULL REFERENCES projects(id),
  from_stage_id     TEXT REFERENCES stages(id),
  to_stage_id       TEXT REFERENCES stages(id),
  kind              TEXT NOT NULL CHECK (kind IN ('activate','complete','reopen','pause','resume','project_complete')),
  reason            TEXT NOT NULL DEFAULT '',
  approval_batch_id TEXT,
  created_at        TEXT NOT NULL
) STRICT;
CREATE INDEX idx_transitions_project ON stage_transitions(project_id, created_at);

-- --------------------------------------------------------- agent execution
CREATE TABLE agent_runs (
  id                 TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id         TEXT NOT NULL REFERENCES projects(id),
  stage_id           TEXT NOT NULL REFERENCES stages(id),
  conversation_id    TEXT NOT NULL REFERENCES conversations(id),
  trigger_message_id TEXT REFERENCES messages(id),
  operation          TEXT NOT NULL,
  status             TEXT NOT NULL CHECK (status IN ('queued','running','succeeded','failed','interrupted')),
  request_status     TEXT NOT NULL DEFAULT 'pending' CHECK (request_status IN ('pending','sent','failed')),
  response_status    TEXT NOT NULL DEFAULT 'none' CHECK (response_status IN ('none','received','validated','rejected')),
  attempt            INTEGER NOT NULL DEFAULT 1,
  repair_count       INTEGER NOT NULL DEFAULT 0,
  error_code         TEXT,
  error_message      TEXT,
  skill_version_id   TEXT NOT NULL REFERENCES skill_versions(id),
  model              TEXT,
  usage              TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(usage)),
  context_manifest   TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(context_manifest)),
  validation         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(validation)),
  idempotency_key    TEXT NOT NULL,
  retry_of           TEXT REFERENCES agent_runs(id),
  created_at         TEXT NOT NULL,
  started_at         TEXT,
  finished_at        TEXT,
  UNIQUE (project_id, idempotency_key)
) STRICT;
-- Single flight: at most one active run per stage.
CREATE UNIQUE INDEX uq_runs_active_per_stage ON agent_runs(stage_id) WHERE status IN ('queued','running');
CREATE INDEX idx_runs_project ON agent_runs(project_id, created_at);

CREATE TABLE focus_contracts (
  id           TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id   TEXT NOT NULL REFERENCES projects(id),
  stage_id     TEXT NOT NULL REFERENCES stages(id),
  agent_run_id TEXT NOT NULL UNIQUE REFERENCES agent_runs(id),
  contract     TEXT NOT NULL CHECK (json_valid(contract)),
  created_at   TEXT NOT NULL
) STRICT;
CREATE INDEX idx_focus_project ON focus_contracts(project_id, created_at);

-- ------------------------------------------------- derived state and index
CREATE TABLE project_state (
  project_id           TEXT PRIMARY KEY REFERENCES projects(id),
  current_stage_id     TEXT REFERENCES stages(id),
  stage_status         TEXT,
  active_skill         TEXT,
  last_operation       TEXT,
  last_question_id     TEXT,
  pending_question_id  TEXT,
  pending_question_ids TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(pending_question_ids)),
  last_answer_id       TEXT,
  last_artifact_id     TEXT,
  approved_artifacts   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(approved_artifacts)),
  missing_info         TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(missing_info)),
  blockers             TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(blockers)),
  next_step            TEXT NOT NULL DEFAULT '',
  progress             REAL NOT NULL DEFAULT 0,
  event_sequence       INTEGER NOT NULL DEFAULT 0,
  updated_at           TEXT NOT NULL
) STRICT;

CREATE TABLE context_index (
  id             TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id     TEXT NOT NULL REFERENCES projects(id),
  item_kind      TEXT NOT NULL CHECK (item_kind IN
                   ('fact','assumption','suggestion','decision','open_question','requirement',
                    'document','hypothesis','contradiction','constraint','intent','note')),
  source_type    TEXT NOT NULL CHECK (source_type IN
                   ('answer','question','decision','requirement','document_version','memory')),
  source_id      TEXT NOT NULL,
  stage_id       TEXT REFERENCES stages(id),
  question_id    TEXT REFERENCES questions(id),
  document_id    TEXT REFERENCES documents(id),
  approval_state TEXT NOT NULL DEFAULT 'none' CHECK (approval_state IN
                   ('none','unreviewed','confirmed','approved','superseded','rejected')),
  version        INTEGER NOT NULL DEFAULT 1,
  is_current     INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
  title          TEXT NOT NULL DEFAULT '',
  body           TEXT NOT NULL DEFAULT '',
  created_at     TEXT NOT NULL,
  UNIQUE (project_id, source_type, source_id, version)
) STRICT;
CREATE INDEX idx_ctx_project ON context_index(project_id, item_kind, is_current);
CREATE INDEX idx_ctx_stage ON context_index(project_id, stage_id);

CREATE VIRTUAL TABLE context_fts USING fts5(
  title, body, content='context_index', content_rowid='rowid',
  tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER context_index_ai AFTER INSERT ON context_index BEGIN
  INSERT INTO context_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
END;
CREATE TRIGGER context_index_ad AFTER DELETE ON context_index BEGIN
  INSERT INTO context_fts(context_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
END;
CREATE TRIGGER context_index_au AFTER UPDATE ON context_index BEGIN
  INSERT INTO context_fts(context_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
  INSERT INTO context_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
END;

CREATE TABLE project_events (
  id              TEXT PRIMARY KEY CHECK (length(id) = 36),
  project_id      TEXT NOT NULL REFERENCES projects(id),
  event_type      TEXT NOT NULL,
  entity_type     TEXT NOT NULL,
  entity_id       TEXT,
  payload         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
  sequence_number INTEGER NOT NULL CHECK (sequence_number >= 1),
  actor           TEXT NOT NULL DEFAULT 'system',
  created_at      TEXT NOT NULL,
  UNIQUE (project_id, sequence_number)
) STRICT;

CREATE TABLE idempotency_records (
  user_id    TEXT NOT NULL REFERENCES users(id),
  scope      TEXT NOT NULL,
  idem_key   TEXT NOT NULL,
  response   TEXT NOT NULL CHECK (json_valid(response)),
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, scope, idem_key)
) STRICT;

-- ------------------------------------------------- history is append-only
CREATE TRIGGER messages_no_delete BEFORE DELETE ON messages
BEGIN SELECT RAISE(ABORT, 'messages are append-only'); END;
CREATE TRIGGER messages_immutable BEFORE UPDATE ON messages
WHEN OLD.content IS NOT NEW.content OR OLD.role IS NOT NEW.role OR OLD.sequence_number IS NOT NEW.sequence_number
  OR OLD.conversation_id IS NOT NEW.conversation_id OR OLD.meta IS NOT NEW.meta OR OLD.kind IS NOT NEW.kind
BEGIN SELECT RAISE(ABORT, 'message content is immutable'); END;

CREATE TRIGGER questions_no_delete BEFORE DELETE ON questions
BEGIN SELECT RAISE(ABORT, 'questions are append-only'); END;
CREATE TRIGGER questions_immutable BEFORE UPDATE ON questions
WHEN OLD.question_text IS NOT NEW.question_text OR OLD.message_id IS NOT NEW.message_id OR OLD.stage_id IS NOT NEW.stage_id
  OR OLD.hypothesis IS NOT NEW.hypothesis OR OLD.guess IS NOT NEW.guess OR OLD.confidence IS NOT NEW.confidence
BEGIN SELECT RAISE(ABORT, 'question content is immutable'); END;

CREATE TRIGGER answers_no_delete BEFORE DELETE ON answers
BEGIN SELECT RAISE(ABORT, 'answers are append-only'); END;
CREATE TRIGGER answers_immutable BEFORE UPDATE ON answers
WHEN OLD.answer_text IS NOT NEW.answer_text OR OLD.version IS NOT NEW.version OR OLD.question_id IS NOT NEW.question_id
BEGIN SELECT RAISE(ABORT, 'answer text is immutable; edit by adding a new version'); END;

CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals are append-only'); END;
CREATE TRIGGER approvals_no_update BEFORE UPDATE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals are immutable'); END;

CREATE TRIGGER events_no_delete BEFORE DELETE ON project_events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_update BEFORE UPDATE ON project_events
BEGIN SELECT RAISE(ABORT, 'events are immutable'); END;

CREATE TRIGGER transitions_no_delete BEFORE DELETE ON stage_transitions
BEGIN SELECT RAISE(ABORT, 'stage transitions are append-only'); END;
CREATE TRIGGER transitions_no_update BEFORE UPDATE ON stage_transitions
BEGIN SELECT RAISE(ABORT, 'stage transitions are immutable'); END;

CREATE TRIGGER provenance_no_delete BEFORE DELETE ON provenance_links
BEGIN SELECT RAISE(ABORT, 'provenance is append-only'); END;
CREATE TRIGGER provenance_no_update BEFORE UPDATE ON provenance_links
BEGIN SELECT RAISE(ABORT, 'provenance is immutable'); END;

CREATE TRIGGER runs_no_delete BEFORE DELETE ON agent_runs
BEGIN SELECT RAISE(ABORT, 'agent runs are an audit record'); END;

CREATE TRIGGER docver_no_delete BEFORE DELETE ON document_versions
BEGIN SELECT RAISE(ABORT, 'document versions are never deleted'); END;
CREATE TRIGGER docver_immutable BEFORE UPDATE ON document_versions
WHEN OLD.checksum IS NOT NEW.checksum OR OLD.storage_path IS NOT NEW.storage_path OR OLD.size_bytes IS NOT NEW.size_bytes
  OR OLD.version_number IS NOT NEW.version_number OR OLD.document_id IS NOT NEW.document_id
  OR OLD.created_at IS NOT NEW.created_at OR OLD.created_by IS NOT NEW.created_by
  OR OLD.parent_version_id IS NOT NEW.parent_version_id
BEGIN SELECT RAISE(ABORT, 'document version content is immutable; create a new version'); END;
CREATE TRIGGER docver_status_flow BEFORE UPDATE OF approval_status ON document_versions
WHEN NOT (
     (OLD.approval_status = 'draft'      AND NEW.approval_status IN ('draft','review','approved','superseded'))
  OR (OLD.approval_status = 'review'     AND NEW.approval_status IN ('review','approved','superseded'))
  OR (OLD.approval_status = 'approved'   AND NEW.approval_status IN ('approved','superseded'))
  OR (OLD.approval_status = 'superseded' AND NEW.approval_status = 'superseded')
)
BEGIN SELECT RAISE(ABORT, 'illegal document status transition'); END;

CREATE TRIGGER decisions_no_delete BEFORE DELETE ON decisions
BEGIN SELECT RAISE(ABORT, 'decisions are never deleted'); END;
CREATE TRIGGER decisions_immutable BEFORE UPDATE ON decisions
WHEN OLD.title IS NOT NEW.title OR OLD.description IS NOT NEW.description OR OLD.rationale IS NOT NEW.rationale
  OR OLD.version IS NOT NEW.version OR OLD.decision_key IS NOT NEW.decision_key
BEGIN SELECT RAISE(ABORT, 'decision content is immutable; record a modification as a new version'); END;
CREATE TRIGGER decisions_status_flow BEFORE UPDATE OF status ON decisions
WHEN NOT (
     (OLD.status = 'proposed'   AND NEW.status IN ('proposed','approved','rejected','superseded'))
  OR (OLD.status = 'approved'   AND NEW.status IN ('approved','superseded'))
  OR (OLD.status = 'rejected'   AND NEW.status IN ('rejected','proposed'))
  OR (OLD.status = 'superseded' AND NEW.status = 'superseded')
)
BEGIN SELECT RAISE(ABORT, 'illegal decision status transition'); END;
