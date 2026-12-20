"""Bounded, transient failed-window transcription. No audio is written to disk."""

import asyncio
import io
import wave

import httpx

from backend.providers import ProviderError


class SpeechRecovery:
    def __init__(self, settings, *, transport=None):
        self.settings = settings
        self.slots = asyncio.Semaphore(getattr(settings, "stt_recovery_inflight", 1))
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3), transport=transport)

    async def close(self):
        await self.client.aclose()

    async def transcribe(self, pcm):
        if not pcm or len(pcm) % 2 or len(pcm) > 20 * 32000:
            raise ProviderError("stt_recovery_audio")
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(pcm)
        acquired = False
        try:
            async with asyncio.timeout(2):
                await self.slots.acquire()
            acquired = True
            # One retry, within the caller's window deadline. No retry on auth/quota errors.
            for attempt in range(2):
                try:
                    response = await self.client.post(
                        "https://api.vachana.ai/stt/v3",
                        headers={"X-API-Key-ID": self.settings.gnani_key},
                        data={"model": "prisma-v3.0", "language_code": "en-IN", "format": "verbatim"},
                        files={"audio_file": ("recovery.wav", stream.getvalue(), "audio/wav")},
                    )
                    if response.status_code in {500, 502, 503, 504} and not attempt:
                        await asyncio.sleep(0.25)
                        continue
                    if response.status_code != 200:
                        raise ProviderError(f"stt_recovery_http_{response.status_code}")
                    data = response.json()
                    if not isinstance(data, dict) or data.get("success") is not True:
                        raise ProviderError("stt_recovery_invalid")
                    if data.get("truncated") is True:
                        raise ProviderError("stt_recovery_truncated")
                    text = data.get("transcript")
                    if not isinstance(text, str) or len(text) > 16000:
                        raise ProviderError("stt_recovery_invalid")
                    cleaned = text.strip()
                    if not cleaned:
                        raise ProviderError("stt_recovery_empty")
                    return cleaned
                except httpx.HTTPError:
                    if attempt:
                        raise ProviderError("stt_recovery_failed") from None
                except ValueError:
                    raise ProviderError("stt_recovery_invalid") from None
            raise ProviderError("stt_recovery_failed")
        except TimeoutError:
            raise ProviderError("stt_recovery_busy") from None
        finally:
            stream.close()
            if acquired:
                self.slots.release()
