# CameraServer API image (CPU only).
# Build/run from the repo root: docker compose up --build api
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# OpenCV runtime libs + ffmpeg for video files.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 app

WORKDIR /app

# CPU-only torch/torchvision first (PyPI's Linux wheels pull in CUDA), using the versions pinned in
# requirements.txt; the second install then sees them as already satisfied.
COPY requirements.txt .
RUN pip install --index-url https://download.pytorch.org/whl/cpu \
        $(grep -E '^(torch|torchvision)==' requirements.txt | tr -d '\r') \
    && pip install -r requirements.txt

COPY --chown=app:app app ./app
RUN mkdir -p storage/recordings storage/saved_images storage/known_faces storage/known_face_embeddings \
    && chown -R app:app storage

USER app

# Pre-fetch the uniface RetinaFace/ArcFace weights into ~/.uniface so startup needs no download.
RUN python -c "from uniface import RetinaFace, ArcFace; RetinaFace(); ArcFace()"

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
