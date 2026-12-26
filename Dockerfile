FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY data ./data
ENV PLATFORM_DB=/data/platform.db
RUN mkdir -p /data
EXPOSE 8000
CMD ["sh","-c","if [ \"$SEED_DEMO\" = 1 ] && [ ! -f /data/platform.db ]; then python -m app.seed; fi; uvicorn app.main:app --host 0.0.0.0 --port 8000"]
