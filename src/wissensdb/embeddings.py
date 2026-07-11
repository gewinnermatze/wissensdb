import hashlib
import json
import math
import os
from typing import Protocol

import httpx

from wissensdb.config import Settings


class EmbeddingProvider(Protocol):
    dimension: int
    provider_name: str
    model_name: str

    def embed(self, text: str) -> list[float]: ...

    def embed_batch(self, texts: list[str]) -> list[list[float]]: ...

    @property
    def fingerprint(self) -> str: ...


class BaseEmbeddingProvider:
    provider_name: str
    model_name: str
    dimension: int

    @property
    def fingerprint(self) -> str:
        value = json.dumps(
            {
                "provider": self.provider_name,
                "model": self.model_name,
                "dimension": self.dimension,
                "format": 1,
            },
            sort_keys=True,
        )
        return hashlib.sha256(value.encode()).hexdigest()

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(text) for text in texts]

    def validate(self, vector: list[float]) -> list[float]:
        if len(vector) != self.dimension:
            raise RuntimeError(
                f"embedding dimension mismatch for {self.provider_name}/{self.model_name}: "
                f"expected {self.dimension}, got {len(vector)}"
            )
        if not all(math.isfinite(value) for value in vector):
            raise RuntimeError("embedding contains non-finite values")
        return vector


class HashEmbeddingProvider(BaseEmbeddingProvider):
    """Deterministic local fallback for development and tests."""

    def __init__(self, dimension: int = 768) -> None:
        self.provider_name = "hash"
        self.model_name = f"hash-{dimension}"
        self.dimension = dimension

    def embed(self, text: str) -> list[float]:
        buckets = [0.0] * self.dimension
        words = text.lower().split()
        if not words:
            return buckets
        for word in words:
            digest = hashlib.sha256(word.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            buckets[idx] += sign
        norm = math.sqrt(sum(value * value for value in buckets)) or 1.0
        return [value / norm for value in buckets]


class OpenAIEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, model: str, dimension: int) -> None:
        self.model = model
        self.provider_name = "openai"
        self.model_name = model
        self.dimension = dimension
        self.api_key = os.environ.get("OPENAI_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is required for openai embeddings")

    def embed(self, text: str) -> list[float]:
        response = httpx.post(
            "https://api.openai.com/v1/embeddings",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"model": self.model, "input": text, "dimensions": self.dimension},
            timeout=30,
        )
        response.raise_for_status()
        vector = response.json()["data"][0]["embedding"]
        return self.validate(vector)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        response = httpx.post(
            "https://api.openai.com/v1/embeddings",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"model": self.model, "input": texts, "dimensions": self.dimension},
            timeout=60,
        )
        response.raise_for_status()
        rows = sorted(response.json()["data"], key=lambda row: row["index"])
        return [self.validate(row["embedding"]) for row in rows]


class OllamaEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, base_url: str, model: str, dimension: int) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.provider_name = "ollama"
        self.model_name = model
        self.dimension = dimension

    def embed(self, text: str) -> list[float]:
        response = httpx.post(
            f"{self.base_url}/api/embed",
            json={"model": self.model, "input": text},
            timeout=60,
        )
        response.raise_for_status()
        vector = response.json()["embeddings"][0]
        return self.validate(vector)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        response = httpx.post(
            f"{self.base_url}/api/embed",
            json={"model": self.model, "input": texts},
            timeout=120,
        )
        response.raise_for_status()
        return [self.validate(vector) for vector in response.json()["embeddings"]]


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "hash":
        return HashEmbeddingProvider(settings.embedding_dimension)
    if settings.embedding_provider == "openai":
        return OpenAIEmbeddingProvider(
            settings.resolved_embedding_model, settings.embedding_dimension
        )
    if settings.embedding_provider == "ollama":
        return OllamaEmbeddingProvider(
            settings.ollama_url,
            settings.resolved_embedding_model,
            settings.embedding_dimension,
        )
    raise ValueError(f"unsupported embedding provider: {settings.embedding_provider}")
