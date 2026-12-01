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


## Phase 2: OpenAI-compatible endpoint

- The built-in `openai-compatible` adapter implements the OpenAI Chat Completions
  request/response contract and normalizes responses into `ChatResult`.
- Each local user stores a Base URL and model alongside the provider configuration;
  API keys continue to use the existing encrypted secret columns and are never
  returned to the browser.
- Base URLs must use HTTPS on port 443. IP literals, credentials in URLs, query
  strings, fragments, and non-public DNS answers are rejected.
- The adapter resolves DNS before each request, validates every returned address
  as globally routable, and pins the TCP connection to one validated address.
  TLS SNI and certificate hostname verification use the original DNS hostname.
  Environment proxies and HTTP redirects are disabled, preventing the request
  from silently switching to an unvalidated destination or forwarding credentials.
- The supported wire protocol is `POST {base_url}/chat/completions` with Bearer
  authentication and non-streaming JSON. The user supplies the model identifier
  required by their endpoint. Model discovery and non-OpenAI protocol families
  remain separate future adapters.
- Connection tests send a minimal authenticated completion request and may incur
  a small provider charge; mocked contract tests do not consume API credits.


## Phase 3: First-party provider adapters

The built-in registry now includes separate adapters for OpenAI, Anthropic Messages,
and Google Gemini generateContent, in addition to Eden AI and the OpenAI-compatible
Chat Completions adapter.

- OpenAI uses the official `https://api.openai.com/v1/chat/completions` host and
  the existing Chat Completions wire contract. The Responses API is intentionally
  not part of this phase because the engine contract is a stateless messages list.
- Anthropic uses `POST /v1/messages`, `x-api-key`, and the required
  `anthropic-version` header. System messages are lifted to the top-level
  `system` field; user and assistant messages remain in the conversation.
- Gemini uses `POST /v1beta/models/{model}:generateContent` with
  `x-goog-api-key`. System instructions and role names are translated to Gemini's
  native `systemInstruction`, `user`, and `model` structures.
- The adapters normalize text, finish reason, and token usage into `ChatResult`.
  Provider-native token counters are retained as additional usage fields.
- Native provider endpoints are fixed in trusted application code. User-defined
  endpoints remain exclusive to the existing SSRF-hardened OpenAI-compatible
  adapter. All new HTTP calls disable environment proxies and redirects.
- Current scope is text-only, non-streaming requests. Tool calling, multimodal
  content, streaming, model discovery, and automatic retries are future work.


## Phase 4: Credential and settings hardening

- Provider credentials remain AES-256-GCM encrypted in the local SQLite database. The
  encryption key is supplied through `SPECSTUDIO_MASTER_KEY` or a local
  `data/secrets/master.key` file; the directory is restricted to mode `0700`
  and the key file to `0600` on POSIX systems.
- The master-key file is created atomically, read without following symlinks, and
  rejected unless it is a regular file containing exactly 32 decoded bytes.
  AES-GCM additional authenticated data binds each ciphertext to its user and
  provider identifier.
- API responses reveal only whether a key exists and a fully masked placeholder;
  they never reveal any part of the credential. Exports do not include provider
  credentials or the master key.
- New keys are authenticated before replacement. A failed rotation leaves the
  previous encrypted key active. Model changes with an existing key are also
  tested against the selected adapter before the new model is committed; without
  a key, a model may be staged but the provider remains not ready.
- Provider error details returned by upstream services are not persisted as
  settings error codes. Only stable error categories are recorded, avoiding
  storage or disclosure of arbitrary upstream response bodies.
- All built-in transports disable environment proxy inheritance and redirects.
  This includes Eden AI, so an ambient proxy cannot silently receive a provider
  Authorization header.


## Phase 5: Run-level provider pinning and workflow integration

- When a stage run is enqueued, SpecStudio snapshots the active provider ID and
  configured model into that run's record. Execution and every bounded repair
  attempt use that same pair; changing the account's active provider affects
  only subsequently enqueued runs.
- Migration `0004_pin_provider_per_run` adds the provider identity to
  `agent_runs`. Existing historical runs retain a null provider ID because
  their original provider cannot be reconstructed reliably from the old schema.
- The skills engine still consumes only `AIProviderAdapter`; no concrete
  provider SDK, key, or protocol is exposed to the four skills.
- Integration coverage exercises the complete four-stage workflow while
  switching among installed providers, verifies project/conversation/document
  continuity, and simulates a queued asynchronous run whose active provider is
  changed before execution.
- These tests use scripted providers and local SQLite only. They validate
  routing and persistence behavior, not live provider credentials, billing,
  rate limits, or production network availability.
