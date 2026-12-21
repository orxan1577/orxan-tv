import os
import shutil
import subprocess
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()

VIDEOS = [
    "https://www.youtube.com/watch?v=aqz-KE-bpKQ",
    "https://www.youtube.com/watch?v=LXb3EKWsInQ",
]

@app.get("/")
def home():
    return {"status": "ORXAN TV isleyir!"}

def get_yt_cmd(url):
    cmd = ["yt-dlp", "-f", "best[ext=mp4]/best", "-g"]
    if os.path.exists("YT_COOKIES"):
        shutil.copy("YT_COOKIES", "/tmp/yt_cookies.txt")
        cmd.extend(["--cookies", "/tmp/yt_cookies.txt"])
    cmd.append(url)
    return cmd

def generate_tv_stream():
    while True:
        for url in VIDEOS:
            try:
                stream_url = subprocess.check_output(
                    get_yt_cmd(url),
                    text=True
                ).strip().splitlines()[0]

                process = subprocess.Popen(
                    [
                        "ffmpeg", "-re", "-i", stream_url,
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                        "-f", "mpegts", "pipe:1"
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL
                )

                while True:
                    chunk = process.stdout.read(65536)
                    if not chunk:
                        break
                    yield chunk
                process.wait()
            except Exception:
                continue

@app.get("/orxantv")
def orxan_tv():
    return StreamingResponse(generate_tv_stream(), media_type="video/mp2t")
