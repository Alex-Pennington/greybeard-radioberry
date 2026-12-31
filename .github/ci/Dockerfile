FROM debian:bookworm
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-numpy gcc libc6-dev make procps sudo zstd \
    && rm -rf /var/lib/apt/lists/* && useradd -m radio
ENV PYTHONDONTWRITEBYTECODE=1
USER radio
