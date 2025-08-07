import time
import json
from multiprocessing import Queue
from threading import Thread
import os

OUTPUT_DIR = os.getenv("OUTPUT_DIR", "/app/output")
LOG_FILE = f"{OUTPUT_DIR}/metrics.log"
FLUSH_INTERVAL = 0.5  # seconds

class Logger:
    def __init__(self, queue: Queue):
        self.queue = queue
        self.running = True
        self.buffer = []

    def write_loop(self):
        last_flush = time.time()

        while self.running:
            try:
                data = self.queue.get(timeout=0.1)
                self.buffer.append(data)
            except:
                pass

            now = time.time()
            if now - last_flush >= FLUSH_INTERVAL and self.buffer:
                agg = {}

                for entry in self.buffer:
                    rendition = entry.get("rendition")
                    if not rendition:
                        continue
                    if rendition not in agg:
                        agg[rendition] = {}
                    for key, value in entry.items():
                        if key in {"rendition", "timestamp"}:
                            continue
                        if key not in agg[rendition]:
                            agg[rendition][key] = []
                        agg[rendition][key].append(value)

                for rendition, metrics in agg.items():
                    count = len(next(iter(metrics.values()), []))
                    result = {"rendition": rendition, "count": count}
                    for metric_name, values in metrics.items():
                        if all(isinstance(v, (int, float)) for v in values):
                            result[metric_name] = round(sum(values) / len(values), 2)
                        else:
                            result[metric_name] = values

                    path = f"{OUTPUT_DIR}/metrics_{rendition}.log"
                    with open(path, "a") as f:
                        f.write(json.dumps(result) + "\n")

                self.buffer.clear()
                last_flush = now

    def start(self):
        print("[logger] Starting logger thread")
        t = Thread(target=self.write_loop, daemon=True)
        t.start()
        return t

    def stop(self):
        self.running = False
