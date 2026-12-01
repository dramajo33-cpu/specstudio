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


## Phase 6: Conformance, test coverage, and extension guide

### Built-in provider compatibility matrix

| Provider ID | Wire API and endpoint | Authentication | Model identifier | Notes |
| --- | --- | --- | --- | --- |
| `edenai` | Eden AI v3 Chat Completions: `POST https://api.edenai.run/v3/chat/completions` | Bearer token | Eden AI `provider/model` form | Includes bounded retries for network, rate-limit, and upstream 5xx failures. |
| `openai-compatible` | User-configured OpenAI Chat Completions endpoint: `POST {base_url}/chat/completions` | Bearer token | Endpoint-specific model name | HTTPS/443 only; public DNS is validated and pinned; redirects and environment proxies are disabled. |
| `openai` | OpenAI Chat Completions: `POST https://api.openai.com/v1/chat/completions` | Bearer token | OpenAI model ID | Uses `max_completion_tokens`; does not use the Responses API in this engine contract. |
| `anthropic` | Anthropic Messages: `POST https://api.anthropic.com/v1/messages` | `x-api-key` plus `anthropic-version` | Anthropic model ID | System messages are sent in the top-level `system` field. |
| `gemini` | Gemini generateContent: `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` | `x-goog-api-key` | Gemini model ID | System instructions and assistant role are translated to `systemInstruction` and `model`. |

These are separate provider protocols, not interchangeable authentication aliases.
A model ID must be valid for the selected provider. SpecStudio does not currently
discover model catalogs or guarantee that a model available through one provider
is available through another.

### Common engine contract and current limitations

The engine sends a stateless list of text messages through `ChatRequest` and
receives a `ChatResult` containing text, model, usage, and finish reason. The
Anthropic and Gemini adapters normalize their token counters to
`prompt_tokens`, `completion_tokens`, and `total_tokens` and retain native
counters. Eden AI, OpenAI, and OpenAI-compatible adapters currently preserve the
provider's Chat Completions usage object instead of applying that normalization.
Consequently, usage fields can differ by adapter and must not be treated as a
cross-provider billing ledger or a verified charge amount.

Current built-in adapters support text-only, non-streaming completion requests.
The common contract does not yet expose image/audio/video inputs, file uploads,
tool or function calling, streaming events, structured-output guarantees, model
discovery, or provider-specific cache controls. Native OpenAI, Anthropic, and
Gemini adapters do not implement automatic retries. Eden AI has its own bounded
retry policy for transient failures. Rate limits, model availability, pricing,
and actual API behavior remain controlled by each provider.

A connection test sends a real, small authenticated completion request. It can
consume provider tokens or credits. CI uses mocked HTTP responses and scripted
providers; it does not call live vendor APIs.

### Adding a provider adapter

1. Add a module under `specstudio/ai/` and implement `AIProvider.chat()` and
   `AIProvider.test()`. Keep the adapter independent of the skills and runner.
2. Assign a stable lowercase provider ID and a display name. Treat the endpoint,
   authentication scheme, request translation, response parser, usage mapping,
   and finish-reason mapping as provider-specific behavior.
3. For a first-party provider, use its fixed HTTPS API host and the shared
   `specstudio.ai._http.post_json` transport. Do not follow redirects, inherit
   environment proxies, or include API keys in query strings or error messages.
   Use `classify_http_error`, `response_json`, and `normalized_usage` where
   they fit the provider contract.
4. Do not add a generic user-entered URL to a native adapter. User-defined
   endpoints must use the separately hardened `openai-compatible` adapter;
   extending that boundary requires a separate SSRF and egress-security review.
5. Register the trusted adapter in the application composition in
   `specstudio/app.py`. Do not import a concrete adapter from the skills engine.
6. Add mocked tests for request URL and payload, authentication headers, response
   parsing, usage and finish reason, malformed responses, HTTP error categories,
   timeouts, transport failures, and confirmation that secrets are not exposed.
   Include registration and provider-switch integration coverage where relevant.
7. Update this matrix and document any protocol or feature limitations before
   treating the adapter as supported.

### Verification and CI

Run the complete suite from the repository root:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The GitHub Actions workflow in `.github/workflows/tests.yml` runs the same pytest
suite on pushes and pull requests using Python 3.12. Provider adapter tests use
mock transports and do not require API keys. The suite includes:

- `tests/test_06_provider_registry.py`: registry, OpenAI-compatible endpoint
  validation, DNS pinning, and endpoint persistence.
- `tests/test_07_native_provider_adapters.py`: OpenAI, Anthropic, Gemini,
  native request translation, response normalization, and provider registration.
- `tests/test_07_provider_security.py`: master-key handling, encrypted-secret
  binding, key masking and rotation, and safe settings errors.
- `tests/test_08_provider_switch_integration.py`: four-stage workflow continuity,
  provider switching, and queued-run provider pinning.
- `tests/test_09_provider_transport.py`: shared HTTP transport failures, stable
  error classification, malformed JSON, content validation, and usage normalization.

The current workflow is a test gate; it does not claim live-provider compatibility,
static type checking, linting, or production network validation.

### Operational key management

Back up `SPECSTUDIO_MASTER_KEY` or `data/secrets/master.key` securely and
separately from the SQLite database. Losing the master key makes stored provider
credentials unrecoverable. Never commit the master key, provider API keys, raw
authorization headers, or real credential values in fixtures. Rotate provider
keys through the settings API so the replacement is tested before it becomes
active.
