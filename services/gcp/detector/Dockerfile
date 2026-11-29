FROM python:3.11-slim
# OpenCV (pulled in by the MegaDetector code) needs these system libraries.
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Model files are not in the image: MODEL_DIR points at a Cloud Storage volume (see README).
CMD exec gunicorn --config gunicorn.conf.py --bind :$PORT --workers 1 --threads 4 --timeout 0 main:app
