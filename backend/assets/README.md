Silero VAD v6.2.3, MIT licensed. See SILERO_LICENSE.

SHA256: `1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3`.
Source: https://github.com/snakers4/silero-vad/tree/v6.2.3

The VAD recurrent state is private to each SpeechInput instance. Only immutable model inference is shared.

Smart Turn v3.2 CPU (int8 ONNX), BSD-2-Clause. See SMART_TURN_LICENSE.

SHA256: `2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f`.
Source: https://huggingface.co/pipecat-ai/smart-turn-v3/tree/main
Copied from the reviewed local Gyaanu asset; no runtime download.

`backend/whisper_features.py` reuses Pipecat's NumPy Whisper feature extractor
(`src/pipecat/audio/turn/smart_turn/_whisper_features.py`), preserving its
Pipecat BSD and Hugging Face Apache-2.0 notices. Both licenses are included.
Features were compared against Gyaanu's Transformers WhisperFeatureExtractor
on the same 8-second input (maximum absolute difference 1.2e-7).

Smart Turn shares one CPU inference session per process; each interview keeps
its own last eight seconds of PCM in memory. Two actual inference threads at
most, one ONNX thread per call; timed-out work retains its slot until it exits.
On missing model, error, busy inference or timeout, input uses the original
VAD silence threshold. Silero still gates speech and keeps private recurrent state.
