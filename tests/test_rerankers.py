import httpx

from wissensdb.config import Settings
from wissensdb.rerankers import HttpReranker, NoopReranker, build_reranker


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
