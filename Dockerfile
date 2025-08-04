FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y \
    python3 python3-pip python3-gi python3-dev \
    python3-gst-1.0 python3-dotenv \
    gobject-introspection \
    libgirepository1.0-dev \
    gir1.2-glib-2.0 \
    libcairo2-dev \
    gstreamer1.0-tools \
    gstreamer1.0-plugins-base \
    gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-bad \
    gstreamer1.0-plugins-ugly \
    gstreamer1.0-libav \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY ./pipeline /app/pipeline

CMD ["python3", "/app/pipeline/rtmp_pipeline.py"]

