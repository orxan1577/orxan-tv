import os
import json
import time
import glob
import base64
import threading
import subprocess
import urllib.request
from datetime import datetime, timezone, timedelta
from collections import deque
from urllib.parse import unquote

from fastapi import FastAPI, Body, Request
from fastapi.responses import (
    StreamingResponse, HTMLResponse, Response, FileResponse,
    RedirectResponse
)

app = FastAPI()

# =========================================================
# ORXAN TV SETTINGS
# =========================================================

GITHUB_REPO = "orxan1577/orxan-tv"
GITHUB_BRANCH = "main"

PLAYLIST_FILE = "videos.json"
TICKER_FILE = "ticker.txt"
LOGO_IMAGE_FILE = "channel_logo.png"
EPG_FILE = "epg.json"
STATE_FILE = "player_state.json"
COOKIES_FILE = "yt_cookies.txt"
LIVE_SOURCE_FILE = "live_source.json"

GALLERY_QUEUE_DIR = "/tmp/gallery_queue"
HLS_DIR = "/tmp/orxan_hls"
HLS_PLAYLIST = os.path.join(HLS_DIR, "index.m3u8")
HLS_SEGMENT_PATTERN = os.path.join(HLS_DIR, "seg_%06d.ts")

os.makedirs(GALLERY_QUEUE_DIR, exist_ok=True)
os.makedirs(HLS_DIR, exist_ok=True)

DEFAULT_TICKER = (
    "ORXAN TV CANLI YAYIM — XOŞ İZLƏMƏLƏR! "
    "• REKLAM VƏ ƏLAQƏ ÜÇÜN: 050 893 24 36 • "
)

DEFAULT_EPG = {
    "title": "ORXAN TV — Canlı Yayım",
    "desc": "24/7 fasiləsiz musiqi, meyxana, maraqlı videolar və canlı efir.",
    "auto_video": True
}

DEFAULT_VIDEOS = [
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

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# =========================================================
# LOCKS AND VIEWERS
# =========================================================

github_sync_lock = threading.Lock()
viewer_lock = threading.Lock()
cam_lock = threading.Lock()
producer_lock = threading.Lock()

viewer_sessions = {}

state = {
    "mode": "AVTOMATIK 24/7 EFIR",
    "current_url": "",
    "override_url": None,
    "override_label": None,
    "live_source_url": "",
    "playing_gallery": False,
    "camera_live": False,
    "cam_last_ping": 0.0,
    "process": None,
    "cam_process": None,
    "last_ffmpeg_error": "",
    "bytes_sent": 0
}

# =========================================================
# GITHUB SYNC
# =========================================================

def get_github_token():
    return (os.environ.get("GITHUB_TOKEN") or "").strip()


def _github_upsert_worker(repo_path, raw_bytes, commit_msg):
    token = get_github_token()
    if not token:
        return

    with github_sync_lock:
        api_url = (
            f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
        )
        headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "ORXAN-TV-Panel",
            "Content-Type": "application/json"
        }

        sha = None
        try:
            req = urllib.request.Request(
                f"{api_url}?ref={GITHUB_BRANCH}",
                headers=headers
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                info = json.loads(resp.read().decode("utf-8"))
                sha = info.get("sha")
        except Exception:
            pass

        payload = {
            "message": commit_msg,
            "content": base64.b64encode(raw_bytes).decode("ascii"),
            "branch": GITHUB_BRANCH
        }

        if sha:
            payload["sha"] = sha

        try:
            req = urllib.request.Request(
                api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="PUT"
            )
            with urllib.request.urlopen(req, timeout=20):
                pass
        except Exception as e:
            print("GitHub upload error:", e)


def _github_delete_worker(repo_path, commit_msg):
    token = get_github_token()
    if not token:
        return

    with github_sync_lock:
        api_url = (
            f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
        )
        headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "ORXAN-TV-Panel",
            "Content-Type": "application/json"
        }

        try:
            req = urllib.request.Request(
                f"{api_url}?ref={GITHUB_BRANCH}",
                headers=headers
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                info = json.loads(resp.read().decode("utf-8"))

            sha = info.get("sha")
            if not sha:
                return

            payload = {
                "message": commit_msg,
                "sha": sha,
                "branch": GITHUB_BRANCH
            }

            req = urllib.request.Request(
                api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="DELETE"
            )
            with urllib.request.urlopen(req, timeout=20):
                pass

        except Exception as e:
            print("GitHub delete error:", e)


def sync_file_to_github(repo_path, raw_bytes, commit_msg):
    if get_github_token():
        threading.Thread(
            target=_github_upsert_worker,
            args=(repo_path, raw_bytes, commit_msg),
            daemon=True
        ).start()


def delete_file_from_github(repo_path, commit_msg):
    if get_github_token():
        threading.Thread(
            target=_github_delete_worker,
            args=(repo_path, commit_msg),
            daemon=True
        ).start()


# =========================================================
# FILE STORAGE
# =========================================================

def load_live_source():
    try:
        with open(LIVE_SOURCE_FILE, "r", encoding="utf-8") as f:
            return str(json.load(f).get("url", "")).strip()
    except Exception:
        return ""


def save_live_source(url, sync_gh=True):
    raw = json.dumps(
        {"url": url.strip(), "updated_at": time.time()},
        ensure_ascii=False,
        indent=2
    ).encode("utf-8")

    with open(LIVE_SOURCE_FILE, "wb") as f:
        f.write(raw)

    if sync_gh:
        sync_file_to_github(
            LIVE_SOURCE_FILE,
            raw,
            "Update live source URL from admin panel"
        )


def load_saved_index():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return int(json.load(f).get("index", 0))
    except Exception:
        return 0


def save_current_index(idx):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"index": idx, "updated_at": time.time()}, f)
    except Exception:
        pass


def load_videos():
    try:
        with open(PLAYLIST_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception:
        pass

    save_videos(DEFAULT_VIDEOS, sync_gh=False)
    return list(DEFAULT_VIDEOS)


def save_videos(video_list, sync_gh=True):
    raw = json.dumps(
        video_list, ensure_ascii=False, indent=2
    ).encode("utf-8")

    with open(PLAYLIST_FILE, "wb") as f:
        f.write(raw)

    if sync_gh:
        sync_file_to_github(
            PLAYLIST_FILE,
            raw,
            "Update playlist from admin panel"
        )


def load_epg():
    try:
        with open(EPG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return {
                    "title": data.get("title", DEFAULT_EPG["title"]),
                    "desc": data.get("desc", DEFAULT_EPG["desc"]),
                    "auto_video": bool(data.get("auto_video", True))
                }
    except Exception:
        pass

    save_epg(DEFAULT_EPG, sync_gh=False)
    return dict(DEFAULT_EPG)


def save_epg(epg_data, sync_gh=True):
    raw = json.dumps(
        epg_data, ensure_ascii=False, indent=2
    ).encode("utf-8")

    with open(EPG_FILE, "wb") as f:
        f.write(raw)

    if sync_gh:
        sync_file_to_github(
            EPG_FILE, raw, "Update EPG from admin panel"
        )


def load_ticker():
    try:
        with open(TICKER_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        save_ticker(DEFAULT_TICKER, sync_gh=False)
        return DEFAULT_TICKER


def save_ticker(text, sync_gh=True):
    clean = text.replace("\n", " ").replace("\r", " ").strip()
    out_str = (clean + "     •     ") if clean else " "
    raw = out_str.encode("utf-8")

    with open(TICKER_FILE, "wb") as f:
        f.write(raw)

    if sync_gh:
        sync_file_to_github(
            TICKER_FILE, raw, "Update ticker from admin panel"
        )


VIDEOS = load_videos()
CURRENT_EPG = load_epg()
CURRENT_TICKER = load_ticker()
save_ticker(CURRENT_TICKER, sync_gh=False)
state["live_source_url"] = load_live_source()

# =========================================================
# HELPERS
# =========================================================

def has_logo_image():
    return (
        os.path.exists(LOGO_IMAGE_FILE)
        and os.path.getsize(LOGO_IMAGE_FILE) > 0
    )


def has_yt_cookies():
    return (
        os.path.exists(COOKIES_FILE)
        and os.path.getsize(COOKIES_FILE) > 10
    )


def is_youtube_url(url):
    u = (url or "").lower()
    return "youtube.com/" in u or "youtu.be/" in u


def resolve_stream_urls(url):
    if not is_youtube_url(url):
        return [url], ""

    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        "-f",
        "best[height<=480][ext=mp4]/bestvideo[height<=480]+bestaudio/best[height<=480]/best",
        "-g"
    ]

    if has_yt_cookies():
        cmd.extend(["--cookies", COOKIES_FILE])
    else:
        cmd.extend([
            "--extractor-args",
            "youtube:player_client=android,ios,web"
        ])

    cmd.append(url)

    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60
        )

        lines = [
            line.strip()
            for line in res.stdout.splitlines()
            if line.strip().startswith("http")
        ]

        if lines:
            return lines[:2], ""

        err = (res.stderr or "").strip().splitlines()
        short_err = err[-1] if err else "Link çıxarılmadı"

        if (
            "Sign in to confirm" in res.stderr
            or "bot" in res.stderr.lower()
        ):
            short_err = "YouTube bot bloku! Paneldən Cookies əlavə edin."

        return [], short_err

    except Exception as e:
        return [], str(e)


def get_gallery_queue():
    files = sorted(
        glob.glob(os.path.join(GALLERY_QUEUE_DIR, "*.mp4"))
    )
    return [
        f for f in files
        if os.path.isfile(f) and os.path.getsize(f) > 0
    ]


def clear_gallery_queue():
    for f in glob.glob(os.path.join(GALLERY_QUEUE_DIR, "*")):
        try:
            os.remove(f)
        except Exception:
            pass


def clear_hls_files():
    os.makedirs(HLS_DIR, exist_ok=True)

    for f in glob.glob(os.path.join(HLS_DIR, "*")):
        try:
            if os.path.isfile(f):
                os.remove(f)
        except Exception:
            pass


def terminate_ffmpeg(proc):
    if not proc:
        return

    try:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=4)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def parse_device_info(user_agent):
    ua = (user_agent or "").lower()

    if not ua:
        return "📺 IPTV Pleyer (Naməlum)"
    if "televizo" in ua:
        return "📱 Televizo Pleyer"
    if "tivimate" in ua:
        return "📺 TiviMate"
    if "ott" in ua or "navigator" in ua:
        return "📺 OTT Navigator"
    if "smarters" in ua or "smart" in ua:
        return "📱 IPTV Smart Player"
    if "vlc" in ua or "libvlc" in ua:
        return "💻 VLC Media Player"
    if "exoplayer" in ua or "dalvik" in ua:
        return "📱 Android IPTV Pleyer"
    if "tizen" in ua or "samsung" in ua:
        return "📺 Samsung Smart TV"
    if "webos" in ua or "lg" in ua:
        return "📺 LG Smart TV"
    if "iphone" in ua or "ipad" in ua:
        return "🍏 iPhone / iPad"
    if "android" in ua:
        return "📱 Android Cihaz"
    if "windows" in ua or "chrome" in ua or "safari" in ua:
        return "🌐 Veb Brauzer"

    return f"📡 {user_agent[:35]}"


def register_viewer(request):
    forwarded = request.headers.get("x-forwarded-for")
    ip = (
        forwarded.split(",")[0].strip()
        if forwarded
        else (
            request.client.host
            if request.client else "Naməlum IP"
        )
    )

    ua = request.headers.get("user-agent", "")

    with viewer_lock:
        viewer_sessions[ip] = {
            "ip": ip,
            "device": parse_device_info(ua),
            "raw_ua": ua,
            "last_seen": time.time()
        }


def get_unique_viewers():
    now = time.time()

    with viewer_lock:
        expired = [
            ip for ip, item in viewer_sessions.items()
            if now - item["last_seen"] > 35
        ]

        for ip in expired:
            viewer_sessions.pop(ip, None)

        return [
            {
                "ip": item["ip"],
                "device": item["device"],
                "raw_ua": item["raw_ua"]
            }
            for item in viewer_sessions.values()
        ]


def read_ffmpeg_stderr(proc):
    try:
        for line in iter(proc.stderr.readline, b""):
            txt = line.decode(
                "utf-8", errors="ignore"
            ).strip()

            if txt:
                state["last_ffmpeg_error"] = txt[-500:]
    except Exception:
        pass


# =========================================================
# VIDEO FILTERS
# =========================================================

def build_ffmpeg_video_args(width=640, height=360, audio_input_index=0):
    use_logo = has_logo_image()
    use_ticker = bool(CURRENT_TICKER.strip())
    logo_idx = audio_input_index + 1

    if use_logo:
        v_chain = (
            f"[0:v]scale={width}:{height},format=yuv420p"
        )

        if use_ticker:
            v_chain += (
                ",drawbox=x=0:y=ih-36:w=iw:h=36:"
                "color=black@0.75:t=fill,"
                f"drawtext=textfile={TICKER_FILE}:reload=1:"
                "fontcolor=white:fontsize=20:"
                "y=h-27:x=w-mod(t*90\\,w+tw)"
            )

        v_chain += "[bg];"

        logo_chain = (
            f"[{logo_idx}:v]"
            "crop=in_w:min(in_h\\,in_w*0.52),"
            "scale=135:-1,format=rgba,"
            "colorkey=black:0.18:0.12[lg];"
            "[bg][lg]overlay=W-w-8:6[outv]"
        )

        return (
            ["-i", LOGO_IMAGE_FILE],
            [
                "-filter_complex", v_chain + logo_chain,
                "-map", "[outv]",
                "-map", f"{audio_input_index}:a?"
            ]
        )

    filters = [
        f"scale={width}:{height},format=yuv420p",
        "drawtext=text='OmTv':fontcolor=white:fontsize=24:"
        "box=1:boxcolor=black@0.55:boxborderw=8:"
        "x=w-tw-12:y=10"
    ]

    if use_ticker:
        filters.append(
            "drawbox=x=0:y=ih-36:w=iw:h=36:"
            "color=black@0.75:t=fill,"
            f"drawtext=textfile={TICKER_FILE}:reload=1:"
            "fontcolor=white:fontsize=20:"
            "y=h-27:x=w-mod(t*90\\,w+tw)"
        )

    if audio_input_index == 0:
        return [], ["-vf", ",".join(filters)]

    return (
        [],
        [
            "-vf", ",".join(filters),
            "-map", "0:v",
            "-map", f"{audio_input_index}:a?"
        ]
    )


# =========================================================
# HLS PRODUCER
# =========================================================

def build_hls_output_args():
    return [
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-threads", "2",
        "-profile:v", "baseline",
        "-level", "3.0",
        "-r", "24",
        "-g", "48",
        "-keyint_min", "48",
        "-sc_threshold", "0",
        "-force_key_frames", "expr:gte(t,n_forced*2)",
        "-b:v", "650k",
        "-maxrate", "750k",
        "-bufsize", "1300k",
        "-c:a", "aac",
        "-b:a", "96k",
        "-ar", "44100",
        "-ac", "2",
        "-f", "hls",
        "-hls_time", "2",
        "-hls_list_size", "8",
        "-hls_delete_threshold", "3",
        "-hls_start_number_source", "epoch",
        "-hls_flags",
        "delete_segments+append_list+omit_endlist+independent_segments",
        "-hls_base_url", "/hls/",
        "-hls_segment_filename", HLS_SEGMENT_PATTERN,
        HLS_PLAYLIST
    ]


def play_single_video(url, display_label=None):
    with producer_lock:
        state["current_url"] = (
            display_label if display_label else url
        )
        state["last_ffmpeg_error"] = ""
        state["bytes_sent"] = 0

        stream_urls, err = resolve_stream_urls(url)

        if not stream_urls:
            state["current_url"] = (
                f"⚠️ Açılmadı ({err}): {url}"
            )
            time.sleep(3)
            return

        clear_hls_files()

        audio_idx = 1 if len(stream_urls) > 1 else 0

        extra_inputs, filter_args = build_ffmpeg_video_args(
            640, 360, audio_input_index=audio_idx
        )

        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "warning",
            "-fflags", "+genpts+discardcorrupt",
            "-probesize", "5000000",
            "-analyzeduration", "5000000"
        ]

        for source in stream_urls:
            source = str(source)

            if source.startswith("http"):
                cmd.extend([
                    "-user_agent", UA,
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5"
                ])

            if ".m3u8" not in source.lower():
                cmd.append("-re")

            cmd.extend(["-i", source])

        cmd.extend(extra_inputs)
        cmd.extend(filter_args)
        cmd.extend(build_hls_output_args())

        proc = None

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE
            )

            state["process"] = proc

            threading.Thread(
                target=read_ffmpeg_stderr,
                args=(proc,),
                daemon=True
            ).start()

            proc.wait()

        except Exception as e:
            state["last_ffmpeg_error"] = str(e)

        finally:
            if state.get("process") is proc:
                state["process"] = None

        time.sleep(1)


# =========================================================
# CAMERA
# =========================================================

def stop_camera_internal():
    with cam_lock:
        state["camera_live"] = False

        cp = state.get("cam_process")
        state["cam_process"] = None

        if cp:
            try:
                if cp.stdin and not cp.stdin.closed:
                    cp.stdin.close()
            except Exception:
                pass

            try:
                cp.wait(timeout=4)
            except Exception:
                terminate_ffmpeg(cp)


# =========================================================
# AUTOMATIC BROADCAST LOOP
# =========================================================

def broadcast_loop():
    idx = load_saved_index()

    while True:
        try:
            if state["camera_live"]:
                if time.time() - state["cam_last_ping"] > 15:
                    stop_camera_internal()
                else:
                    time.sleep(0.2)
                    continue

            q_files = get_gallery_queue()

            if q_files:
                next_file = q_files[0]
                remaining = len(q_files)

                orig_name = os.path.basename(
                    next_file
                ).split("_", 1)[-1]

                state["playing_gallery"] = True
                state["mode"] = (
                    f"📱 QALEREYA YAYIMI "
                    f"(Növbədə {remaining} video qalıb)"
                )

                play_single_video(
                    next_file,
                    f"📱 Qalereya Videosu: {orig_name}"
                )

                state["playing_gallery"] = False

                try:
                    if os.path.exists(next_file):
                        os.remove(next_file)
                except Exception:
                    pass

                continue

            if state.get("live_source_url"):
                live_url = state["live_source_url"]
                state["mode"] = "📡 CANLI YAYIM (AVTOMATİK 24/7)"

                play_single_video(
                    live_url,
                    f"📡 Canlı Yayım: {live_url}"
                )

                time.sleep(1)
                continue

            if state["override_url"]:
                special_url = state["override_url"]
                special_label = state["override_label"]

                state["override_url"] = None
                state["override_label"] = None
                state["mode"] = "XÜSUSİ VIDEO YAYIMI"

                play_single_video(special_url, special_label)
                continue

            if not VIDEOS:
                state["mode"] = "SİYAHI BOŞDUR (LINK ƏLAVƏ EDİN)"
                state["current_url"] = "-"
                time.sleep(1)
                continue

            if idx >= len(VIDEOS):
                idx = 0

            save_current_index(idx)

            state["mode"] = (
                f"AVTOMATİK 24/7 EFİR ({idx + 1}/{len(VIDEOS)})"
            )

            url = VIDEOS[idx]
            play_single_video(url)

            if (
                not state["override_url"]
                and not state.get("live_source_url")
                and not state["camera_live"]
                and not get_gallery_queue()
                and VIDEOS
            ):
                idx = (idx + 1) % len(VIDEOS)
                save_current_index(idx)

        except Exception as e:
            state["last_ffmpeg_error"] = str(e)
            time.sleep(2)


@app.on_event("startup")
def start_broadcast():
    threading.Thread(
        target=broadcast_loop,
        daemon=True
    ).start()


# =========================================================
# EPG
# =========================================================

def xml_escape(text):
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


@app.get("/epg.xml")
def get_epg_xml():
    az_tz = timezone(timedelta(hours=4))
    now = datetime.now(az_tz)
    hour_start = now.replace(
        minute=0, second=0, microsecond=0
    )

    title_text = CURRENT_EPG.get(
        "title", "ORXAN TV — Canlı Yayım"
    )
    desc_text = CURRENT_EPG.get("desc", "")

    if state["camera_live"]:
        title_text = f"🔴 CANLI YAYIM: {title_text}"
        desc_text = (
            f"Hazırda telefon kamerasından canlı efir gedir. "
            f"{desc_text}"
        )
    elif CURRENT_EPG.get("auto_video", True) and state["current_url"]:
        desc_text = (
            f"{desc_text} | Efirdə: {state['current_url']} "
            f"({state['mode']})"
        )

    safe_title = xml_escape(title_text)
    safe_desc = xml_escape(desc_text)

    programmes_xml = ""

    for h in range(-2, 24):
        p_start = hour_start + timedelta(hours=h)
        p_stop = p_start + timedelta(hours=1)

        start_str = p_start.strftime("%Y%m%d%H%M%S %z")
        stop_str = p_stop.strftime("%Y%m%d%H%M%S %z")

        programmes_xml += f"""
  <programme start="{start_str}" stop="{stop_str}" channel="orxantv">
    <title lang="az">{safe_title}</title>
    <desc lang="az">{safe_desc}</desc>
  </programme>
"""

    xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv generator-info-name="ORXAN TV EPG">
  <channel id="orxantv">
    <display-name lang="az">ORXAN TV</display-name>
    <display-name lang="az">OmTv</display-name>
  </channel>
{programmes_xml}
</tv>"""

    return Response(
        content=xml_content,
        media_type="application/xml; charset=utf-8"
    )


# =========================================================
# LOGO API
# =========================================================

@app.post("/api/upload_logo")
async def api_upload_logo(request: Request):
    try:
        data = await request.body()

        if not data:
            return {"ok": False, "error": "Şəkil boşdur"}

        with open(LOGO_IMAGE_FILE, "wb") as f:
            f.write(data)

        sync_file_to_github(
            LOGO_IMAGE_FILE,
            data,
            "Upload channel logo from admin panel"
        )

        terminate_ffmpeg(state.get("process"))
        return {"ok": True}

    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/delete_logo")
def api_delete_logo():
    if os.path.exists(LOGO_IMAGE_FILE):
        try:
            os.remove(LOGO_IMAGE_FILE)
        except Exception:
            pass

    delete_file_from_github(
        LOGO_IMAGE_FILE,
        "Delete channel logo from admin panel"
    )

    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


# =========================================================
# GALLERY UPLOAD
# =========================================================

@app.post("/api/upload_play")
async def api_upload_play(request: Request):
    try:
        raw_name = unquote(
            request.headers.get("x-file-name", "video.mp4")
        )

        safe_name = "".join(
            c for c in raw_name
            if c.isalnum() or c in "._-"
        ) or "video.mp4"

        if not safe_name.lower().endswith(".mp4"):
            safe_name += ".mp4"

        ts = int(time.time() * 1000)

        temp_part = os.path.join(
            GALLERY_QUEUE_DIR,
            f"{ts}_{safe_name}.part"
        )

        final_path = os.path.join(
            GALLERY_QUEUE_DIR,
            f"{ts}_{safe_name}"
        )

        total = 0

        with open(temp_part, "wb") as f:
            async for chunk in request.stream():
                if chunk:
                    f.write(chunk)
                    total += len(chunk)

        if total > 0 and os.path.exists(temp_part):
            os.replace(temp_part, final_path)

            stop_camera_internal()

            if not state["playing_gallery"]:
                terminate_ffmpeg(state.get("process"))

            return {
                "ok": True,
                "queue_count": len(get_gallery_queue())
            }

        if os.path.exists(temp_part):
            os.remove(temp_part)

        return {"ok": False, "error": "Fayl boşdur"}

    except Exception as e:
        return {"ok": False, "error": str(e)}


# =========================================================
# CAMERA API
# =========================================================

@app.post("/api/cam_start")
def api_cam_start():
    stop_camera_internal()

    terminate_ffmpeg(state.get("process"))
    state["process"] = None

    clear_hls_files()

    state["camera_live"] = True
    state["cam_last_ping"] = time.time()
    state["mode"] = "🔴 CANLI KAMERA YAYIMI (TELEFON)"
    state["current_url"] = "Telefon Kamerası (Canlı Efir)"

    extra_inputs, filter_args = build_ffmpeg_video_args(
        640, 360, audio_input_index=0
    )

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "warning",
        "-fflags", "+genpts+discardcorrupt",
        "-f", "webm",
        "-i", "pipe:0"
    ]

    cmd.extend(extra_inputs)
    cmd.extend(filter_args)
    cmd.extend(build_hls_output_args())

    try:
        cam_proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE
        )

        state["cam_process"] = cam_proc

        threading.Thread(
            target=read_ffmpeg_stderr,
            args=(cam_proc,),
            daemon=True
        ).start()

        return {"ok": True}

    except Exception as e:
        state["camera_live"] = False
        state["last_ffmpeg_error"] = str(e)
        return {"ok": False, "error": str(e)}


@app.post("/api/cam_chunk")
async def api_cam_chunk(request: Request):
    if not state["camera_live"]:
        return {"ok": False, "error": "Kamera aktiv deyil"}

    data = await request.body()
    state["cam_last_ping"] = time.time()

    with cam_lock:
        cp = state.get("cam_process")

        if cp and cp.stdin and cp.poll() is None:
            try:
                cp.stdin.write(data)
                cp.stdin.flush()
                return {"ok": True}
            except Exception as e:
                state["last_ffmpeg_error"] = str(e)
                return {"ok": False, "error": str(e)}

        return {
            "ok": False,
            "error": "FFmpeg prosesi dayandı"
        }


@app.post("/api/cam_stop")
def api_cam_stop():
    stop_camera_internal()
    return {"ok": True}


# =========================================================
# COOKIES / EPG / TICKER APIs
# =========================================================

@app.post("/api/cookies")
def api_cookies(data: dict = Body(...)):
    c_text = str(data.get("cookies", "")).strip()

    if c_text:
        with open(COOKIES_FILE, "w", encoding="utf-8") as f:
            f.write(c_text + "\n")
    elif os.path.exists(COOKIES_FILE):
        os.remove(COOKIES_FILE)

    return {"ok": True}


@app.post("/api/epg")
def api_epg(data: dict = Body(...)):
    global CURRENT_EPG

    CURRENT_EPG = {
        "title": str(data.get("title", "")).strip()
        or "ORXAN TV — Canlı Yayım",
        "desc": str(data.get("desc", "")).strip(),
        "auto_video": bool(data.get("auto_video", True))
    }

    save_epg(CURRENT_EPG)
    return {"ok": True}


@app.post("/api/ticker")
def api_ticker(data: dict = Body(...)):
    global CURRENT_TICKER

    was_empty = not bool(CURRENT_TICKER.strip())
    CURRENT_TICKER = str(data.get("text", "")).strip()
    is_now_empty = not bool(CURRENT_TICKER)

    save_ticker(CURRENT_TICKER)

    if was_empty != is_now_empty:
        terminate_ffmpeg(state.get("process"))

    return {"ok": True}


# =========================================================
# PLAYLIST APIs
# =========================================================

@app.post("/api/add_video")
def api_add_video(data: dict = Body(...)):
    clean_url = str(data.get("new_url", "")).strip()

    if clean_url and clean_url not in VIDEOS:
        VIDEOS.append(clean_url)
        save_videos(VIDEOS)

    return {"ok": True}


@app.post("/api/delete_video")
def api_delete_video(data: dict = Body(...)):
    try:
        idx = int(data.get("index", -1))
    except Exception:
        idx = -1

    if 0 <= idx < len(VIDEOS):
        removed = VIDEOS.pop(idx)
        save_videos(VIDEOS)

        if state["current_url"] == removed:
            terminate_ffmpeg(state.get("process"))

    return {"ok": True}


@app.post("/api/play")
def api_play(data: dict = Body(...)):
    u = str(data.get("video_url", "")).strip()

    if u:
        stop_camera_internal()

        state["live_source_url"] = u
        state["override_url"] = None
        state["override_label"] = None

        save_live_source(u, sync_gh=True)
        terminate_ffmpeg(state.get("process"))

    return {"ok": True}


@app.post("/api/auto")
def api_auto():
    stop_camera_internal()
    clear_gallery_queue()

    state["live_source_url"] = ""
    state["override_url"] = None
    state["override_label"] = None

    save_live_source("", sync_gh=True)
    terminate_ffmpeg(state.get("process"))

    return {"ok": True}


# =========================================================
# STATS
# =========================================================

@app.get("/stats")
def stats():
    unique_viewers = get_unique_viewers()

    return {
        "status": "ORXAN TV CANLI",
        "izleyici_sayi": len(unique_viewers),
        "cihazlar": unique_viewers,
        "qalereya_novbe": len(get_gallery_queue()),
        "rejim": state["mode"],
        "hazirda_gedir": state["current_url"],
        "gonderilen_kb": round(state["bytes_sent"] / 1024, 1),
        "ffmpeg_xeta": state["last_ffmpeg_error"]
    }


@app.get("/")
def home():
    return stats()


# =========================================================
# REAL HLS ENDPOINTS — LIVE EDGE
# =========================================================

@app.get("/orxantv")
def tv_compat(request: Request):
    return RedirectResponse(
        url="/orxantv.m3u8",
        status_code=307
    )


@app.get("/orxantv.m3u8")
def tv_hls(request: Request):
    register_viewer(request)

    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
        "Access-Control-Allow-Origin": "*"
    }

    if not os.path.isfile(HLS_PLAYLIST):
        return Response(
            content="#EXTM3U\n#EXT-X-VERSION:3\n",
            media_type="application/vnd.apple.mpegurl",
            headers=headers
        )

    try:
        with open(HLS_PLAYLIST, "r", encoding="utf-8") as f:
            playlist = f.read()

        if not playlist.startswith("#EXTM3U"):
            return Response(
                content="#EXTM3U\n#EXT-X-VERSION:3\n",
                media_type="application/vnd.apple.mpegurl",
                headers=headers
            )

        # Canlı yayımın sonuna yaxın başlama göstərişi
        if "#EXT-X-START:" not in playlist:
            lines = playlist.splitlines()
            lines.insert(
                1,
                "#EXT-X-START:TIME-OFFSET=-2,PRECISE=YES"
            )
            playlist = "\n".join(lines) + "\n"

        return Response(
            content=playlist,
            media_type="application/vnd.apple.mpegurl",
            headers=headers
        )

    except Exception as e:
        state["last_ffmpeg_error"] = str(e)
        return Response(status_code=500)


@app.get("/hls/{filename}")
def hls_segment(filename: str, request: Request):
    register_viewer(request)

    if (
        not filename.startswith("seg_")
        or not filename.endswith(".ts")
        or "/" in filename
        or "\\" in filename
    ):
        return Response(status_code=404)

    path = os.path.join(HLS_DIR, filename)

    if not os.path.isfile(path):
        return Response(status_code=404)

    return FileResponse(
        path,
        media_type="video/mp2t",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Access-Control-Allow-Origin": "*"
        }
    )


# =========================================================
# ADMIN PANEL
# =========================================================

@app.get("/admin", response_class=HTMLResponse)
def admin_panel():
    playlist_rows = ""

    for i, v in enumerate(VIDEOS):
        short_name = v.split("/")[-1] if "/" in v else v
        badge = "▶️ YT " if is_youtube_url(v) else ""

        playlist_rows += f"""
        <div class="item">
            <div style="overflow:hidden">
                <b>{i + 1}. {badge}{short_name}</b>
                <small>{v}</small>
            </div>
            <div class="actions">
                <button onclick="playUrl({json.dumps(v)})">▶</button>
                <button onclick="deleteVideo({i})">🗑</button>
            </div>
        </div>
        """

    if not playlist_rows:
        playlist_rows = "Siyahıda video yoxdur."

    live_url = state.get("live_source_url", "")
    epg_title = CURRENT_EPG.get("title", "")
    epg_desc = CURRENT_EPG.get("desc", "")
    auto_checked = (
        "checked" if CURRENT_EPG.get("auto_video", True) else ""
    )

    return f"""
<!DOCTYPE html>
<html lang="az">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ORXAN TV PANEL</title>
<style>
body {{
    background:#0f172a;color:white;font-family:Arial;
    max-width:650px;margin:auto;padding:14px
}}
.card {{
    background:#1e293b;border:1px solid #334155;
    border-radius:12px;padding:15px;margin-bottom:14px
}}
input,textarea,select {{
    box-sizing:border-box;width:100%;padding:12px;
    margin:7px 0;background:#0f172a;color:white;
    border:1px solid #475569;border-radius:7px
}}
button {{
    border:0;border-radius:7px;padding:12px;
    background:#22c55e;color:black;font-weight:bold;
    margin:4px;cursor:pointer
}}
.item {{
    display:flex;justify-content:space-between;gap:8px;
    background:#0f172a;padding:10px;margin:7px 0;
    border-radius:8px
}}
.item small {{
    display:block;color:#94a3b8;word-break:break-all
}}
.actions {{display:flex;align-items:center}}
.red {{background:#ef4444;color:white}}
.blue {{background:#38bdf8}}
.yellow {{background:#eab308}}
.purple {{background:#a855f7;color:white}}
video {{width:100%;display:none;background:black}}
.status {{color:#4ade80;font-size:13px}}
</style>
</head>
<body>

<h2>📺 ORXAN TV — İDARƏETMƏ PANELİ</h2>

<div class="card">
<h3>📡 CANLI EFİR</h3>
<p>Rejim: <b id="mode">{state["mode"]}</b></p>
<p>Hazırda: <span id="current">{state["current_url"]}</span></p>
<p>İzləyici: <b id="viewers">0</b></p>
<p>FFmpeg: <span id="error">{state["last_ffmpeg_error"]}</span></p>
<div id="devices"></div>
<p>HLS ünvanı:</p>
<input readonly value="/orxantv.m3u8" onclick="this.select()">
<a href="/orxantv.m3u8" style="color:#38bdf8">HLS yayımını aç</a>
</div>

<div class="card">
<h3>📡 Canlı M3U8 / YouTube linki</h3>
<input id="custom_url" value="{live_url}" placeholder="M3U8 və ya YouTube linki">
<button onclick="playCustom()">🚀 İNDİ EFİRƏ VER</button>
<button class="yellow" onclick="backAuto()">AVTOMATİK 24/7-YƏ QAYIT</button>
</div>

<div class="card">
<h3>📱 Qalereyadan video yüklə</h3>
<input type="file" id="gallery" accept="video/*" multiple>
<button class="purple" onclick="uploadGallery()">📤 YÜKLƏ VƏ EFİRƏ VER</button>
<p class="status" id="upload_status"></p>
<p>Növbədə: <span id="queue">0</span></p>
<button class="yellow" onclick="backAuto()">NÖVBƏNİ LƏĞV ET</button>
</div>

<div class="card">
<h3>🍪 YouTube Cookies</h3>
<textarea id="cookies" rows="4" placeholder="Netscape cookies mətni"></textarea>
<button onclick="saveCookies()">COOKIES SAXLA</button>
</div>

<div class="card">
<h3>📅 EPG məlumatı</h3>
<input id="epg_title" value="{epg_title}" placeholder="Veriliş adı">
<textarea id="epg_desc" rows="3">{epg_desc}</textarea>
<label>
<input type="checkbox" id="epg_auto" style="width:auto" {auto_checked}>
Cari video adını açıqlamaya əlavə et
</label>
<button onclick="saveEpg()">EPG SAXLA</button>
<a href="/epg.xml" style="color:#38bdf8">EPG XML</a>
</div>

<div class="card">
<h3>🖼️ Kanal loqosu</h3>
<input type="file" id="logo" accept="image/*">
<button class="blue" onclick="uploadLogo()">LOQO YÜKLƏ</button>
<button class="red" onclick="deleteLogo()">LOQONU SİL</button>
</div>

<div class="card">
<h3>📢 Aşağı yazı</h3>
<input id="ticker" value="{CURRENT_TICKER}">
<button class="yellow" onclick="saveTicker()">YAZINI YENİLƏ</button>
</div>

<div class="card">
<h3>📹 Telefon kamerası ilə canlı yayım</h3>
<select id="facing">
<option value="environment">Arxa kamera</option>
<option value="user">Ön kamera</option>
</select>
<video id="preview" autoplay muted playsinline></video>
<button class="red" id="cam_start" onclick="startCamera()">KAMERANI AÇ</button>
<button id="cam_stop" onclick="stopCamera()" style="display:none">YAYIMI BİTİR</button>
<p id="cam_status" class="status"></p>
</div>

<div class="card">
<h3>➕ 24/7 siyahıya video əlavə et</h3>
<input id="new_url" placeholder="Video və ya YouTube linki">
<button class="blue" onclick="addVideo()">SİYAHIYA ƏLAVƏ ET</button>
<h3>📋 Video siyahısı ({len(VIDEOS)})</h3>
{playlist_rows}
</div>

<script>
async function post(url,data={{}}) {{
    const r=await fetch(url,{{
        method:'POST',
        headers:{{'Content-Type':'application/json'}},
        body:JSON.stringify(data)
    }});
    return await r.json();
}}

async function refresh() {{
    try {{
        const r=await fetch('/stats');
        const d=await r.json();
        document.getElementById('mode').innerText=d.rejim;
        document.getElementById('current').innerText=d.hazirda_gedir;
        document.getElementById('viewers').innerText=d.izleyici_sayi;
        document.getElementById('error').innerText=d.ffmpeg_xeta||'Yoxdur';
        document.getElementById('queue').innerText=d.qalereya_novbe||0;

        document.getElementById('devices').innerHTML=
            (d.cihazlar||[]).map((x,i)=>
            `<p>${{i+1}}. ${{x.device}} (${{x.ip}})</p>`
            ).join('') || 'Hazırda izləyici yoxdur';
    }} catch(e) {{}}
}}
setInterval(refresh,3000);
refresh();

async function playUrl(url) {{
    await post('/api/play',{{video_url:url}});
    location.reload();
}}
function playCustom() {{
    const u=document.getElementById('custom_url').value.trim();
    if(u) playUrl(u);
}}
async function backAuto() {{
    await post('/api/auto');
    location.reload();
}}
async function addVideo() {{
    const u=document.getElementById('new_url').value.trim();
    if(!u) return alert('Link daxil edin');
    await post('/api/add_video',{{new_url:u}});
    location.reload();
}}
async function deleteVideo(index) {{
    if(confirm('Videonu silmək istəyirsiniz?')) {{
        await post('/api/delete_video',{{index}});
        location.reload();
    }}
}}
async function saveCookies() {{
    await post('/api/cookies',{{cookies:document.getElementById('cookies').value}});
    alert('Cookies saxlandı');
}}
async function saveEpg() {{
    await post('/api/epg',{{
        title:document.getElementById('epg_title').value,
        desc:document.getElementById('epg_desc').value,
        auto_video:document.getElementById('epg_auto').checked
    }});
    alert('EPG yeniləndi');
}}
async function saveTicker() {{
    await post('/api/ticker',{{text:document.getElementById('ticker').value}});
    alert('Yazı yeniləndi');
}}
async function uploadLogo() {{
    const f=document.getElementById('logo').files[0];
    if(!f) return alert('Loqo seçin');
    const r=await fetch('/api/upload_logo',{{method:'POST',body:f}});
    const d=await r.json();
    alert(d.ok?'Loqo yükləndi':d.error);
}}
async function deleteLogo() {{
    await post('/api/delete_logo');
    alert('Loqo silindi');
}}
async function uploadGallery() {{
    const files=Array.from(document.getElementById('gallery').files||[]);
    if(!files.length) return alert('Video seçin');
    if(files.length>10) return alert('Maksimum 10 video');

    const status=document.getElementById('upload_status');

    for(let i=0;i<files.length;i++) {{
        status.innerText=`${{i+1}}/${{files.length}} yüklənir...`;

        const r=await fetch('/api/upload_play',{{
            method:'POST',
            headers:{{'X-File-Name':encodeURIComponent(files[i].name)}},
            body:files[i]
        }});

        const d=await r.json();
        if(!d.ok) {{
            status.innerText='Xəta: '+d.error;
            return;
        }}
    }}

    status.innerText='Bütün videolar yükləndi';
    document.getElementById('gallery').value='';
    refresh();
}}
let recorder=null, localStream=null, uploading=false;
let chunks=[];

async function processChunks() {{
    if(uploading || !chunks.length) return;
    uploading=true;

    while(chunks.length) {{
        const blob=chunks.shift();
        try {{
            const r=await fetch('/api/cam_chunk',{{method:'POST',body:blob}});
            const d=await r.json();
            if(!d.ok) {{
                document.getElementById('cam_status').innerText=d.error;
            }}
        }} catch(e) {{
            document.getElementById('cam_status').innerText='Bağlantı xətası';
        }}
    }}
    uploading=false;
}}

async function startCamera() {{
    try {{
        localStream=await navigator.mediaDevices.getUserMedia({{
            video:{{
                facingMode:document.getElementById('facing').value,
                width:{{ideal:640}},height:{{ideal:480}}
            }},
            audio:true
        }});

        const preview=document.getElementById('preview');
        preview.srcObject=localStream;
        preview.style.display='block';

        const start=await post('/api/cam_start');
        if(!start.ok) throw new Error(start.error||'Kamera açıla bilmədi');

        let opts={{mimeType:'video/webm;codecs=vp8,opus'}};
        if(!MediaRecorder.isTypeSupported(opts.mimeType)) opts={{mimeType:'video/webm'}};
        if(!MediaRecorder.isTypeSupported(opts.mimeType)) opts={{}};

        recorder=new MediaRecorder(localStream,opts);
        recorder.ondataavailable=e=>{{
            if(e.data&&e.data.size) {{
                chunks.push(e.data);
                processChunks();
            }}
        }};
        recorder.start(1000);

        document.getElementById('cam_start').style.display='none';
        document.getElementById('cam_stop').style.display='inline-block';
        document.getElementById('cam_status').innerText='Kamera canlıdır';

    }} catch(e) {{
        document.getElementById('cam_status').innerText='Xəta: '+e.message;
        if(localStream) localStream.getTracks().forEach(t=>t.stop());
    }}
}}

async function stopCamera() {{
    if(recorder&&recorder.state!=='inactive') recorder.stop();
    if(localStream) localStream.getTracks().forEach(t=>t.stop());

    await post('/api/cam_stop');

    document.getElementById('preview').style.display='none';
    document.getElementById('cam_start').style.display='inline-block';
    document.getElementById('cam_stop').style.display='none';
    document.getElementById('cam_status').innerText='Yayım bitdi';
}}
</script>
</body>
</html>
"""
