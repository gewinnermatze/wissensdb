from dataclasses import dataclass
from typing import Protocol

import httpx

from wissensdb.config import Settings


@dataclass(frozen=True)
class RerankResult:
    index: int
    score: float


class Reranker(Protocol):
    enabled: bool

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankResult]: ...


class NoopReranker:
    enabled = False

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankResult]:
        return [RerankResult(index=index, score=0.0) for index in range(min(top_n, len(documents)))]


class HttpReranker:
    enabled = True

    def __init__(self, url: str, model: str, api_key: str, timeout: float) -> None:
        self.url = url
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankResult]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = httpx.post(
            self.url,
            headers=headers,
            json={"model": self.model, "query": query, "documents": documents, "top_n": top_n},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return [
            RerankResult(index=int(row["index"]), score=float(row["relevance_score"]))
            for row in response.json()["results"]
        ]


def build_reranker(settings: Settings) -> Reranker:
    provider = settings.reranker_provider.lower()
    if provider in {"", "none"}:
        return NoopReranker()
    if not settings.reranker_model:
        raise RuntimeError("WISSENSDB_RERANKER_MODEL is required when reranking is enabled")
    if provider == "cohere":
        url = settings.reranker_url or "https://api.cohere.com/v2/rerank"
    elif provider in {"http", "openai_compatible"}:
        if not settings.reranker_url:
            raise RuntimeError("WISSENSDB_RERANKER_URL is required for the HTTP reranker")
        url = settings.reranker_url
    else:
        raise ValueError(f"unsupported reranker provider: {settings.reranker_provider}")
    return HttpReranker(
        url=url,
        model=settings.reranker_model,
        api_key=settings.reranker_api_key,
        timeout=settings.reranker_timeout_seconds,
    )
