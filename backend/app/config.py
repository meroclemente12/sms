from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-only-insecure-secret-change-me-in-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # "production" turns on the safety checks below. Render sets it in render.yaml.
    environment: str = "development"
    # The API's own login. In production this is the limited banahaw_app login, which
    # cannot bypass row-level security (docs/deploy.md, "Separate database logins").
    database_url: str = "postgresql+psycopg://banahaw:banahaw@localhost:5432/banahaw"
    # The database owner, used only for migrations and the command-line tools (creating a
    # spa, loading a menu, the demo). Empty: the same as database_url.
    owner_database_url: str = ""
    slot_step_min: int = 15
    # Set a long random value in production (e.g. `openssl rand -hex 32`).
    jwt_secret: str = DEV_JWT_SECRET
    access_token_hours: int = 12
    # Comma-separated origins allowed to call the API from a browser.
    cors_origins: str = "http://localhost:5173"

    # Photos and PDFs attached to payments and ledger entries (see app.storage).
    # "r2": a private Cloudflare R2 bucket (production). "local": files on this server's
    # disk under local_storage_dir (development and Docker only; Render's disk is wiped on
    # each deploy). "off": no attachments. "auto" (default): r2 once the R2_* settings are
    # filled in; otherwise local, except in production, where it is off.
    storage_backend: str = "auto"
    local_storage_dir: str = "./uploads"
    # Where the browser reaches this API, for local upload / view links.
    public_api_url: str = "http://localhost:8000"
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""

    @field_validator("database_url", "owner_database_url")
    @classmethod
    def use_psycopg_driver(cls, url: str) -> str:
        """Accept the plain connection string Neon and Render show
        (postgres://... or postgresql://...) and use the psycopg 3 driver for it."""
        if not url:
            return url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url

    @property
    def owner_url(self) -> str:
        return self.owner_database_url or self.database_url

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @model_validator(mode="after")
    def pick_storage(self) -> "Settings":
        self.storage_backend = self.storage_backend.strip().lower() or "off"
        if self.storage_backend == "auto":
            if self.r2_bucket:
                self.storage_backend = "r2"
            else:
                self.storage_backend = "off" if self.is_production else "local"
        if self.storage_backend not in ("r2", "local", "off"):
            raise ValueError("STORAGE_BACKEND must be r2, local, off or auto")
        if self.storage_backend == "r2" and not all(
            (self.r2_account_id, self.r2_access_key_id, self.r2_secret_access_key, self.r2_bucket)
        ):
            raise ValueError(
                "R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY and R2_BUCKET must be set"
            )
        return self

    @model_validator(mode="after")
    def check_production(self) -> "Settings":
        if not self.is_production:
            return self
        if self.jwt_secret == DEV_JWT_SECRET or len(self.jwt_secret) < 32:
            raise ValueError("JWT_SECRET must be set to a random value of 32+ characters")
        if self.storage_backend == "local":
            # Files on Render's disk would be lost on the next deploy.
            raise ValueError("STORAGE_BACKEND cannot be local in production; use r2 or off")
        return self


settings = Settings()
