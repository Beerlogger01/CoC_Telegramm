import os

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REQUIRED_SETTINGS = {
    "TELEGRAM_BOT_TOKEN": "telegram_bot_token",
    "BACKEND_URL": "backend_url",
    "BINDINGS_DB_PATH": "bindings_db_path",
}
SENSITIVE_ENV_VARS = {"TELEGRAM_BOT_TOKEN"}
LOGGED_ENV_VARS = (
    "TELEGRAM_BOT_TOKEN",
    "BACKEND_URL",
    "BINDINGS_DB_PATH",
    "CLAN_GROUP_ID",
    "INVITE_TTL_MINUTES",
    "ENFORCE_CLAN_MEMBERSHIP",
    "COC_CLAN_TAG",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False)

    telegram_bot_token: str | None = None
    backend_url: str = "http://backend:8000"
    request_timeout_seconds: int = 30
    widgets_enabled: bool = False
    clan_sync_auto: bool = False
    clan_sync_delay_hours: int = 24
    invite_leader: bool = True
    invite_coleader: bool = True
    invite_elder: bool = False
    invite_member: bool = False
    debug: bool = False
    bindings_db_path: str = "/data/bindings.db"
    clan_group_id: int | None = None
    invite_ttl_minutes: int = 10
    enforce_clan_membership: bool = False
    require_player_verification: bool = True
    coc_clan_tag: str | None = None
    war_results_enabled: bool = True
    war_reminder_enabled: bool = True
    war_reminder_window_hours: int = 4
    war_reminder_interval_minutes: int = 15
    lex_coc_tag: str | None = None
    ai_enabled: bool = False
    ai_private_enabled: bool = True
    ai_group_enabled: bool = False
    ai_base_url: str = ""
    ai_model: str = ""
    ai_api_key: SecretStr = Field(default=SecretStr(""), exclude=True)
    ai_system_prompt: str = Field(default="", repr=False, exclude=True)
    ai_profanity_level: int = Field(default=2, ge=0, le=3)
    ai_timeout_seconds: int = Field(default=180, ge=1, le=600)
    ai_history_limit: int = Field(default=6, ge=0, le=12)
    ai_context_chars: int = Field(default=10000, ge=2000, le=24000)
    ai_requests_per_minute: int = Field(default=8, ge=1, le=60)
    ai_max_parallel: int = Field(default=2, ge=1, le=10)
    ai_temperature: float | None = Field(default=None, ge=0, le=2)
    ai_voice_enabled: bool = False
    ai_tts_enabled: bool = False
    ai_voice_terms: str = ""
    ai_speech_url: str = ""
    ai_speech_api_key: SecretStr = Field(default=SecretStr(""), exclude=True)
    ai_max_tokens: int = Field(default=500, ge=32, le=4096)
    ai_tools_enabled: bool = True

    @field_validator("clan_group_id", mode="before")
    @classmethod
    def parse_clan_group_id(cls, value: object) -> int | None:
        if value is None:
            return None
        if isinstance(value, str):
            if not value.strip():
                return None
            try:
                return int(value)
            except ValueError:
                return None
        if isinstance(value, int):
            return value
        return None

settings = Settings()


def mask_value(value: str | None) -> str:
    if value is None:
        return "<unset>"
    text = str(value)
    if not text.strip():
        return "<empty>"
    return "***"


def describe_value(value: str | None, *, sensitive: bool = False) -> str:
    if sensitive:
        return mask_value(value)
    if value is None:
        return "<unset>"
    text = str(value)
    if not text.strip():
        return "<empty>"
    return text


def env_snapshot() -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for key in LOGGED_ENV_VARS:
        raw = os.getenv(key)
        snapshot[key] = describe_value(raw, sensitive=key in SENSITIVE_ENV_VARS)
    return snapshot


def settings_snapshot() -> dict[str, str]:
    return {
        "telegram_bot_token": mask_value(settings.telegram_bot_token),
        "backend_url": describe_value(settings.backend_url),
        "bindings_db_path": describe_value(settings.bindings_db_path),
        "clan_group_id": describe_value(
            str(settings.clan_group_id) if settings.clan_group_id is not None else None
        ),
        "invite_ttl_minutes": describe_value(str(settings.invite_ttl_minutes)),
        "enforce_clan_membership": describe_value(str(settings.enforce_clan_membership)),
        "coc_clan_tag": describe_value(settings.coc_clan_tag),
        "war_reminder_enabled": describe_value(str(settings.war_reminder_enabled)),
    }


def validate_settings() -> list[str]:
    errors: list[str] = []
    for env_name, field in REQUIRED_SETTINGS.items():
        env_value = os.getenv(env_name)
        value = getattr(settings, field)
        if env_value is None or not str(env_value).strip():
            errors.append(
                f"{env_name} is required (raw={describe_value(env_value, sensitive=env_name in SENSITIVE_ENV_VARS)})"
            )
            continue
        if value is None or (isinstance(value, str) and not value.strip()):
            errors.append(
                f"{env_name} is invalid (raw={describe_value(env_value, sensitive=env_name in SENSITIVE_ENV_VARS)}, parsed={describe_value(str(value), sensitive=env_name in SENSITIVE_ENV_VARS)})"
            )
    if settings.enforce_clan_membership:
        env_value = os.getenv("COC_CLAN_TAG")
        if env_value is None or not str(env_value).strip():
            errors.append(
                f"COC_CLAN_TAG is required when ENFORCE_CLAN_MEMBERSHIP=true (raw={describe_value(env_value)})"
            )
    raw_group_id = os.getenv("CLAN_GROUP_ID")
    if raw_group_id is not None and str(raw_group_id).strip() and settings.clan_group_id is None:
        errors.append(
            f"CLAN_GROUP_ID must be an integer (raw={describe_value(raw_group_id)})"
        )
    return errors
