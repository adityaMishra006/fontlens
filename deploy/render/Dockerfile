# FontLens backend on Render (free plan: 512 MB, so one worker and the non-browser website inspector).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN grep -v -e "^playwright" -e "^pytest" backend/requirements.txt > /tmp/req.txt \
    && pip install -r /tmp/req.txt huggingface_hub

# Font files come from a private Hugging Face dataset (some licences don't allow republishing them).
# Render passes the service's environment variables to the build as arguments.
ARG HF_TOKEN
ARG FONTS_REPO=aditya006/fontlens-fonts
RUN test -n "$HF_TOKEN" || (echo "Set HF_TOKEN in the Render service's environment" && exit 1); \
    python -c "import os; from huggingface_hub import snapshot_download; \
snapshot_download(os.environ['FONTS_REPO'], repo_type='dataset', local_dir='/app/tools/.cache', token=os.environ['HF_TOKEN'])" \
    && rm -rf /app/tools/.cache/.cache /app/tools/.cache/.gitattributes

COPY backend backend
COPY data data
COPY css css
COPY js js
COPY extension extension
COPY index.html .

# One thread for each native library: the host reports many CPUs, and every thread costs memory.
ENV FL_ENV=production FL_STORAGE_DIR=/tmp/fontlens FL_INSPECTOR_BROWSER=off FL_CPU_THREADS=1 \
    MALLOC_ARENA_MAX=2 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
WORKDIR /app/backend
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --proxy-headers --forwarded-allow-ips "*" --workers 1 --timeout-keep-alive 30
