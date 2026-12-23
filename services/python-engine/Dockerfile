FROM python:3.12-slim

WORKDIR /app

# Minimal runtime libraries for headless OpenCV, RapidOCR (ONNX), and PyMuPDF on Linux
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libgomp1 \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY services/python-engine/requirements.txt ./services/python-engine/requirements.txt
RUN pip install --no-cache-dir -r ./services/python-engine/requirements.txt \
    && pip uninstall -y opencv-python \
    && pip install --no-cache-dir --force-reinstall --no-deps opencv-python-headless>=4.9.0

COPY services/python-engine ./services/python-engine

ENV APP_ENV=production \
    LOCAL_WORKSPACE_ENABLED=true \
    SERVE_WEB_DIST=false \
    SEED_DEMO_ACCOUNTS=false \
    PORT=8000 \
    HOST=0.0.0.0

EXPOSE 8000
CMD ["python", "services/python-engine/run_prod.py"]
