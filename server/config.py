from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]  # VHarness/


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_prefix="VH_", extra="ignore")

    # --- LLM (any Anthropic-Messages-compatible endpoint: vLLM, LiteLLM, Anthropic) ---
    llm_base_url: str = "http://127.0.0.1:9000"
    llm_api_key: str = "none"
    # The endpoint should serve its model under claude-* aliases, so Claude Code's own model names resolve.
    llm_model: str = "claude-sonnet-4-6"
    llm_small_model: str = "claude-haiku-4-5-20251001"

    # --- server ---
    host: str = "127.0.0.1"
    port: int = 8000
    jwt_secret: str = "change-me-in-.env"
    jwt_expire_hours: int = 24 * 7
    allow_register: bool = True
    # built-in admin, created on first start when no admin exists
    admin_username: str = "admin"
    admin_password: str = "admin"

    # --- storage: everything the server writes lives under data_dir ---
    #   data/vharness.db      database
    #   data/claude_home/     per-user Claude Code state (session transcripts for resume)
    #   data/workspaces/      per-conversation working folders (users' files)
    data_dir: Path = ROOT / "data"
    database_url: str = ""  # default: sqlite under data_dir
    plugins_dir: Path = ROOT / "plugins"  # platform plugins (skills) shared by all users

    # --- agent limits ---
    max_turns: int = 40
    max_sessions_per_user: int = 3
    session_idle_minutes: int = 15
    permission_timeout_seconds: int = 600

    # --- email (send_email tool) ---
    smtp_host: str = ""  # empty = feature disabled
    smtp_port: int = 587
    smtp_security: str = "starttls"  # starttls | ssl | none
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_from_name: str = "VHarness"
    smtp_allowed_domains: str = ""  # e.g. "company.com,partner.com"; empty = any

    @property
    def workspaces_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite+aiosqlite:///{(self.data_dir / 'vharness.db').as_posix()}"


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.workspaces_dir.mkdir(parents=True, exist_ok=True)
