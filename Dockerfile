# One image for all AuroraCast pipelines.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

WORKDIR /app
# LightGBM needs the OpenMP runtime, which the slim image does not include.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
# requirements.lock pins every package, including indirect ones, so the image and CI install the same versions.
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.txt -c requirements.lock

COPY src/ src/
COPY config/ config/

# The MLflow artifact volume is mounted here; a new named volume takes over this owner.
RUN useradd --create-home app && mkdir /app/mlartifacts && chown app /app/mlartifacts
USER app
