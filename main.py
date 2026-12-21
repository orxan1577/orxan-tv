import time
import subprocess
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()

VIDEOS = [
    "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
    "https://devstreaming-cdn.apple.com/videos/streaming/examples/img_bipbop_adv_example_fmp4/master.m3u8",
]

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

@app.get("/")
def home():
    return {"status": "ORXAN TV 24/7 aktivdir!"}

def generate_tv_stream():
    while True:
        for video_url in VIDEOS:
            try:
                process = subprocess.Popen(
                    [
                        "ffmpeg",
                        "-user_agent", USER_AGENT,
                        "-re",
                        "-fflags", "+genpts",
                        "-i", video_url,
                        "-map", "0:v:0",
                        "-map", "0:a:0",
                        "-c", "copy",
                        "-f", "mpegts",
                        "pipe:1"
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL
                )

                while True:
                    chunk = process.stdout.read(32768)
                    if not chunk:
                        break
                    yield chunk
                process.wait()
            except Exception as e:
                print("Yayim xetasi:", e)
                time.sleep(2)
                continue

@app.get("/orxantv")
def orxan_tv():
    return StreamingResponse(generate_tv_stream(), media_type="video/mp2t")
