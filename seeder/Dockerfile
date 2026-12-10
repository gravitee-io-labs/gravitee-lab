# Seeds a playground through the management APIs (see seed.py)
FROM openfga/cli:v0.9.0@sha256:7a7f9fb0a27a788a0fa7907eb5fc751c3134ca0776245578308e011606b61091 AS fga

FROM python:3.15.2-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY --from=fga /fga /usr/local/bin/fga
WORKDIR /app
COPY requirements.txt .
# pip leaves with the build: the seed never runs it, and what it vendors (certifi, urllib3) would stay in the image unpatched
RUN pip install -r requirements.txt \
 && pip uninstall -y pip
COPY seed.py ./
COPY lab_seeder lab_seeder
# Runs as root: it records what it creates in the mounted /state, whoever owns that folder on the host
ENTRYPOINT ["python", "seed.py"]
