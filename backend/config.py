import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""), repr=False)
    public_origin: str = field(
        default_factory=lambda: os.getenv("PUBLIC_ORIGIN", "http://localhost:3000").rstrip("/")
    )
    trusted_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            origin.strip().rstrip("/")
            for origin in os.getenv("TRUSTED_ORIGINS", "").split(",")
            if origin.strip()
        )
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
    live_interview: str = field(
        default_factory=lambda: os.getenv("LIVE_INTERVIEW", "groq").strip().lower()
    )
    provider_inflight: int = field(default_factory=lambda: int(os.getenv("PROVIDER_INFLIGHT", "2")))
    groq_live_output_tokens: int = field(
        default_factory=lambda: int(os.getenv("GROQ_LIVE_OUTPUT_TOKENS", "1024"))
    )
    active_interviews: int = field(default_factory=lambda: int(os.getenv("ACTIVE_INTERVIEWS", "5")))
    stt_streams: int = field(default_factory=lambda: int(os.getenv("STT_STREAMS", "5")))
    tts_streams: int = field(default_factory=lambda: int(os.getenv("TTS_STREAMS", "5")))
    stt_segment_seconds: float = field(default_factory=lambda: float(os.getenv("STT_SEGMENT_SECONDS", "20")))
    stt_rotation_seconds: float = field(
        default_factory=lambda: float(os.getenv("STT_ROTATION_SECONDS", "50"))
    )
    stt_buffer_seconds: float = field(default_factory=lambda: float(os.getenv("STT_BUFFER_SECONDS", "60")))
    stt_recovery_enabled: bool = field(
        default_factory=lambda: os.getenv("STT_RECOVERY_ENABLED", "true").lower() == "true"
    )
    stt_recovery_inflight: int = field(default_factory=lambda: int(os.getenv("STT_RECOVERY_INFLIGHT", "1")))
    stt_recovery_attempts: int = 4  # failed windows per logical answer, not unbounded retries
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
    live_recovery_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("LIVE_RECOVERY_TIMEOUT_SECONDS", "9"))
    )
    background_model_timeout: float = field(
        default_factory=lambda: float(os.getenv("BACKGROUND_MODEL_TIMEOUT", "30"))
    )
    auth_cooldown_seconds: float = field(
        default_factory=lambda: float(os.getenv("AUTH_COOLDOWN_SECONDS", "300"))
    )
    live_retry_base_seconds: float = 0.25
    live_retry_max_seconds: float = 1.5
    background_retry_base_seconds: float = 0.75
    background_retry_max_seconds: float = 6.0
    max_answer_chars: int = 16000
    smart_turn_enabled: bool = field(
        default_factory=lambda: os.getenv("SMART_TURN_ENABLED", "true").lower() == "true"
    )
    smart_turn_model_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("SMART_TURN_MODEL_PATH", str(ROOT / "backend/assets/smart-turn-v3.2-cpu.onnx"))
        )
    )
    smart_turn_threshold: float = field(
        default_factory=lambda: float(os.getenv("SMART_TURN_THRESHOLD", "0.5"))
    )
    smart_turn_timeout: float = field(default_factory=lambda: float(os.getenv("SMART_TURN_TIMEOUT", "0.5")))
    turn_silence_seconds: float = field(
        default_factory=lambda: float(os.getenv("TURN_SILENCE_SECONDS", "0.64"))
    )
    vad_silence_seconds: float = field(default_factory=lambda: float(os.getenv("VAD_SILENCE_SECONDS", "1.1")))
    continuation_silence_seconds: float = field(
        default_factory=lambda: float(os.getenv("CONTINUATION_SILENCE_SECONDS", "1.8"))
    )
    thinking_seconds: float = field(default_factory=lambda: float(os.getenv("THINKING_SECONDS", "10")))
    silence_grace_seconds: float = field(
        default_factory=lambda: float(os.getenv("SILENCE_GRACE_SECONDS", "9"))
    )
    audio_stale_seconds: float = field(default_factory=lambda: float(os.getenv("AUDIO_STALE_SECONDS", "2")))

    @property
    def allowed_origins(self):
        return tuple(dict.fromkeys((self.public_origin, *self.trusted_origins)))

    def validate(self):
        if not self.database_url or len(self.jwt_secret) < 32:
            raise RuntimeError("Set DATABASE_URL and a JWT_SECRET of at least 32 characters.")
        for origin in self.allowed_origins:
            try:
                parsed = urlsplit(origin)
                valid = (
                    parsed.scheme in {"http", "https"}
                    and parsed.hostname
                    and not any(c.isspace() for c in origin)
                    and "*" not in origin
                    and parsed.path == ""
                    and not parsed.query
                    and not parsed.fragment
                    and parsed.username is None
                    and parsed.password is None
                )
                parsed.port
            except ValueError:
                valid = False
            if not valid:
                raise RuntimeError(
                    "PUBLIC_ORIGIN and TRUSTED_ORIGINS must be exact HTTP(S) origins without paths or wildcards."
                )
            if self.public_origin.startswith("https://") and parsed.scheme != "https":
                raise RuntimeError("An HTTPS deployment may trust only HTTPS origins.")
        if self.local_login and self.public_origin not in ("http://localhost:3000", "http://127.0.0.1:3000"):
            raise RuntimeError("Development login is restricted to the local development origin.")
        if self.public_origin.startswith("https://") and not self.cookie_secure:
            raise RuntimeError("HTTPS requires secure cookies.")
        if self.live_interview not in ("groq", "gemini"):
            raise RuntimeError("LIVE_INTERVIEW must be 'groq' or 'gemini'.")
        if min(self.provider_inflight, self.active_interviews, self.stt_streams, self.tts_streams) < 1:
            raise RuntimeError("Capacity limits must be positive.")
        if not 384 <= self.groq_live_output_tokens <= 2048:
            raise RuntimeError("GROQ_LIVE_OUTPUT_TOKENS must be between 384 and 2048.")
        if not 2 <= self.live_recovery_timeout_seconds <= 30:
            raise RuntimeError("LIVE_RECOVERY_TIMEOUT_SECONDS must be between 2 and 30.")
        if not 5 <= self.background_model_timeout <= 90:
            raise RuntimeError("BACKGROUND_MODEL_TIMEOUT must be between 5 and 90.")
        if not 10 <= self.auth_cooldown_seconds <= 3600:
            raise RuntimeError("AUTH_COOLDOWN_SECONDS must be between 10 and 3600.")
        if not 5 <= self.stt_segment_seconds <= 30 or not 20 <= self.stt_buffer_seconds <= 90:
            raise RuntimeError("STT segment/buffer durations are out of range.")
        if (
            self.stt_rotation_seconds
            and not self.stt_segment_seconds <= self.stt_rotation_seconds <= self.stt_buffer_seconds
        ):
            raise RuntimeError("STT rotation must be zero or between the segment duration and buffer bound.")
        if not 1 <= self.stt_recovery_inflight <= 2:
            raise RuntimeError("STT recovery concurrency must be 1 or 2.")
        if not 0 < self.smart_turn_threshold < 1 or not 0 < self.smart_turn_timeout <= 2:
            raise RuntimeError("Smart Turn threshold and inference timeout are out of range.")
        if not 0.2 <= self.turn_silence_seconds <= self.vad_silence_seconds <= 3:
            raise RuntimeError(
                "Turn silence must be between 0.2 seconds and the VAD fallback (at most 3 seconds)."
            )
        if not self.turn_silence_seconds <= self.continuation_silence_seconds <= 5:
            raise RuntimeError("Continuation silence must be between the initial endpoint and 5 seconds.")
        if not 1 <= self.thinking_seconds <= 120 or not 1 <= self.silence_grace_seconds <= 60:
            raise RuntimeError("Thinking and silence grace periods are out of range.")
        if not 0.5 <= self.audio_stale_seconds <= 5:
            raise RuntimeError("Audio health timeout must be between 0.5 and 5 seconds.")
