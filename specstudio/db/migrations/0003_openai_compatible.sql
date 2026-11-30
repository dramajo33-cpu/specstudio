-- Persist the endpoint for each user's OpenAI-compatible provider configuration.
-- API keys remain encrypted separately in the existing provider settings columns.
ALTER TABLE ai_provider_settings ADD COLUMN base_url TEXT;
