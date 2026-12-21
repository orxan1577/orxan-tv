import os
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

def prepare_netscape_cookies():
    if not os.path.exists("YT_COOKIES"):
        return None
    with open("YT_COOKIES", "r", encoding="utf-8", errors="ignore") as f:
        raw = f.read().strip()

    if (raw.startswith("b'") and raw.endswith("'")) or (raw.startswith('b"') and raw.endswith('"')):
        raw = raw[2:-1]
    raw = raw.replace("\\n", "").replace("\n", "").replace("\r", "").strip()

    if raw.startswith("# Netscape") or "\t" in raw:
        with open("/tmp/yt_cookies.txt", "w", encoding="utf-8") as out:
            out.write(raw)
        return "/tmp/yt_cookies.txt"

    lines = ["# Netscape HTTP Cookie File"]
    for part in raw.split(";"):
        part = part.strip()
        if "=" in part:
            name, value = part.split("=", 1)
            lines.append(f".youtube.com\tTRUE\t/\tTRUE\t2147483647\t{name.strip()}\t{value.strip()}")

    with open("/tmp/yt_cookies.txt", "w", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")
    return "/tmp/yt_cookies.txt"

def get_yt_cmd(url):
    cmd = ["yt-dlp", "-f", "best[ext=mp4]/best", "-g"]
    cookie_path = prepare_netscape_cookies()
    if cookie_path:
        cmd.extend(["--cookies", cookie_path])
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
            except Exception as e:
                print("Stream xetasi:", e)
                time.sleep(10)
                continue

@app.get("/orxantv")
def orxan_tv():
    return StreamingResponse(generate_tv_stream(), media_type="video/mp2t")
