FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PDF_DOWNLOADER_OUTPUT=/downloads

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir . \
    && mkdir -p /downloads

WORKDIR /downloads

ENTRYPOINT ["pdf-downloader"]
CMD ["--help"]
