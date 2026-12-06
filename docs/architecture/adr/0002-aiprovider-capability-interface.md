# ADR-0002: Provider-agnostic `AIProvider` capability interface over `BaseLLMClient`

- Status: Proposed (phase 2 design)
- Date: 2026-06-21
- Deciders: Principal Architect (pending approval at the phase 2 design and the design review)
- Related: enables ADR-0001

## Context

The `anthropic` SDK is cleanly confined to `core/llm/_client.py`, and `BaseLLMClient` (in `llm/_client.py`) is a sound text/stream contract.
But `create_llm_client()` is a hardcoded `kind` if-ladder, `ResolvedConfig.providers` (in `settings.py`) is inert, and non-LLM modalities (speech, search, embeddings, storage) have no provider contract at all.
Multi-provider support requires vendors to advertise capabilities and Hachi to route by capability across modalities, while keeping the clean vendor-SDK boundary.

## Decision

Layer a thin `AIProvider` capability interface above the retained `BaseLLMClient`: a provider declares `capabilities()`, advertises `models()` as `ModelDescriptor`s, and `build_llm_client()`.
Define sibling provider contracts (`SpeechProvider`, `SearchProvider`, `StorageProvider`, `Embedder`) for modalities whose method shape differs.
Register all in one `ProviderRegistry`, capability-indexed.
Widen the vendor-SDK boundary explicitly: any vendor SDK may be imported only inside `core/providers/*` (with `core/llm/_client.py` grandfathered), enforced by an import-linter contract test.

Existing clients (`AnthropicClient`, `OpenAICompatibleClient`) become adapters with no rewrite; `create_llm_client()` is retained and called by them.

## Alternatives considered

1. Extend `BaseLLMClient` to cover all modalities.
   Rejected: it bloats one interface with `transcribe`/`synthesize`/`search`/`embed`, violates interface segregation, and most providers would no-op most methods.
2. No umbrella; independent per-modality registries.
   Rejected: it loses the unified capability vocabulary, health, and resilience the brief's failover/health requirements need, and duplicates wiring.
3. Adopt a third-party provider-abstraction framework.
   Rejected: it is a heavier dependency than the in-house `BaseLLMClient` already provides; the codebase's existing boundary is the asset to extend, not replace.

## Consequences

Positive: providers advertise capabilities, so capability routing (ADR-0001) and cross-modal workflows (Deepgram STT → Claude reasoning → Gemini vision → ElevenLabs TTS) become declarative; the inert `providers` config is finally consumed; the vendor boundary becomes a tested invariant rather than a convention; adding a provider is one adapter + registration.

Negative / cost: more interfaces and a new package (`core/providers/*`); the speech/search/storage contracts must be designed alongside the speech, web search, and file storage work that needs them; a (small) risk of over-abstraction if a modality only ever has one provider.
That risk is mitigated by the design principle of shipping one implementation per contract: the contract is cheap and the seam is documented.

Reversibility: medium-high.
`AIProvider` wraps existing clients additively; collapsing back to direct `create_llm_client` calls is mechanical.
The import-linter contract is the main new constraint and is itself opt-in CI.
