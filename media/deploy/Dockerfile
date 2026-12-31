FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates ffmpeg tini tzdata \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/tg2cloud-media
COPY bot.lock.txt ./
RUN if [ -s bot.lock.txt ]; then python -m pip install --disable-pip-version-check --no-cache-dir --require-hashes -r bot.lock.txt; fi
COPY media-server health.py snapshot.json ./
COPY src/ ./src/
COPY media/ ./media/
ENV PYTHONPATH=/opt/tg2cloud-media/src PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 10001:10001
ENTRYPOINT ["/usr/bin/tini","--"]
CMD ["./media-server","-data","/var/lib/tg2cloud-media","serve"]
