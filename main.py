import time
import subprocess
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()

# Buraya istenilen sayda birbasa .mp4 ve ya .m3u8 video linkleri elave ede bilersiniz
VIDEOS = [
    "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4",
    "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ElephantsDream.mp4",
    "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/TearsOfSteel.mp4",
]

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
                        "-re",
                        "-reconnect", "1",
                        "-reconnect_streamed", "1",
                        "-reconnect_delay_max", "5",
                        "-i", video_url,
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-tune", "zerolatency",
                        "-c:a", "aac",
                        "-b:a", "128k",
                        "-f", "mpegts",
                        "pipe:1"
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
                print("Yayim xetasi:", e)
                time.sleep(2)
                continue

@app.get("/orxantv")
def orxan_tv():
    return StreamingResponse(generate_tv_stream(), media_type="video/mp2t")
