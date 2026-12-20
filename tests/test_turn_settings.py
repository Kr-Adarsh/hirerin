from dataclasses import replace

import pytest

from backend.config import Settings


@pytest.mark.parametrize(
    "field,value",
    [
        ("smart_turn_threshold", 0),
        ("smart_turn_threshold", float("nan")),
        ("smart_turn_timeout", 3),
        ("turn_silence_seconds", 0.1),
        ("continuation_silence_seconds", 0.5),
        ("continuation_silence_seconds", float("nan")),
        ("continuation_silence_seconds", 6),
        ("vad_silence_seconds", 0.5),
        ("thinking_seconds", 0),
        ("silence_grace_seconds", 0),
        ("audio_stale_seconds", 6),
    ],
)
def test_invalid_endpoint_and_silence_settings_are_rejected(field, value):
    settings = Settings(database_url="postgresql://fixture", jwt_secret="x" * 32)
    with pytest.raises(RuntimeError):
        replace(settings, **{field: value}).validate()
