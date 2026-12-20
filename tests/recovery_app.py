import asyncio

import backend.session
from backend.app import create_app
from tests.conftest import FakeModels, FakeSpeech, TextInput


class SlowModels(FakeModels):
    async def stream(self, messages, provider="groq"):
        await asyncio.sleep(3)
        async for chunk in super().stream(messages, provider):
            yield chunk

    async def structured(self, messages, schema, **kwargs):
        await asyncio.sleep(3)
        return await super().structured(messages, schema, **kwargs)


backend.session.SpeechInput = TextInput
app = create_app(model_factory=SlowModels, speech_factory=FakeSpeech)
