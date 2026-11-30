-- Provider-neutral AI settings; preserve existing encrypted Eden AI credentials.
CREATE TABLE ai_provider_settings_v2 (
  user_id                 TEXT NOT NULL REFERENCES users(id),
  provider                TEXT NOT NULL CHECK (length(provider) BETWEEN 2 AND 64),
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

INSERT INTO ai_provider_settings_v2 (
  user_id,provider,model,ciphertext,nonce,key_id,key_hint,fingerprint,status,
  last_test_at,last_success_at,last_error_code,last_attempt_at,last_attempt_status,
  last_attempt_error_code,created_at,updated_at
)
SELECT
  user_id,provider,model,ciphertext,nonce,key_id,key_hint,fingerprint,status,
  last_test_at,last_success_at,last_error_code,last_attempt_at,last_attempt_status,
  last_attempt_error_code,created_at,updated_at
FROM ai_provider_settings;

DROP TABLE ai_provider_settings;
ALTER TABLE ai_provider_settings_v2 RENAME TO ai_provider_settings;

CREATE TABLE ai_provider_preferences (
  user_id             TEXT PRIMARY KEY REFERENCES users(id),
  active_provider_id  TEXT NOT NULL,
  updated_at          TEXT NOT NULL
) STRICT;
