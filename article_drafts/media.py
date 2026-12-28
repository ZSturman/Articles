"""Call the media worker in its own Python environment; keep articles independent of Notion."""
import json
import shutil
import subprocess
import os
import uuid
from pathlib import Path
from .local import atomic, digest


def render(config, folder, proposal, progress):
    root = Path(config["media_pipeline_root"]).expanduser()
    python = root / ".venv/bin/python"
    if not python.is_file():
        raise ValueError(f"Media worker interpreter is missing at {python}; configure media_pipeline_root")
    request = {"prompt": proposal["prompt"], "workflow_key": config.get("article_media_workflow", "flux2-klein-quality"),
               "width": 1024, "height": 768, "output_directory": str(folder / ".media-runs"), "proposal_id": proposal["id"]}
    signature = digest(request)
    tracker_path = folder / ".media-runs" / (proposal["id"] + "-request.json")
    tracker = json.loads(tracker_path.read_text()) if tracker_path.exists() else {}
    current_asset = folder / proposal.get("asset", "")
    current_hash = digest(current_asset.read_bytes()) if current_asset.is_file() else ""
    pending = tracker.get("signature") == signature and (not tracker.get("output_hash") or tracker["output_hash"] != current_hash)
    nonce = tracker["nonce"] if pending else uuid.uuid4().hex
    tracker = {"signature": signature, "nonce": nonce, "output_hash": tracker.get("output_hash", "") if pending else ""}
    atomic(tracker_path, json.dumps(tracker))
    request["render_id"] = nonce
    request_path = folder / ".media-request.json"
    atomic(request_path, json.dumps(request))
    progress("Rendering with local ComfyUI · saved runs can resume after interruption")
    environment = {**os.environ, "PYTHONPATH": str(root / "src") + os.pathsep + os.environ.get("PYTHONPATH", "")}
    def worker():
        result = subprocess.run([str(python), "-m", "media_pipeline.local_render", "--request", str(request_path)], cwd=root,
            env=environment, capture_output=True, text=True, timeout=int(config.get("media_timeout_seconds", 7300)))
        try:
            data = json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise ValueError("Media worker returned no result: " + result.stderr[-500:])
        return result, data
    result, data = worker()
    if data.get("status") != "ok" and "Cannot reach ComfyUI" in data.get("reason", ""):
        progress("Starting the installed local ComfyUI server")
        started = subprocess.run([str(python), "-m", "media_pipeline", "comfy", "start", "--timeout-seconds", "90"],
            cwd=root, env=environment, capture_output=True, text=True, timeout=110)
        if started.returncode:
            raise ValueError("ComfyUI could not start: " + (started.stderr or started.stdout)[-500:])
        result, data = worker()
    if result.returncode or data.get("status") != "ok":
        raise ValueError(data.get("reason", "ComfyUI generation failed"))
    source = Path(data["output"])
    target = folder / "images" / (digest(source.read_bytes())[:16] + source.suffix.lower())
    target.parent.mkdir(exist_ok=True)
    shutil.copy2(source, target)
    tracker["output_hash"] = digest(source.read_bytes())
    atomic(tracker_path, json.dumps(tracker))
    return str(target.relative_to(folder))
