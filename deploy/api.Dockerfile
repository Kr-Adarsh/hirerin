FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock && pip check \
    && useradd --uid 10001 --create-home app
COPY --chown=app:app backend ./backend
USER app
# Validate bundled native libraries/models without provider calls or runtime downloads.
RUN python -c "import soxr; from backend.voice import vad_model; from backend.turn_detection import load_model; vad_model(); load_model('backend/assets/smart-turn-v3.2-cpu.onnx')"
EXPOSE 8100
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8100", "--workers", "1", "--no-proxy-headers", "--no-access-log", "--log-level", "warning"]
