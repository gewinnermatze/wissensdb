import math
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


class OllamaQwen3Reranker:
    enabled = True
    instruction = "Given a search query, retrieve relevant passages that answer the query"
    prefix = (
        '<|im_start|>system\nJudge whether the Document meets the requirements based on the '
        'Query and the Instruct provided. Note that the answer can only be "yes" or "no".'
        "<|im_end|>\n<|im_start|>user\n"
    )
    suffix = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"

    def __init__(self, url: str, model: str, timeout: float) -> None:
        self.url = url
        self.model = model
        self.timeout = timeout

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankResult]:
        results = [
            RerankResult(index=index, score=self._score(query, document))
            for index, document in enumerate(documents)
        ]
        return sorted(results, key=lambda result: result.score, reverse=True)[:top_n]

    def _score(self, query: str, document: str) -> float:
        pair = (
            f"<Instruct>: {self.instruction}\n<Query>: {query}\n<Document>: {document}"
        )
        response = httpx.post(
            self.url,
            json={
                "model": self.model,
                "prompt": f"{self.prefix}{pair}{self.suffix}",
                "raw": True,
                "stream": False,
                "logprobs": True,
                "top_logprobs": 20,
                "options": {"temperature": 0, "num_predict": 1},
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        rows = response.json().get("logprobs", [])
        candidates = rows[0].get("top_logprobs", []) if rows else []
        by_token = {row["token"]: float(row["logprob"]) for row in candidates}
        floor = min(by_token.values(), default=-20.0) - 10.0
        yes_logprob = by_token.get("yes", floor)
        no_logprob = by_token.get("no", floor)
        delta = max(-60.0, min(60.0, no_logprob - yes_logprob))
        return 1.0 / (1.0 + math.exp(delta))


def build_reranker(settings: Settings) -> Reranker:
    provider = settings.reranker_provider.lower()
    if provider in {"", "none"}:
        return NoopReranker()
    if not settings.reranker_model:
        raise RuntimeError("WISSENSDB_RERANKER_MODEL is required when reranking is enabled")
    if provider == "ollama":
        url = settings.reranker_url or f"{settings.ollama_url.rstrip('/')}/api/generate"
        return OllamaQwen3Reranker(
            url=url,
            model=settings.reranker_model,
            timeout=settings.reranker_timeout_seconds,
        )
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
