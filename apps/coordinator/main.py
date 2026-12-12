from pathlib import Path
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[2]
app = FastAPI(title="SWARM M0", version="0.1.0")

@app.get("/health")
def health():
    return {"status": "ok", "phase": "M0", "distributed_execution": False}

@app.get("/reference/")
def reference():
    return FileResponse(ROOT / "SWARM-Final.html", media_type="text/html")

app.mount("/runtime", StaticFiles(directory=ROOT / "packages" / "worker-runtime"), name="runtime")
app.mount("/kernels", StaticFiles(directory=ROOT / "packages" / "compute-kernels"), name="kernels")
