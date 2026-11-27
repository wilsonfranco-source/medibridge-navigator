FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid appgroup --shell /bin/bash --create-home appuser

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY data/ ./data/
COPY medibridge_agent/ ./medibridge_agent/
COPY pyproject.toml ./

RUN mkdir -p /app/local_state && chown -R appuser:appgroup /app

USER appuser

EXPOSE 8080

# Launch the Google ADK FastAPI server exposing the MediBridge multi-agent app
CMD ["sh", "-c", "adk api_server --host 0.0.0.0 --port ${PORT} ."]
