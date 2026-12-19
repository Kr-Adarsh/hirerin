import base64
import json

from voice_transport import request_audio


async def test_transport_comparison_drains_complete_before_the_next_request():
    class Socket:
        def __init__(self):
            self.requests, self.events = [], []

        async def send(self, value):
            assert not self.events or self.events == [{"type": "complete"}]
            self.requests.append(json.loads(value))
            self.events += [
                {"type": "start"},
                {"type": "audio", "data": {"audio": base64.b64encode(b"\x01\0").decode(), "is_final": True}},
                {"type": "complete", "data": {"audio": "", "is_final": True}},
            ]

        async def recv(self):
            return json.dumps(self.events.pop(0))

    ws = Socket()
    for text in ("First?", "Second?"):
        pcm, spans = await request_audio(ws, {"text": text})
        assert pcm == b"\x01\0"
        assert spans["request_to_complete_ms"] >= spans["request_to_first_pcm_ms"] >= 0
    assert len(ws.requests) == 2 and not ws.events


async def test_reuse_ignores_previous_requests_trailing_control_complete():
    class Socket:
        async def send(self, value):
            self.events = [
                {"type": "complete"},
                {"type": "start"},
                {"type": "audio", "data": {"audio": base64.b64encode(b"\x02\0").decode()}},
                {"type": "complete", "data": {"is_final": True}},
            ]

        async def recv(self):
            return json.dumps(self.events.pop(0))

    pcm, _ = await request_audio(Socket(), {"text": "A new request?"})
    assert pcm == b"\x02\0"
