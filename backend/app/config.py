"""Environment-driven application configuration."""

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and optional .env file."""

    app_name: str = Field(default="nirikshan-voice-agent")
    app_env: str = Field(default="development")
    app_version: str = Field(default="0.1.0")
    log_level: str = Field(default="INFO")

    backend_host: str = Field(default="0.0.0.0")
    backend_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174"
    )

    livekit_url: str = Field(default="ws://localhost:7880")
    livekit_public_url: str | None = Field(default=None)
    livekit_api_key: str = Field(default="", repr=False)
    livekit_api_secret: str = Field(default="", repr=False)
    livekit_token_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    enable_dev_test_participant: bool = Field(default=True)

    enable_audio_ingestion: bool = Field(default=True)
    audio_sample_rate: int = Field(default=16000, ge=16000, le=16000)
    audio_channels: int = Field(default=1, ge=1, le=1)
    audio_frame_duration_ms: int = Field(default=20, ge=20, le=20)
    audio_sdk_queue_capacity: int = Field(default=25, ge=1, le=500)
    audio_buffer_max_frames: int = Field(default=25, ge=1, le=500)
    audio_upstream_gap_threshold_ms: int = Field(default=45, ge=25, le=5000)
    audio_consumer_max_reconnects: int = Field(default=3, ge=0, le=10)

    model_config = SettingsConfigDict(
        env_file=str(ROOT_ENV_FILE) if ROOT_ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origin_list(self) -> List[str]:
        """Return non-empty CORS origin strings split from the comma-separated setting."""
        return [
            origin.strip()
            for origin in self.cors_origins.split(",")
            if origin.strip()
        ]

    @property
    def livekit_http_url(self) -> str:
        """Convert WebSocket LiveKit URL into HTTP(S) base URL for server API calls."""
        if self.livekit_url.startswith("wss://"):
            return "https://" + self.livekit_url[len("wss://") :]
        if self.livekit_url.startswith("ws://"):
            return "http://" + self.livekit_url[len("ws://") :]
        return self.livekit_url

    @property
    def browser_livekit_url(self) -> str:
        """Public LiveKit WebSocket URL returned to browser clients."""
        if self.livekit_public_url and self.livekit_public_url.strip():
            return self.livekit_public_url.strip()
        return self.livekit_url

    @property
    def is_dev_test_participant_allowed(self) -> bool:
        """Unconditionally disable dev test participant endpoints in production."""
        if self.app_env.strip().lower() in {"prod", "production"}:
            return False
        return self.enable_dev_test_participant

    @property
    def audio_samples_per_frame(self) -> int:
        """Expected samples per channel per 20 ms normalized audio frame."""
        return (self.audio_sample_rate * self.audio_frame_duration_ms) // 1000

    @property
    def audio_bytes_per_frame(self) -> int:
        """Expected raw PCM S16LE byte length per normalized audio frame."""
        return self.audio_samples_per_frame * self.audio_channels * 2

    @property
    def audio_nominal_buffer_ms(self) -> int:
        """Combined nominal SDK + app buffer duration in milliseconds."""
        return (
            self.audio_sdk_queue_capacity + self.audio_buffer_max_frames
        ) * self.audio_frame_duration_ms


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
