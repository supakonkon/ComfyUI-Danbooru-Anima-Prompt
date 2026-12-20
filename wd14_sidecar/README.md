# WD14 / EVA02 candidate tagger

Optional sidecar for the history editor. The UI does not need a Modal GPU,
cloud inference service, torch or ComfyUI runtime in the tagger container.

## TrueNAS / Dockge

Add the following service **inside the existing `comfy_modal` Dockge
stack's `services:`**, beside `comfy_modal`. Do not launch a separate
Compose project. Preserve the existing application service and mounts.
The same network namespace allows the ComfyUI process to contact the
sidecar at `127.0.0.1:8190` without publishing a port.

Create the model directory once with UID/GID 3000:

```sh
sudo install -d -m 0755 -o 3000 -g 3000 /mnt/HGST_4T/Models/image/wd14
```

```yaml
  wd14:
    image: local/danbooru-wd14:eva02-cpu
    pull_policy: build
    build:
      context: /mnt/Airiel/docker/comfy_modal/custom_nodes/ComfyUI-Danbooru-Anima-Prompt/wd14_sidecar
      dockerfile: Dockerfile
    container_name: comfy_wd14
    restart: unless-stopped
    user: "3000:3000"
    network_mode: container:gluetun_tw
    cap_drop: [ALL]
    environment:
      TZ: Asia/Tokyo
      PYTHONUNBUFFERED: "1"
      HF_HOME: /models
      WD14_MODEL_PROFILE: eva02
      WD14_BACKEND: cpu
      WD14_THREADS: "4"
    volumes:
      - type: bind
        source: /mnt/HGST_4T/Models/image/wd14
        target: /models
        bind:
          create_host_path: false
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8190/health', timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
```

Save and deploy the existing stack in Dockge. The `wd14` service appears
in the same stack with separate status and logs. The stack does not need
a second Compose file.

Use **WD14 推論** in the tag editor. The first request downloads
`SmilingWolf/wd-eva02-large-tagger-v3` model and labels from Hugging Face
into the persistent cache, then loads the CPU ONNX session. This is large
and can take considerably longer than subsequent inference. The health
endpoint is live before the model is loaded. Inference never registers tags
or creates usage events: choose individual chips and save explicitly.

The `WD14_MODEL_PROFILE` selects the preprocessing/model contract;
`WD14_THREADS` controls CPU intra-op threads. Optionally set
`WD14_MODEL_REVISION` to an exact Hugging Face commit for reproducibility.
The default backend is CPU. WebGPU/Vulkan is intentionally not enabled
until tested on the target iGPU; a future provider can be added at
`Tagger.load` without changing the client or archive format.

## Real-machine benchmark (after initial model loading)

Choose an existing archive original in the ComfyUI container. This read-only
command sends the same image three times to the private sidecar and reports
the complete latency plus inference/preprocessing latency and top scores.

```sh
sudo docker exec -i -u 3000:3000 comfy_modal /opt/venv/bin/python - /opt/ComfyUI/input/danbooru_history/POST_ID/original-SHA.png <<'PY'
import sys, time, urllib.request, json
with open(sys.argv[1], "rb") as f:
    raw = f.read()
for i in range(3):
    start = time.perf_counter()
    request = urllib.request.Request("http://127.0.0.1:8190/predict", data=raw,
                                    headers={"Content-Type":"application/octet-stream"})
    with urllib.request.urlopen(request, timeout=900) as response:
        result = json.load(response)
    print(json.dumps({"run":i+1, "wall_ms":round((time.perf_counter()-start)*1000),
                     "inference_ms":result["latency_ms"], "backend":result["backend"],
                     "top10":result["tags"][:10]}, ensure_ascii=False))
PY
```

For a future WebGPU provider, require proof of hardware RADV/Vega rather than
llvmpipe, compare top tags/scores against CPU on representative images, and
compare warm latency. Until it demonstrates accurate output and a useful
speedup, CPU is the default.
