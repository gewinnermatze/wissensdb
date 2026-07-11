from functools import lru_cache
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WISSENSDB_", env_file=".env", extra="ignore")

    env: str = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8080
    projects_config: str | None = None
    database_url: str | None = None
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "wissensdb"
    postgres_user: str = "wissensdb"
    postgres_password: str = "change-me"
    embedding_provider: str = "hash"
    embedding_dimension: int = 768
    embedding_model: str | None = None
    embedding_batch_size: int = Field(default=50, ge=1, le=500)
    agent_tokens: str = Field(
        default="agent-token-reader:reader-agent:reader,"
        "agent-token-contributor:coding-agent:contributor"
    )
    openai_embedding_model: str = "text-embedding-3-small"
    ollama_url: str = "http://ollama:11434"
    ollama_embedding_model: str = "nomic-embed-text-v2-moe"
    reranker_provider: str = "none"
    reranker_model: str | None = None
    reranker_url: str | None = None
    reranker_api_key: str = ""
    reranker_candidate_limit: int = Field(default=30, ge=1, le=100)
    reranker_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    @property
    def resolved_embedding_model(self) -> str:
        if self.embedding_model:
            return self.embedding_model
        if self.embedding_provider == "openai":
            return self.openai_embedding_model
        if self.embedding_provider == "ollama":
            return self.ollama_embedding_model
        return f"hash-{self.embedding_dimension}"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password)
        host = self.postgres_host
        database = quote_plus(self.postgres_db)
        return f"postgresql+psycopg://{user}:{password}@{host}:{self.postgres_port}/{database}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
