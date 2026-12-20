FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir 'onnxruntime>=1.24.4,<2' 'numpy>=1.26,<3' 'Pillow>=11,<13' 'huggingface_hub>=0.30,<2'
WORKDIR /app
COPY server.py /app/server.py
USER 3000:3000
CMD ["python", "-B", "/app/server.py"]
