FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8099 CONFIG_PATH=/data/config.json
# Debian slim includes /usr/share/zoneinfo; keep timezone data for local scheduling.
COPY app.py engine.py ./
COPY static ./static
RUN python -c "from zoneinfo import ZoneInfo; ZoneInfo('America/Vancouver')"
EXPOSE 8099/tcp
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=4s --start-period=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/api/status',timeout=3).read()"
CMD ["python","app.py"]
