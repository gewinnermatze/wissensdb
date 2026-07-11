# Changelog

All notable changes to WissensDB are documented in this file.

## [0.2.1] - 2026-07-11

### Added

- Native Ollama support for Qwen3 reranker models through `/api/generate`,
  using the official yes/no prompt and token log probabilities.

## [0.2.0] - 2026-07-11

### Added

- Versioned embedding profiles identified by provider, model and dimension.
- Automatic, resumable batch reindexing during container startup.
- Atomic activation of a completed embedding profile with the previous profile
  retained for rollback.
- Dynamic HNSW indexes, including `halfvec` indexing for models above 2,000
  dimensions such as 2,560-dimensional embedding models.
- Optional Cohere-compatible and generic HTTP reranking with configurable
  candidate limits and timeouts.
- Automatic migration of all routed project databases during container startup.

### Changed

- Ollama embeddings now use the current batch-capable `/api/embed` endpoint.
- OpenAI embedding requests explicitly send the configured output dimension.
- Retrieval transparently selects the active server-side embedding profile.
- Package and API versions are now `0.2.0`.

### Compatibility

- Existing `/query` and `/items` requests and responses remain unchanged.
- Reranker failures and timeouts fall back to the original vector ranking.
- Changing the embedding configuration no longer requires a client update or a
  manual reindex command.

### Deployment notes

- Update the container image and configure the desired embedding provider,
  model and dimension.
- The first startup may take longer while the new embedding profile is built.
- For reranking, set `WISSENSDB_RERANKER_PROVIDER`,
  `WISSENSDB_RERANKER_MODEL` and the provider URL/API key where required.
- PostgreSQL installations need a pgvector version with `halfvec` support when
  using embedding dimensions above 2,000.
