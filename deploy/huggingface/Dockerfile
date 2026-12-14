# syntax=docker/dockerfile:1
# FontLens backend for a Hugging Face Docker Space. tools/deploy-hf.py fills in __FONTS_REPO__.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt huggingface_hub \
    && playwright install --with-deps chromium && chmod -R a+rX /opt/ms-playwright

# Font files come from a private dataset (some licences don't allow republishing them), read with
# the Space's HF_TOKEN secret at build time. They end up in the image, not in this public repo.
RUN --mount=type=secret,id=HF_TOKEN,mode=0444,required=true \
    python -c "import pathlib; from huggingface_hub import snapshot_download; \
snapshot_download('__FONTS_REPO__', repo_type='dataset', local_dir='/app/tools/.cache', \
token=pathlib.Path('/run/secrets/HF_TOKEN').read_text().strip())" \
    && rm -rf /app/tools/.cache/.cache /app/tools/.cache/.gitattributes

COPY . .
RUN useradd -m -u 1000 user && mkdir -p /tmp/fontlens && chown user /tmp/fontlens
USER user

# FL_DATABASE_URL (Postgres) comes from the Space's secrets; uploads and created fonts are kept there too.
ENV FL_ENV=production FL_STORAGE_DIR=/tmp/fontlens FL_INSPECTOR_BROWSER=chromium
WORKDIR /app/backend
EXPOSE 7860
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-keep-alive", "30"]
