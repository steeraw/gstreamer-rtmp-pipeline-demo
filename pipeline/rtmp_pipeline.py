import os
import gi
import shutil

gi.require_version('Gst', '1.0')
from gi.repository import Gst

# Set the GST_DEBUG environment variable to control GStreamer logging level
os.environ["GST_DEBUG"] = "3"

Gst.init(None)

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
    
    print("📄 Static master.m3u8 written.")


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
        fakesink = Gst.ElementFactory.make("fakesink", "audio-fakesink")
        pipeline.add(fakesink)
        fakesink.sync_state_with_parent()
        pad.link(fakesink.get_static_pad("sink"))
        print("Linked audio pad to fakesink (temporary)")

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
        q = Gst.ElementFactory.make("queue", None)
        videoconvert = Gst.ElementFactory.make("videoconvert", None)
        scale = Gst.ElementFactory.make("videoscale", None)
        capsfilter = Gst.ElementFactory.make("capsfilter", None)
        encoder = Gst.ElementFactory.make("x264enc", None)
        sink = Gst.ElementFactory.make("hlssink2", f"hls-sink-video-{res}")

        caps = Gst.Caps.from_string(
            f"video/x-raw,width={config['width']},height={config['height']}"
        )
        capsfilter.set_property("caps", caps)

        encoder.set_property("bitrate", config["bitrate"])
        encoder.set_property("speed-preset", "superfast")
        encoder.set_property("tune", "zerolatency")

        sink.set_property("playlist-location", f"{OUTPUT_DIR}/{res}/{res}.m3u8")
        sink.set_property("location", f"{OUTPUT_DIR}/{res}/segment_{res}_%05d.ts")
        sink.set_property("target-duration", 4)
        sink.set_property("max-files", 5)

        for el in [q, videoconvert, scale, capsfilter, encoder, sink]:
            if not el:
                print(f"Failed to create element for {res}")
                return
            pipeline.add(el)
            el.sync_state_with_parent()

        tee_pad = tee.get_request_pad("src_%u")
        if not tee_pad:
            print("Failed to get tee pad")
            continue
        q_pad = q.get_static_pad("sink")
        tee_pad.link(q_pad)

        q.link(videoconvert)
        videoconvert.link(scale)
        scale.link(capsfilter)
        capsfilter.link(encoder)
        encoder.link(sink)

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
