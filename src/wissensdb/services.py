import hashlib

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from wissensdb.auth import AgentIdentity
from wissensdb.embeddings import EmbeddingProvider
from wissensdb.enums import HIGH_RISK_TYPES, AgentRole, KnowledgeStatus
from wissensdb.models import KnowledgeItem
from wissensdb.repositories import KnowledgeRepository, source_from_item
from wissensdb.rerankers import NoopReranker, Reranker
from wissensdb.schemas import KnowledgeOut, KnowledgeWrite, QueryRequest, QueryResponse, Scope


class GuardrailError(ValueError):
    pass


class KnowledgeService:
    def __init__(
        self,
        repository: KnowledgeRepository,
        embeddings: EmbeddingProvider,
        reranker: Reranker | None = None,
        reranker_candidate_limit: int = 30,
    ) -> None:
        self.repository = repository
        self.embeddings = embeddings
        self.reranker = reranker or NoopReranker()
        self.reranker_candidate_limit = reranker_candidate_limit

    def create_project(self, slug: str, name: str, description: str | None = None):
        try:
            return self.repository.create_project(slug, name, description)
        except IntegrityError as exc:
            raise GuardrailError(f"project already exists: {slug}") from exc

    def create_repo(
        self,
        project_slug: str,
        slug: str,
        name: str,
        path: str | None = None,
        default_area: str | None = None,
    ):
        try:
            return self.repository.create_repo(project_slug, slug, name, path, default_area)
        except IntegrityError as exc:
            raise GuardrailError(f"repo already exists in project {project_slug}: {slug}") from exc

    def query(self, request: QueryRequest, agent: AgentIdentity) -> QueryResponse:
        agent.require(AgentRole.READER)
        scope = Scope(project=request.project, repo=request.repo, area=request.area)
        project, repo = self.repository.resolve_scope(scope)
        profile = self.repository.get_active_embedding_profile()
        if profile is not None and profile.fingerprint != self.embeddings.fingerprint:
            raise RuntimeError(
                "configured embedding model is not active; automatic reindex must finish first"
            )
        query_vector = self.embeddings.embed(request.query)
        candidate_limit = (
            min(100, max(request.limit, self.reranker_candidate_limit))
            if self.reranker.enabled
            else request.limit
        )
        vector_hits = self.repository.vector_search(
            project.id,
            repo.id,
            request.area,
            query_vector,
            candidate_limit,
            include_needs_review=request.include_needs_review,
            profile=profile,
        )
        if vector_hits:
            vector_hits = self._rerank(request.query, vector_hits, request.limit)
            items = [hit.item for hit in vector_hits]
            score_by_id = {hit.item.id: hit.score for hit in vector_hits}
        else:
            items = self.repository.fallback_search(
                project.id,
                repo.id,
                request.area,
                request.query,
                request.limit,
                request.include_needs_review,
            )
            score_by_id = {}
        knowledge = [item_to_out(item, request.project, request.repo) for item in items]
        self.repository.audit(
            "knowledge.query",
            agent.agent_id,
            agent.role,
            project_id=project.id,
            repo_id=repo.id,
            detail={"query": request.query, "hits": len(knowledge)},
        )
        self.repository.commit()
        return QueryResponse(
            scope=scope,
            hits=[{"item": item, "score": score_by_id.get(item.id)} for item in knowledge],
            context=render_context(knowledge, request.token_budget),
        )

    def write(self, write: KnowledgeWrite, agent: AgentIdentity) -> KnowledgeOut:
        agent.require(AgentRole.CONTRIBUTOR)
        status = choose_status(write, agent)
        project, repo = self.repository.resolve_scope(write.scope)
        text = f"{write.title}\n\n{write.content}"
        embedding = self.embeddings.embed(text)
        profile = self.repository.get_active_embedding_profile()
        legacy_embedding = embedding if profile is None else None
        item = self.repository.upsert_item(
            write,
            status,
            actor=agent.agent_id,
            embedding=legacy_embedding,
        )
        if profile is not None and profile.fingerprint == self.embeddings.fingerprint:
            self.repository.upsert_profile_embedding(
                item,
                profile.id,
                embedding,
                hashlib.md5(text.encode()).hexdigest(),
            )
        self.repository.audit(
            "knowledge.upsert",
            agent.agent_id,
            agent.role,
            project_id=project.id,
            repo_id=repo.id,
            item_id=item.id,
            detail={"status": status.value, "confidence": write.confidence},
        )
        self.repository.commit()
        return item_to_out(item, write.scope.project, write.scope.repo)

    def mark_stale(self, item_id: int, agent: AgentIdentity) -> KnowledgeOut:
        agent.require(AgentRole.CONTRIBUTOR)
        item = self.repository.set_status(item_id, KnowledgeStatus.STALE, agent.agent_id)
        project_slug, repo_slug = self.repository.get_scope_slugs(item.project_id, item.repo_id)
        self.repository.audit(
            "knowledge.mark_stale",
            agent.agent_id,
            agent.role,
            project_id=item.project_id,
            repo_id=item.repo_id,
            item_id=item.id,
        )
        self.repository.commit()
        return item_to_out(item, project_slug=project_slug, repo_slug=repo_slug)

    def archive(self, item_id: int, agent: AgentIdentity) -> KnowledgeOut:
        agent.require(AgentRole.MAINTAINER)
        item = self.repository.set_status(item_id, KnowledgeStatus.ARCHIVED, agent.agent_id)
        project_slug, repo_slug = self.repository.get_scope_slugs(item.project_id, item.repo_id)
        self.repository.audit(
            "knowledge.archive",
            agent.agent_id,
            agent.role,
            project_id=item.project_id,
            repo_id=item.repo_id,
            item_id=item.id,
        )
        self.repository.commit()
        return item_to_out(item, project_slug=project_slug, repo_slug=repo_slug)

    def reindex_scope(
        self,
        scope: Scope,
        agent: AgentIdentity,
        include_inactive: bool = False,
    ) -> int:
        agent.require(AgentRole.MAINTAINER)
        project, repo = self.repository.resolve_scope(scope)
        items = self.repository.list_items_for_scope(
            project.id,
            repo.id,
            area=scope.area,
            include_inactive=include_inactive,
        )
        for item in items:
            embedding = self.embeddings.embed(f"{item.title}\n\n{item.content}")
            self.repository.update_embedding(item, embedding, agent.agent_id)
        self.repository.audit(
            "knowledge.reindex",
            agent.agent_id,
            agent.role,
            project_id=project.id,
            repo_id=repo.id,
            detail={
                "area": scope.area,
                "items": len(items),
                "include_inactive": include_inactive,
            },
        )
        self.repository.commit()
        return len(items)

    def ensure_embedding_profile(self, batch_size: int = 50) -> int:
        """Build and atomically activate the configured model profile.

        Commits every batch so a container restart resumes instead of starting over.
        This method is intended to run before the API accepts traffic.
        """
        self.repository.acquire_reindex_lock()
        try:
            profile = self.repository.get_or_create_embedding_profile(
                self.embeddings.fingerprint,
                self.embeddings.provider_name,
                self.embeddings.model_name,
                self.embeddings.dimension,
            )
            active = self.repository.get_active_embedding_profile()
            if active is not None and active.id == profile.id and profile.status == "active":
                if not self.repository.list_items_missing_embedding(profile.id, 1):
                    self._ensure_profile_index(profile.id, profile.dimension)
                    self.repository.commit()
                    return 0

            processed = 0
            while True:
                items = self.repository.list_items_missing_embedding(profile.id, batch_size)
                if not items:
                    break
                texts = [f"{item.title}\n\n{item.content}" for item in items]
                vectors = self.embeddings.embed_batch(texts)
                if len(vectors) != len(items):
                    raise RuntimeError(
                        f"embedding provider returned {len(vectors)} vectors for {len(items)} items"
                    )
                for item, text, vector in zip(items, texts, vectors, strict=True):
                    self.repository.upsert_profile_embedding(
                        item,
                        profile.id,
                        vector,
                        hashlib.md5(text.encode()).hexdigest(),
                    )
                processed += len(items)
                self.repository.refresh_profile_counts(profile)
                self.repository.commit()

            self.repository.refresh_profile_counts(profile)
            if profile.indexed_items < profile.total_items:
                raise RuntimeError(
                    f"embedding profile incomplete: {profile.indexed_items}/{profile.total_items}"
                )
            self._ensure_profile_index(profile.id, profile.dimension)
            self.repository.activate_embedding_profile(profile)
            self.repository.audit(
                "embedding_profile.activate",
                "container-startup",
                AgentRole.MAINTAINER,
                detail={
                    "profile": profile.fingerprint,
                    "provider": profile.provider,
                    "model": profile.model,
                    "dimension": profile.dimension,
                    "items": profile.indexed_items,
                },
            )
            self.repository.commit()
            return processed
        except Exception as exc:
            if "profile" in locals():
                profile.status = "failed"
                profile.last_error = str(exc)[:2000]
                self.repository.commit()
            raise
        finally:
            self.repository.release_reindex_lock()

    def _ensure_profile_index(self, profile_id: int, dimension: int) -> None:
        session = self.repository.session
        if not session.bind or session.bind.dialect.name != "postgresql":
            return
        vector_type = "halfvec" if dimension > 2000 else "vector"
        index_name = f"ix_knowledge_embeddings_profile_{profile_id}_hnsw"
        session.execute(
            text(
                f"""
                CREATE INDEX IF NOT EXISTS {index_name}
                ON knowledge_embeddings
                USING hnsw ((embedding::{vector_type}({dimension})) {vector_type}_cosine_ops)
                WHERE profile_id = {int(profile_id)}
                """
            )
        )

    def _rerank(self, query: str, hits, limit: int):
        if not self.reranker.enabled or len(hits) < 2:
            return hits[:limit]
        documents = [f"{hit.item.title}\n\n{hit.item.content}" for hit in hits]
        try:
            results = self.reranker.rerank(query, documents, min(limit, len(hits)))
            valid = [result for result in results if 0 <= result.index < len(hits)]
            if not valid:
                return hits[:limit]
            return [hits[result.index] for result in valid[:limit]]
        except Exception:
            return hits[:limit]


def choose_status(write: KnowledgeWrite, agent: AgentIdentity) -> KnowledgeStatus:
    if not write.scope.project or not write.scope.repo:
        raise GuardrailError("writes require explicit project and repo scope")
    if not write.source.source_type or not write.source.source_ref:
        raise GuardrailError("writes require source_type and source_ref")
    if write.confidence < 0.45:
        return KnowledgeStatus.NEEDS_REVIEW
    if write.type in HIGH_RISK_TYPES and agent.role != AgentRole.MAINTAINER:
        return KnowledgeStatus.NEEDS_REVIEW
    return KnowledgeStatus.ACTIVE


def item_to_out(item: KnowledgeItem, project_slug: str, repo_slug: str) -> KnowledgeOut:
    return KnowledgeOut(
        id=item.id,
        scope=Scope(
            project=project_slug or str(item.project_id),
            repo=repo_slug or str(item.repo_id),
            area=item.area,
        ),
        type=item.type,
        status=item.status,
        title=item.title,
        content=item.content,
        confidence=item.confidence,
        source=source_from_item(item),
        created_by=item.created_by,
        updated_by=item.updated_by,
        version=item.version,
    )


def render_context(items: list[KnowledgeOut], token_budget: int) -> str:
    char_budget = token_budget * 4
    blocks: list[str] = []
    used = 0
    for item in items:
        source = item.source.path or item.source.source_ref
        lines = ""
        if item.source.line_start:
            lines = f":{item.source.line_start}"
            if item.source.line_end and item.source.line_end != item.source.line_start:
                lines += f"-{item.source.line_end}"
        block = (
            f"[{item.type.value} #{item.id} {item.status.value} confidence={item.confidence:.2f}]\n"
            f"Title: {item.title}\n"
            f"Source: {source}{lines}\n"
            f"{item.content.strip()}\n"
        )
        if used + len(block) > char_budget:
            break
        blocks.append(block)
        used += len(block)
    return "\n---\n".join(blocks)
