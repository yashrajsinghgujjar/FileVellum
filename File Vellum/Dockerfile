FROM python:3.10-slim

ENV U2NET_HOME=/app/.u2net \
    ORT_LOG_SEVERITY_LEVEL=3 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    MALLOC_ARENA_MAX=2

RUN apt-get update && apt-get install -y \
    curl \
    tesseract-ocr \
    libtesseract-dev \
    poppler-utils \
    ffmpeg \
    libsm6 \
    libxext6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN pip install --no-cache-dir gunicorn

# Pre-download both u2netp and full u2net models during build
RUN python -c "from rembg import new_session; new_session('u2netp'); new_session('u2net')"

COPY . .

RUN mkdir -p /app/static/bg-remover && \
    if [ -f /app/.u2net/u2net.onnx ]; then \
      cp /app/.u2net/u2net.onnx /app/static/bg-remover/u2net.onnx; \
    else \
      curl -L -f -o /app/static/bg-remover/u2net.onnx https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx; \
    fi

EXPOSE 10000
CMD ["gunicorn", "--workers=1", "--threads=2", "--timeout=120", "--bind=0.0.0.0:10000", "app:app"]
