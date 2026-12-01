# LocalNVR for Linux / Docker: live view, playback and export for XMEye/Xiongmai
# NVRs and DVRs, ONVIF, RTSP and MJPEG cameras, in your browser.
FROM python:3.11-slim

# openssl creates the self-signed HTTPS certificate on first start, tzdata
# lets TZ set the local time used for recording search and file names;
# setpriv (util-linux, already in the base image) drops root privileges.
RUN apt-get update \
 && apt-get install -y --no-install-recommends openssl tzdata \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOCALNVR_BIND=0.0.0.0 \
    LOCALNVR_PORT=8765 \
    LOCALNVR_TLS=1 \
    LOCALNVR_ALLOWED_HOSTS=* \
    LOCALNVR_DATA=/data \
    LOCALNVR_EXPORTS=/exports \
    PUID=1000 \
    PGID=1000 \
    TZ=Etc/UTC

WORKDIR /app
COPY app/ /app/
COPY docker-entrypoint.sh healthcheck.py /usr/local/bin/
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh \
 && mkdir -p /data /exports

VOLUME ["/data", "/exports"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "/usr/local/bin/healthcheck.py"]

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "/app/server.py"]
