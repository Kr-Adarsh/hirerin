FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock && useradd --uid 10001 --create-home app
COPY --chown=app:app backend ./backend
USER app
EXPOSE 8100
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8100", "--workers", "1", "--no-access-log", "--log-level", "warning"]
