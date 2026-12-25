# Build from the repository root: docker build -f packaging/docker/Dockerfile -t lux-local .
FROM python:3.14-slim-trixie
ENV PYTHONUNBUFFERED=1 LUXLOCAL_HOME=/data
WORKDIR /app
COPY gateway/requirements.txt .
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY NOTICE LICENSE ./
COPY gateway/luxlocal luxlocal
COPY gateway/web web
RUN python -m compileall -q luxlocal \
 && useradd --uid 1000 --no-create-home lux \
 && install -d -o lux -g lux -m 700 /data
USER lux
VOLUME /data
# answers without a login; says only that the gateway runs, not that the dongle is reachable
HEALTHCHECK --interval=1m --timeout=5s --start-period=30s --start-interval=2s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:48890/api/auth/status', timeout=4)"]
# exec form: SIGTERM from docker stop reaches the gateway, and it closes the dongle link
CMD ["python", "-m", "luxlocal"]
