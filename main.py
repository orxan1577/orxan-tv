import time
import subprocess
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()

# Buraya elave etdiyiniz 13 video 24/7 novbe ile dayanmadan gedecek
VIDEOS = [
    "https://files.catbox.moe/37sid7.mp4",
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

@app.get("/")
def home():
    return {"status": "ORXAN TV 24/7 aktivdir!", "video_sayi": len(VIDEOS)}

def stream():
    while True:
        for url in VIDEOS:
            p = subprocess.Popen(
                [
                    "ffmpeg",
                    "-user_agent", UA,
                    "-re",
                    "-fflags", "+genpts",
                    "-i", url,
                    "-c", "copy",
                    "-f", "mpegts",
                    "pipe:1"
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL
            )
            while chunk := p.stdout.read(32768):
                yield chunk
            p.wait()
            time.sleep(1)

@app.get("/orxantv")
def tv():
    return StreamingResponse(stream(), media_type="video/mp2t")
