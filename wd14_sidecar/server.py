"""Private, CPU-first WD EVA02 ONNX sidecar. Model weights are cached on NAS."""
import csv
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

MAX_BYTES = 64 * 1024 * 1024
MODEL_PROFILES = {"eva02": {"repo": "SmilingWolf/wd-eva02-large-tagger-v3",
                            "model": "model.onnx", "labels": "selected_tags.csv"}}
PROFILE = os.environ.get("WD14_MODEL_PROFILE", "eva02")
LOCK = threading.Lock()


def prepare_image(raw, size):
    """WD tagger v2/v3 input: white-composited square RGB → BGR NHWC float32."""
    import numpy as np
    from PIL import Image, ImageOps
    with Image.open(BytesIO(raw)) as source:
        source = ImageOps.exif_transpose(source).convert("RGBA")
        canvas = Image.new("RGBA", source.size, "white")
        canvas.alpha_composite(source)
        image = canvas.convert("RGB")
        # Resize proportionally before padding to bound memory even for very
        # wide/tall images; the model sees exactly a white square.
        scale = size / max(image.size)
        image = image.resize((max(1, round(image.width*scale)), max(1, round(image.height*scale))),
                             Image.Resampling.BICUBIC)
        square = Image.new("RGB", (size, size), "white")
        square.paste(image, ((size-image.width)//2, (size-image.height)//2))
        return np.asarray(square, dtype=np.float32)[:, :, ::-1].copy()[None, ...]


class Tagger:
    def __init__(self):
        self.session = None
        self.labels = []
        self.model = MODEL_PROFILES[PROFILE]["repo"]
        self.backend = "CPUExecutionProvider"

    def load(self):
        if self.session is not None:
            return
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        profile = MODEL_PROFILES[PROFILE]
        # CPU is the verified deployment target. Provider selection is isolated
        # here so WebGPU/Vulkan can be qualified independently in future.
        if os.environ.get("WD14_BACKEND", "cpu") != "cpu":
            raise RuntimeError("Only the CPU provider is qualified in this release")
        revision = os.environ.get("WD14_MODEL_REVISION", "main")
        model = hf_hub_download(profile["repo"], profile["model"], revision=revision)
        labels = hf_hub_download(profile["repo"], profile["labels"], revision=revision)
        with open(labels, encoding="utf-8", newline="") as f:
            self.labels = list(csv.DictReader(f))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = int(os.environ.get("WD14_THREADS", "4"))
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(model, sess_options=opts, providers=[self.backend])
        shape = session.get_inputs()[0].shape
        if len(shape) != 4 or not isinstance(shape[1], int) or shape[1] != shape[2] or shape[3] != 3:
            raise ValueError("Unexpected WD model input shape")
        self.size = shape[1]
        self.session = session

    def predict(self, raw):
        with LOCK:
            self.load()
            start = time.perf_counter()
            inp = prepare_image(raw, self.size)
            values = self.session.run(None, {self.session.get_inputs()[0].name: inp})[0][0]
            if len(values) != len(self.labels):
                raise RuntimeError("WD model/label count mismatch")
            tags = [{"tag": row["name"], "confidence": float(score)}
                    for row, score in zip(self.labels, values)
                    if row["category"] in ("0", "1", "3", "4", "5") and 0.05 <= score <= 1]
            tags.sort(key=lambda r: -r["confidence"])
            return {"tags": tags[:2000], "model": self.model, "backend": self.backend,
                    "latency_ms": round((time.perf_counter()-start)*1000)}


TAGGER = Tagger()


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, obj):
        body = json.dumps(obj, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/health":
            self.reply(404, {"error": "not found"})
            return
        self.reply(200, {"model": TAGGER.model, "backend": TAGGER.backend,
                         "loaded": TAGGER.session is not None})

    def do_POST(self):
        if self.path != "/predict" or self.headers.get("Content-Type") != "application/octet-stream":
            self.reply(404, {"error": "not found"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BYTES:
                self.reply(413, {"error": "invalid image size"})
                return
            self.connection.settimeout(60)
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("incomplete image")
            result = TAGGER.predict(raw)
            self.reply(200, result)
        except Exception as exc:
            print("WD14 inference failed:", type(exc).__name__, str(exc), flush=True)
            self.reply(500, {"error": "inference failed; see wd14 container logs"})


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8190), Handler).serve_forever()
