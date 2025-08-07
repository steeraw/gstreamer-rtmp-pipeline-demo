# RTMP to HLS Transcoding Pipeline with Telemetry Logger

This project demonstrates a GStreamer-based pipeline that:
- Accepts an RTMP video input (via local RTMP server),
- Transcodes it into three HLS renditions: **1080p**, **720p**, and **360p**,
- Shares a single audio stream across renditions,
- Packages each stream into HLS segments and playlists,
- Records real-time **health metrics** to log files via an external Python telemetry logger.

## How to Run

👉 [Download sample_960x400_ocean_with_audio.mp4](https://filesamples.com/samples/video/mp4/sample_960x400_ocean_with_audio.mp4)  
Rename it to `sample.mp4` and place it in the project root.

```bash
# 1. Run the RTMP server
docker-compose up -d --build rtmp_server

# 2. Push a looped sample to RTMP
ffmpeg -re -stream_loop -1 -i sample.mp4   -c:v libx264 -preset veryfast -tune zerolatency   -c:a aac -f flv rtmp://localhost:1935/live/stream

# 3. Run the transcoder pipeline
docker-compose up -d --build transcoder
```

### Environment Variables (optional, with defaults)

| Variable      | Default                                           |
|---------------|---------------------------------------------------|
| `RTMP_INPUT`  | `rtmp://rtmp_server:1935/live/stream`             |
| `OUTPUT_DIR`  | `/app/output`                                     |

## Trade-offs

GStreamer does not natively support **RTMP push** ingestion. Elements like `rtmpsrc` or `urisourcebin` are only suitable for pulling streams.  
To work around this limitation, I used an **Nginx RTMP server** as an intermediary. It receives RTMP push streams (e.g., from OBS or FFmpeg) and re-exposes them as local RTMP pull sources for GStreamer. This solution is effective, but introduces an extra service and some additional latency.

## Possible Improvements

- Replace Nginx with a **custom RTMP source element** for direct GStreamer integration.
- Add **unit and integration tests** for the telemetry logger.
- Improve **error handling and resilience**, including automatic pipeline recovery after RTMP disconnect.
- Refactor pipeline construction and metric aggregation logic for maintainability and clarity.