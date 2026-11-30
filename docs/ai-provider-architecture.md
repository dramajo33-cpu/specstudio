# AI Provider Architecture

## Purpose

SpecStudio's Skills Engine must not depend on a vendor SDK, API key format, HTTP
endpoint, or provider-specific response shape. It calls the provider-neutral
`AIProviderAdapter` boundary and consumes only `ChatResult` or `ProviderError`.

## Phase 1 foundation

- `AIProvider` is the adapter contract: `chat(api_key, ChatRequest, timeout)`
  and `test(api_key, model)`.
- `ProviderRegistry` registers trusted adapter implementations by stable,
  lowercase provider ID and exposes display metadata.
- `ProviderSettings` stores per-user/per-provider credentials encrypted with
  AES-GCM. The key is never returned to the browser or exported.
- `ai_provider_preferences` stores the user's active provider independently
  from skill state and project data.
- `AIProviderAdapter` resolves the selected adapter and secret at runtime.
  `RunService` depends only on this engine-facing adapter, not on provider
  settings, keys, or concrete vendor classes.
- Eden AI remains the initial built-in adapter. Existing encrypted keys and model
  selections are preserved by migration 0002.

## Security boundary

Provider adapters are installed and registered by trusted application code.
This phase deliberately does not accept arbitrary Base URLs from users: doing
so without a separately designed allowlist and network egress policy would
introduce SSRF risk. API keys are tested before replacing a stored key, encrypted
at rest, and decrypted only inside the provider settings/adapter boundary.

## Extension contract

A future provider adapter must implement `AIProvider`, use a stable provider ID,
classify failures as `ProviderError`, normalize output into `ChatResult`, and
be registered during application composition. It must not be imported by the
Skills Engine. Model discovery, user-entered endpoints, provider installation
UX, and protocol-specific adapters belong to later phases.

## Compatibility

- `SPECSTUDIO_AI_PROVIDER` and `SPECSTUDIO_AI_MODEL` configure generic defaults.
- Legacy `SPECSTUDIO_EDEN_BASE_URL` and `SPECSTUDIO_EDEN_MODEL` remain accepted.
- `SPECSTUDIO_PROVIDER_EDENAI_BASE_URL` configures only the built-in Eden adapter.
- Existing AI settings/key/test/model APIs remain available. Optional `provider`
  identifiers target a registered provider; omitted IDs operate on the active one.
