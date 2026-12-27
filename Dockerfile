FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt requirements-scale.txt ./
ARG INSTALL_SCALE_DEPS=0
RUN pip install --no-cache-dir -r requirements.txt \
 && if [ "$INSTALL_SCALE_DEPS" = 1 ]; then pip install --no-cache-dir -r requirements-scale.txt; fi
COPY app ./app
COPY data ./data
ENV PLATFORM_DB=/data/platform.db
RUN mkdir -p /data && useradd --system --no-create-home appuser \
    && chown -R appuser:appuser /app /data
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"
CMD ["sh","-c","if [ \"$SEED_DEMO\" = 1 ] && [ ! -f /data/platform.db ]; then python -m app.seed; fi; uvicorn app.main:app --host 0.0.0.0 --port 8000"]
