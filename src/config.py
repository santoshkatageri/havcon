from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openai_api_key: str = ""
    openai_model: str = "gpt-4o"
    database_url: str = "postgresql://kubenivarak:kubenivarak@localhost:5432/kubenivarak"

    k8s_mcp_url: str = "http://localhost:8080/sse"
    opencost_mcp_url: str = "http://localhost:9003/mcp"
    opencost_api_url: str = "http://localhost:9003"

    kubenivarak_cluster: str = Field(default="simulated")  # simulated|kubernetes
    kubenivarak_cost: str = Field(default="simulated")  # simulated|opencost
    kubenivarak_store: str = Field(default="auto")  # auto|postgres|memory
    kubenivarak_allow_unsigned: int = 0

    watcher_cooldown_seconds: int = 900

    slack_bot_token: str = ""
    slack_signing_secret: str = ""
    slack_alert_channel: str = "#kubenivarak-alerts"

    github_token: str = ""
    github_repo: str = ""
    github_base_branch: str = "main"
    github_env_dir: str = ""  # optional prefix in the GitOps repo, e.g. envs/prod-aws


settings = Settings()
