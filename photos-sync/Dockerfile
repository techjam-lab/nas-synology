FROM python:3.13-slim

# rclone is pinned and checked: version and SHA-256 of rclone-v<version>-linux-amd64.zip,
# from https://downloads.rclone.org/v<version>/SHA256SUMS
# (Not named RCLONE_*: rclone reads every RCLONE_<FLAG> environment variable as a setting.)
ARG PIN_RCLONE_VERSION=1.76.0
ARG PIN_RCLONE_SHA256=b00f00b3266c3764413afe599d3ec316f6f43b3e0ea8a0bc1d186d2133e46df7

RUN apt-get update \
 && apt-get install -y --no-install-recommends libimage-exiftool-perl tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY docker/get_rclone.py /tmp/get_rclone.py
RUN python /tmp/get_rclone.py "$PIN_RCLONE_VERSION" "$PIN_RCLONE_SHA256" \
 && rm /tmp/get_rclone.py \
 && rclone version \
 && exiftool -ver

WORKDIR /app
COPY photosync /app/photosync

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    PHOTOSYNC_CONFIG=/config/photosync.toml

ENTRYPOINT ["python", "-m", "photosync"]
CMD ["daemon"]
