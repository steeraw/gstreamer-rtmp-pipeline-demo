import os
import gi
import shutil
from multiprocessing import Queue
import time
from logger import Logger

gi.require_version('Gst', '1.0')
from gi.repository import Gst

# Set the GST_DEBUG environment variable to control GStreamer logging level
os.environ["GST_DEBUG"] = "3"

Gst.init(None)

telemetry_queue = Queue()
buffer_latency_data = {}  # key: pts - value: {rendition: timestamp}

RTMP_URL = os.getenv("RTMP_INPUT", "rtmp://rtmp_server:1935/live/stream")
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "/app/output")

renditions = {
    "1080p": {"width": 1920, "height": 1080, "bitrate": 5000, "framerate": 30},
    "720p":  {"width": 1280, "height": 720,  "bitrate": 3000, "framerate": 30},
    "360p":  {"width": 640,  "height": 360,  "bitrate": 800,  "framerate": 30},
}


def generate_master_playlist():
    lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
    for name, config in renditions.items():
        bitrate = config["bitrate"] * 1000
        resolution = f'{config["width"]}x{config["height"]}'
        lines.append(f"#EXT-X-STREAM-INF:BANDWIDTH={bitrate},RESOLUTION={resolution}")
        lines.append(f"{name}/{name}.m3u8")
    
    master_path = os.path.join(OUTPUT_DIR, "master.m3u8")
    with open(master_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    
    print("Static master.m3u8 written.")


def clear_output():
    if not os.path.exists(OUTPUT_DIR):
        os.makedirs(OUTPUT_DIR)
    for filename in os.listdir(OUTPUT_DIR):
        path = os.path.join(OUTPUT_DIR, filename)
        try:
            if os.path.isfile(path) or os.path.islink(path):
                os.unlink(path)
            elif os.path.isdir(path):
                shutil.rmtree(path)
        except Exception as e:
            print(f"Failed to delete {path}. Reason: {e}")
    for res in renditions:
        os.makedirs(os.path.join(OUTPUT_DIR, res), exist_ok=True)
    generate_master_playlist()
    print(f"Output directory cleared and master playlist generated at {OUTPUT_DIR}/master.m3u8")


def make_transcode_probe(rendition):
    def probe(pad, info):
        buf = info.get_buffer()
        if not buf:
            return Gst.PadProbeReturn.OK
        buf_id = id(buf)
        now = time.time()
        buffer_latency_data[buf_id] = {"transcode": now, "rendition": rendition}
        return Gst.PadProbeReturn.OK
    return probe

def make_post_encode_probe(rendition):
    def probe(pad, info):
        buf = info.get_buffer()
        if not buf:
            return Gst.PadProbeReturn.OK
        buf_id = id(buf)
        now = time.time()
        if buf_id in buffer_latency_data:
            transcode_time = buffer_latency_data[buf_id].get("transcode")
            if transcode_time:
                latency = (now - transcode_time) * 1000
                buffer_latency_data[buf_id]["latency_transcode_ms"] = latency
            buffer_latency_data[buf_id]["post_encode"] = now
        return Gst.PadProbeReturn.OK
    return probe

def make_package_probe(rendition, encoder):
    def probe(pad, info):
        buf = info.get_buffer()
        if not buf:
            return Gst.PadProbeReturn.OK
        buf_id = id(buf)
        now = time.time()
        if buf_id in buffer_latency_data:
            post_encode_time = buffer_latency_data[buf_id].get("post_encode")
            latency_transcode = buffer_latency_data[buf_id].get("latency_transcode_ms")
            if post_encode_time:
                latency_package = (now - post_encode_time) * 1000
                telemetry_queue.put({
                    "rendition": rendition,
                    "latency_transcode_ms": round(latency_transcode, 2) if latency_transcode else None,
                    "latency_package_ms": round(latency_package, 2),
                    "timestamp": now
                })
            del buffer_latency_data[buf_id]
        return Gst.PadProbeReturn.OK
    return probe


def on_audio_pad_added(decodebin, pad, pipeline):
    print(f"audio decodebin pad-added: {pad.query_caps(None).to_string()}")

    # Create audio elements
    audioconvert = Gst.ElementFactory.make("audioconvert", None)
    audioresample = Gst.ElementFactory.make("audioresample", None)
    encoder = Gst.ElementFactory.make("voaacenc", None)
    aacparse = Gst.ElementFactory.make("aacparse", "audio-aacparse")
    tee = Gst.ElementFactory.make("tee", "audio-tee")

    if not all([audioconvert, audioresample, encoder, aacparse, tee]):
        print("Failed to create one or more audio elements")
        return

    # Add to pipeline
    for el in [audioconvert, audioresample, encoder, aacparse, tee]:
        pipeline.add(el)
        el.sync_state_with_parent()

    # Link elements
    if pad.link(audioconvert.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
        print("Failed to link decodebin pad to audioconvert")
        return

    audioconvert.link(audioresample)
    audioresample.link(encoder)
    encoder.link(aacparse)
    aacparse.link(tee)

    # Temporary fakesink to prevent pipeline crash before hlssink2 is connected
    fake_audio_queue = Gst.ElementFactory.make("queue", "audio-fake-queue")
    fake_sink = Gst.ElementFactory.make("fakesink", "audio-fake-sink")
    pipeline.add(fake_audio_queue)
    pipeline.add(fake_sink)
    fake_audio_queue.sync_state_with_parent()
    fake_sink.sync_state_with_parent()

    audio_tee_pad = tee.get_request_pad("src_%u")
    fake_queue_pad = fake_audio_queue.get_static_pad("sink")
    audio_tee_pad.link(fake_queue_pad)
    fake_audio_queue.link(fake_sink)

    # Store tee for later use in on_video_pad_added
    pipeline.audio_tee = tee


def on_flv_pad_added(demux, pad, pipeline):
    caps_str = pad.get_current_caps().to_string()
    print(f"pad-added from demux: {caps_str}")

    if "video" in caps_str:
        queue = Gst.ElementFactory.make("queue", None)
        decode = Gst.ElementFactory.make("decodebin", None)
        decode.connect("pad-added", on_video_pad_added, pipeline)

        for el in [queue, decode]:
            pipeline.add(el)
            el.sync_state_with_parent()

        pad.link(queue.get_static_pad("sink"))
        queue.link(decode)

    elif "audio" in caps_str:
        queue = Gst.ElementFactory.make("queue", "audio-queue")
        decode = Gst.ElementFactory.make("decodebin", "audio-decodebin")
        decode.connect("pad-added", on_audio_pad_added, pipeline)

        for el in [queue, decode]:
            pipeline.add(el)
            el.sync_state_with_parent()

        pad.link(queue.get_static_pad("sink"))
        queue.link(decode)

def on_video_pad_added(decodebin, pad, pipeline):
    print(f"decodebin pad-added: {pad.query_caps(None).to_string()}")

    tee = Gst.ElementFactory.make("tee", "tee")
    pipeline.add(tee)
    tee.sync_state_with_parent()

    sink_pad = tee.get_static_pad("sink")
    if not sink_pad:
        print("Failed to get sink pad from tee")
        return
    if pad.link(sink_pad) != Gst.PadLinkReturn.OK:
        print("Failed to link decodebin pad to tee")
        return

    for res, config in renditions.items():
        print(f"Setting up rendition: {res}")

        # Create elements
        q = Gst.ElementFactory.make("queue", f"video-queue-{res}")
        videoconvert = Gst.ElementFactory.make("videoconvert", None)
        scale = Gst.ElementFactory.make("videoscale", None)
        capsfilter = Gst.ElementFactory.make("capsfilter", None)
        encoder = Gst.ElementFactory.make("x264enc", None)
        tee_postenc = Gst.ElementFactory.make("tee", f"postenc-tee-{res}")
        fps_queue = Gst.ElementFactory.make("queue", f"fps-queue-{res}")
        fpssink = Gst.ElementFactory.make("fpsdisplaysink", f"fpssink-{res}")
        fakesink = Gst.ElementFactory.make("fakesink", f"fakesink-{res}-{time.time()}")
        hls_queue = Gst.ElementFactory.make("queue", f"hls-queue-{res}")
        sink = Gst.ElementFactory.make("hlssink2", f"hls-sink-video-{res}")
        audio_queue = Gst.ElementFactory.make("queue", f"audio-queue-{res}")

        if not all([q, videoconvert, scale, capsfilter, encoder, tee_postenc, fps_queue, fpssink, fakesink, hls_queue, sink, audio_queue]):
            print(f"Failed to create some elements for {res}")
            return

        # Set caps
        caps = Gst.Caps.from_string(
            f"video/x-raw,width={config['width']},height={config['height']}"
        )
        capsfilter.set_property("caps", caps)

        # Encoder settings
        encoder.set_property("bitrate", config["bitrate"])
        encoder.set_property("speed-preset", "superfast")
        encoder.set_property("tune", "zerolatency")
        encoder.set_property("key-int-max", config["framerate"] * 2)

        # fpsdisplaysink settings
        fpssink.set_property("text-overlay", False)
        fpssink.set_property("signal-fps-measurements", True)
        fpssink.set_property("video-sink", fakesink)

        def make_fps_callback(rendition):
            def on_fps_measurement(sink, fps, droprate, avgfps):
                telemetry_queue.put({
                    "rendition": rendition,
                    "fps": round(fps, 2),
                    "droprate": round(droprate, 2),
                    "avgfps": round(avgfps, 2),
                    "timestamp": time.time()
                })
            return on_fps_measurement

        fpssink.connect("fps-measurements", make_fps_callback(res))

        # HLS sink settings
        sink.set_property("playlist-location", f"{OUTPUT_DIR}/{res}/{res}.m3u8")
        sink.set_property("location", f"{OUTPUT_DIR}/{res}/segment_{res}_%05d.ts")
        sink.set_property("target-duration", 4)
        sink.set_property("max-files", 5)

        # Add elements to pipeline
        for el in [q, videoconvert, scale, capsfilter, encoder, tee_postenc, fps_queue, fpssink, fakesink, hls_queue, sink, audio_queue]:
            if not el.get_parent():  # Avoid AddError if already in pipeline
                pipeline.add(el)
            el.sync_state_with_parent()

        # Link video path: decodebin - tee - q - convert - scale - caps - encoder
        tee_pad = tee.get_request_pad("src_%u")
        q_pad = q.get_static_pad("sink")
        tee_pad.link(q_pad)

        q.link(videoconvert)
        videoconvert.link(scale)
        scale.link(capsfilter)
        capsfilter.link(encoder)

        # Probes
        encoder.get_static_pad("sink").add_probe(
            Gst.PadProbeType.BUFFER, make_transcode_probe(res)
        )
        encoder.get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, make_post_encode_probe(res)
        )

        # encoder - tee_postenc
        encoder.link(tee_postenc)

        # tee_postenc branch 1: - fps - fakesink
        tee_fps_pad = tee_postenc.get_request_pad("src_%u")
        fps_q_pad = fps_queue.get_static_pad("sink")
        tee_fps_pad.link(fps_q_pad)
        fps_queue.link(fpssink)
        fpssink.link(fakesink)

        # tee_postenc branch 2: - hls - hlssink2
        tee_hls_pad = tee_postenc.get_request_pad("src_%u")
        hls_q_pad = hls_queue.get_static_pad("sink")
        tee_hls_pad.link(hls_q_pad)
        hls_queue.link(sink)

        hls_q_pad.add_probe(
            Gst.PadProbeType.BUFFER, make_package_probe(res, encoder)
        )

        # Link audio from global audio tee
        if hasattr(pipeline, "audio_tee"):
            audio_tee_pad = pipeline.audio_tee.get_request_pad("src_%u")
            audio_queue_pad = audio_queue.get_static_pad("sink")
            audio_tee_pad.link(audio_queue_pad)

            audio_pad = audio_queue.get_static_pad("src")
            hls_audio_pad = sink.get_request_pad("audio")
            audio_pad.link(hls_audio_pad)
        else:
            print("Warning: audio_tee not found in pipeline. Skipping audio for this rendition.")


def build_pipeline():
    print(f"Using RTMP input: {RTMP_URL}")
    pipeline = Gst.Pipeline.new("pipeline0")

    src = Gst.ElementFactory.make("rtmpsrc", "rtmp-source")
    src.set_property("location", RTMP_URL)

    demux = Gst.ElementFactory.make("flvdemux", "demux")

    pipeline.add(src)
    pipeline.add(demux)

    src.link(demux)
    demux.connect("pad-added", on_flv_pad_added, pipeline)

    return pipeline

def run():
    print("Starting main()")
    clear_output()

    logger = Logger(telemetry_queue)
    logger_thread = logger.start()

    pipeline = build_pipeline()

    pipeline.set_state(Gst.State.PLAYING)
    print("Pipeline set to PLAYING")

    bus = pipeline.get_bus()
    while True:
        msg = bus.timed_pop_filtered(
            Gst.CLOCK_TIME_NONE,
            Gst.MessageType.ERROR | Gst.MessageType.EOS
        )

        if msg:
            if msg.type == Gst.MessageType.ERROR:
                err, dbg = msg.parse_error()
                print(f"ERROR: {err}, debug: {dbg}")
            elif msg.type == Gst.MessageType.EOS:
                print("End of stream.")
            break

    print("Pipeline stopped")
    pipeline.set_state(Gst.State.NULL)

if __name__ == "__main__":
    run()
