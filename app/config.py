from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Настройки приложения (переменные окружения или .env)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    gemini_api_key: str = ""
    model_interpreter: str = "gemini-3.5-flash-lite"
    model_narrator: str = "gemini-3.5-flash-lite"
    ai_timeout_s: int = 20
    ai_attempt_timeout_s: float = 4.0
    ai_interpret_deadline_s: float = 12.0
    ai_narrate_deadline_s: float = 15.0

    ai_requests_per_minute: int = 15
    ai_items_per_scene: int = 3
    ai_parse_tokens_base: int = 260
    ai_parse_tokens_per_player: int = 200
    ai_narrate_tokens_base: int = 300
    ai_narrate_tokens_per_player: int = 170

    groq_api_key: str = ""
    model_groq_interpreter: str = "qwen/qwen3.8-27b"
    model_groq_narrator: str = "qwen/qwen3.8-27b"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    ai_providers: str = "gemini,groq"

    host: str = "0.0.0.0"
    port: int = 8000
    dev: int = 0

    database_url: str = f"sqlite+aiosqlite:///{ROOT_DIR / 'data' / 'saga.db'}"

    dice_seed: int | None = None

    @field_validator("dice_seed", mode="before")
    @classmethod
    def empty_str_to_none(cls, v):
        if v in ("", None):
            return None
        return int(v)

    @staticmethod
    def _has_key(value: str) -> bool:
        return bool(value.strip()) and value.strip() not in ("your_key_here", "changeme")

    @property
    def gemini_enabled(self) -> bool:
        return self._has_key(self.gemini_api_key)

    @property
    def groq_enabled(self) -> bool:
        return self._has_key(self.groq_api_key)

    @property
    def provider_order(self) -> list[str]:
        """Провайдеры с ключами в заданном порядке."""
        enabled = {"gemini": self.gemini_enabled, "groq": self.groq_enabled}
        order = [p.strip().lower() for p in self.ai_providers.split(",") if p.strip()]
        return [p for p in order if enabled.get(p)]

    @property
    def ai_failover_budget_s(self) -> float:
        """Сколько FailoverClient тратит на всю цепочку провайдеров: меньше обоих внешних сроков с запасом в 2 с."""
        return max(2.0, min(self.ai_interpret_deadline_s, self.ai_narrate_deadline_s) - 2.0)

    @property
    def ai_enabled(self) -> bool:
        return bool(self.provider_order)


settings = Settings()
