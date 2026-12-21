import time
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

def get_stream_url(url):
    cmd = [
        "yt-dlp",
        "--extractor-args", "youtube:player_client=android_vr,ios",
        "-f", "best[ext=mp4]/best",
        "-g",
        url
    ]
    return subprocess.check_output(cmd, text=True).strip().splitlines()[0]

def generate_tv_stream():
    while True:
        for url in VIDEOS:
            try:
                stream_url = get_stream_url(url)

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
            except Exception as e:
                print("Stream xetasi:", e)
                time.sleep(5)
                continue

@app.get("/orxantv")
def orxan_tv():
    return StreamingResponse(generate_tv_stream(), media_type="video/mp2t")
