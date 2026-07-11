import httpx

from wissensdb.config import Settings
from wissensdb.rerankers import (
    HttpReranker,
    NoopReranker,
    OllamaQwen3Reranker,
    build_reranker,
)


def test_builds_noop_reranker_by_default():
    reranker = build_reranker(Settings())
    assert isinstance(reranker, NoopReranker)
    assert not reranker.enabled


def test_http_reranker_uses_common_response_shape(monkeypatch):
    request = {}

    def fake_post(url, headers, json, timeout):
        request.update(url=url, headers=headers, json=json, timeout=timeout)
        return httpx.Response(
            200,
            json={"results": [{"index": 1, "relevance_score": 0.9}]},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    reranker = HttpReranker("https://reranker.example/v2/rerank", "model", "secret", 3)

    results = reranker.rerank("query", ["first", "second"], 1)

    assert results[0].index == 1
    assert request["headers"] == {"Authorization": "Bearer secret"}
    assert request["json"]["documents"] == ["first", "second"]


def test_ollama_qwen3_reranker_uses_yes_no_logprobs(monkeypatch):
    responses = iter(
        [
            {"logprobs": [{"top_logprobs": [
                {"token": "yes", "logprob": -0.2},
                {"token": "no", "logprob": -3.0},
            ]}]},
            {"logprobs": [{"top_logprobs": [
                {"token": "yes", "logprob": -4.0},
                {"token": "no", "logprob": -0.1},
            ]}]},
        ]
    )

    def fake_post(url, json, timeout):
        assert url == "http://ollama:11434/api/generate"
        assert json["raw"] is True
        assert json["logprobs"] is True
        return httpx.Response(
            200,
            json=next(responses),
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    reranker = OllamaQwen3Reranker(
        "http://ollama:11434/api/generate", "qwen3-reranker", 5
    )

    results = reranker.rerank("capital", ["Paris", "Bananas"], 2)

    assert [result.index for result in results] == [0, 1]
    assert results[0].score > results[1].score
