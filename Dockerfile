# Gateway container for Render (free web service). Render sets $PORT; it falls back to 8000 locally.
FROM python:3.12-slim

RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR $HOME/app

COPY --chown=user requirements-gateway.txt .
RUN pip install --no-cache-dir -r requirements-gateway.txt

# Pre-download the tokenizer file at build time (the gateway falls back to a word-count estimate if this fails)
RUN python -c "import tiktoken; tiktoken.get_encoding('o200k_base')" || true

COPY --chown=user . .
RUN mkdir -p spillover cache

CMD ["sh", "-c", "uvicorn gateway.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
