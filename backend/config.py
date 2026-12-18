import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""), repr=False)
    public_origin: str = field(
        default_factory=lambda: os.getenv("PUBLIC_ORIGIN", "http://localhost:3000").rstrip("/")
    )
    jwt_secret: str = field(default_factory=lambda: os.getenv("JWT_SECRET", ""), repr=False)
    cookie_secure: bool = field(default_factory=lambda: os.getenv("COOKIE_SECURE", "true").lower() == "true")
    google_client_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_ID", ""), repr=False)
    google_client_secret: str = field(
        default_factory=lambda: os.getenv("GOOGLE_CLIENT_SECRET", ""), repr=False
    )
    gnani_key: str = field(default_factory=lambda: os.getenv("GNANI_API_KEY", ""), repr=False)
    gnani_voice: str = field(default_factory=lambda: os.getenv("GNANI_VOICE", "Shivani"))
    groq_key: str = field(default_factory=lambda: os.getenv("GROQ_API_KEY", ""), repr=False)
    groq_model: str = field(default_factory=lambda: os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"))
    gemini_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""), repr=False)
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    provider_inflight: int = field(default_factory=lambda: int(os.getenv("PROVIDER_INFLIGHT", "2")))
    active_interviews: int = field(default_factory=lambda: int(os.getenv("ACTIVE_INTERVIEWS", "5")))
    stt_streams: int = field(default_factory=lambda: int(os.getenv("STT_STREAMS", "5")))
    tts_streams: int = field(default_factory=lambda: int(os.getenv("TTS_STREAMS", "5")))
    starts_recruiter: int = field(default_factory=lambda: int(os.getenv("STARTS_PER_RECRUITER_DAY", "20")))
    starts_ip: int = field(default_factory=lambda: int(os.getenv("STARTS_PER_IP_HOUR", "20")))
    analyst_enabled: bool = field(
        default_factory=lambda: os.getenv("ANALYST_ENABLED", "false").lower() == "true"
    )
    local_login: bool = field(
        default_factory=lambda: os.getenv("LOCAL_DEVELOPMENT_LOGIN", "false").lower() == "true"
    )
    trust_proxy: bool = field(
        default_factory=lambda: os.getenv("TRUST_PROXY_HEADERS", "false").lower() == "true"
    )
    lease_seconds: int = 30
    model_timeout: float = 15
    max_answer_chars: int = 16000

    def validate(self):
        if not self.database_url or len(self.jwt_secret) < 32:
            raise RuntimeError("Set DATABASE_URL and a JWT_SECRET of at least 32 characters.")
        if self.local_login and self.public_origin not in ("http://localhost:3000", "http://127.0.0.1:3000"):
            raise RuntimeError("Development login is restricted to the local development origin.")
        if self.public_origin.startswith("https://") and not self.cookie_secure:
            raise RuntimeError("HTTPS requires secure cookies.")
        if min(self.provider_inflight, self.active_interviews, self.stt_streams, self.tts_streams) < 1:
            raise RuntimeError("Capacity limits must be positive.")
