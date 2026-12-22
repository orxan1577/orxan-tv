import time
import threading
import subprocess
from collections import deque
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()

VIDEOS = [
    "https://files.catbox.moe/ryxzkf.mp4",
    "https://files.catbox.moe/0k22w7.mp4",
    "https://files.catbox.moe/fqh6kl.mp4",
    "https://files.catbox.moe/3jvkft.mp4",
    "https://files.catbox.moe/vw01fx.mp4",
    "https://files.catbox.moe/1f3w6a.mp4",
    "https://files.catbox.moe/xbs7ez.mp4",
    "https://files.catbox.moe/tf08q2.mp4",
    "https://files.catbox.moe/q3nkb7.mp4",
    "https://files.catbox.moe/yk8j0f.mp4",
    "https://files.catbox.moe/ynx5ww.mp4",
    "https://files.catbox.moe/ii55o1.mp4",
]

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"

clients = []
lock = threading.Lock()
current_video = {"index": 0, "url": ""}

def broadcast_loop():
    while True:
        for idx, url in enumerate(VIDEOS):
            current_video["index"] = idx + 1
            current_video["url"] = url
            p = subprocess.Popen(
                [
                    "ffmpeg",
                    "-user_agent", UA,
                    "-re",
                    "-i", url,
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-tune", "zerolatency",
                    "-g", "30",
                    "-keyint_min", "30",
                    "-sc_threshold", "0",
                    "-b:v", "1200k",
                    "-maxrate", "1200k",
                    "-bufsize", "2400k",
                    "-s", "854x480",
                    "-c:a", "aac",
                    "-b:a", "128k",
                    "-ar", "44100",
                    "-ac", "2",
                    "-mpegts_flags", "+resend_headers",
                    "-f", "mpegts",
                    "pipe:1"
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL
            )
            while True:
                chunk = p.stdout.read(32768)
                if not chunk:
                    break
                with lock:
                    for q in list(clients):
                        q.append(chunk)
                        if len(q) > 100:
                            q.popleft()
            p.wait()

@app.on_event("startup")
def start_broadcast():
    t = threading.Thread(target=broadcast_loop, daemon=True)
    t.start()

@app.get("/")
def home():
    return {
        "status": "ORXAN TV CANLI EFIR AKTIVDIR",
        "umumi_video": len(VIDEOS),
        "hazirda_geden_video": current_video["index"],
        "izleyici_sayi": len(clients)
    }

def client_stream():
    q = deque()
    with lock:
        clients.append(q)
    try:
        while True:
            if q:
                yield q.popleft()
            else:
                time.sleep(0.01)
    finally:
        with lock:
            if q in clients:
                clients.remove(q)

@app.get("/orxantv")
def tv():
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    return StreamingResponse(client_stream(), media_type="video/mp2t", headers=headers)
