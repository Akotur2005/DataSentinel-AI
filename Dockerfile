FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt pyproject.toml README.md ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY scripts ./scripts
COPY tests ./tests
RUN pip install --no-cache-dir --no-deps -e .

EXPOSE 8000

CMD ["sh", "-c", "uvicorn datasentinel.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
