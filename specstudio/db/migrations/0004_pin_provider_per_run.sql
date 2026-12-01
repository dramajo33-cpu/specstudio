-- Persist the provider selected when an agent run is enqueued.
-- Historical runs cannot be mapped reliably because their provider was not stored.
ALTER TABLE agent_runs ADD COLUMN provider_id TEXT;
CREATE INDEX idx_runs_provider ON agent_runs(provider_id);
