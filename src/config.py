from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # LLM selection. LLM_PROVIDER names a profile in LLM_PROVIDERS_FILE (see
    # config/llm-providers.example.yaml); its key comes from the env var the profile names.
    # Nothing set = offline deterministic model.
    llm_provider: str = ""
    llm_providers_file: str = ""
    # Legacy single endpoint, used only when LLM_PROVIDER is empty and all three are set.
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    # Placeholder only — supply a real value via env/Secret.
    database_url: str = "postgresql://user:password@localhost:5432/havcon"

    k8s_mcp_url: str = "http://localhost:8080/sse"
    opencost_mcp_url: str = "http://localhost:9003/mcp"
    opencost_api_url: str = "http://localhost:9003"

    # New HAVCON_* names with one-release backward compatibility for KUBENIVARAK_*.
    havcon_cluster: str = Field(
        default="simulated",
        validation_alias=AliasChoices("HAVCON_CLUSTER", "KUBENIVARAK_CLUSTER"),
    )  # simulated|kubernetes
    havcon_cost: str = Field(
        default="simulated",
        validation_alias=AliasChoices("HAVCON_COST", "KUBENIVARAK_COST"),
    )  # simulated|opencost
    havcon_store: str = Field(
        default="auto",
        validation_alias=AliasChoices("HAVCON_STORE", "KUBENIVARAK_STORE"),
    )  # auto|postgres|memory
    havcon_allow_unsigned: int = Field(
        default=0,
        validation_alias=AliasChoices("HAVCON_ALLOW_UNSIGNED", "KUBENIVARAK_ALLOW_UNSIGNED"),
    )

    watcher_cooldown_seconds: int = 900
    # Comma-separated. Empty = watch every namespace except the protected ones.
    havcon_watch_namespaces: str = ""

    # --- Approval policy -------------------------------------------------
    # HAVCON_PROD=1 marks production: fixes need a human approval. Anything else,
    # INCLUDING THE FLAG BEING UNSET, auto-applies fixes. See src/policy.py.
    havcon_prod: int = Field(default=0, validation_alias=AliasChoices("HAVCON_PROD"))
    havcon_protected_namespaces: str = "kube-system,kube-public,kube-node-lease,argocd,havcon,local-path-storage"
    havcon_autoheal_max_per_hour: int = 1  # blast-radius limit per workload
    # After an auto-applied fix, wait up to this long for the workload to become healthy; if it
    # does not, the change is reverted. 0 = do not verify (the outcome is recorded as not_verified).
    havcon_verify_wait_seconds: float = 600.0
    havcon_verify_poll_seconds: float = 10.0
    # The workload must stay healthy, with no new restarts, this long before the fix counts as verified.
    havcon_verify_stable_seconds: float = 60.0
    # Upper bound on the single, tool-free LLM call that writes the incident report.
    havcon_report_timeout_seconds: float = 60.0

    # --- Remediation planning ---------------------------------------------
    havcon_max_memory_limit_mib: int = 4096
    havcon_memory_usd_per_gib_month: float = 3.0
    havcon_rollback_window_minutes: int = 60  # only roll back a revision this recent

    # Dry-run: log the Slack message / PR diff instead of sending. Also implied
    # when the corresponding credentials are absent.
    havcon_dry_run: int = 0
    # Directory holding a checkout of the GitOps repo, used by the dry-run PR renderer.
    havcon_gitops_local_dir: str = ""
    # Commit remediations straight into the local GitOps checkout and push it (used for
    # Argo CD-managed workloads in auto mode, where a direct patch would be reverted).
    havcon_gitops_push: int = 0
    # Manifest location inside the GitOps repo, after the optional GITHUB_ENV_DIR prefix.
    github_manifest_path: str = "{workload}/deployment.yaml"
    slack_approver_ids: str = ""  # comma-separated Slack user ids allowed to approve; empty = anyone

    slack_bot_token: str = ""
    slack_signing_secret: str = ""
    slack_alert_channel: str = Field(
        default="#havcon-alerts",
        validation_alias=AliasChoices("SLACK_ALERT_CHANNEL", "KUBENIVARAK_SLACK_ALERT_CHANNEL"),
    )

    github_token: str = ""
    github_repo: str = ""
    github_base_branch: str = "main"
    github_env_dir: str = ""  # optional prefix in the GitOps repo, e.g. envs/prod


settings = Settings()
