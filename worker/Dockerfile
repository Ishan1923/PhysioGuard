FROM python:3.12.10-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
COPY worker/requirements.txt worker/requirements.txt
COPY admin/requirements.txt admin/requirements.txt
RUN pip install --no-cache-dir -r worker/requirements.txt
COPY common common
COPY worker worker
CMD ["python","-m","worker.main"]
