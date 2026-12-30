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

# Serverin saatını Bakı vaxtına (UTC+4) tənzimləyirik
os.environ["TZ"] = "Asia/Baku"
if hasattr(time, "tzset"):
    time.tzset()

app = FastAPI()

# =========================================================
# ORXAN TV SETTINGS
# =========================================================

GITHUB_REPO = "orxan1577/orxan-tv"
GITHUB_BRANCH = "main"

PLAYLIST_FILE = "videos.json"
TICKER_FILE = "ticker.txt"
LOGO_IMAGE_FILE = "channel_logo.png"
PAUSE_IMAGE_FILE = "pause_image.png"
EPG_FILE = "epg.json"
STATE_FILE = "player_state.json"
COOKIES_FILE = "yt_cookies.txt"
LIVE_SOURCE_FILE = "live_source.json"
CLOCK_FILE = "clock.json"

GALLERY_STORAGE_DIR = "gallery_videos"
HLS_DIR = "/tmp/orxan_hls"
HLS_PLAYLIST = os.path.join(HLS_DIR, "index.m3u8")
HLS_SEGMENT_PATTERN = os.path.join(HLS_DIR, "seg_%06d.ts")

os.makedirs(GALLERY_STORAGE_DIR, exist_ok=True)
os.makedirs(HLS_DIR, exist_ok=True)

DEFAULT_TICKER = (
    "ORXAN TV CANLI YAYIM — XOŞ İZLƏMƏLƏR! "
    "• REKLAM VƏ ƏLAQƏ ÜÇÜN: 050 893 24 36 • "
)

DEFAULT_EPG = {
    "title": "ORXAN TV — Canlı Yayım",
    "desc": "24/7 fasiləsiz musiqi, meyxana, maraqlı videolar və canlı efir. Reklam və əlaqə: 050 893 24 36",
    "auto_video": True
}

DEFAULT_CLOCK = {
    "enabled": True,
    "show_seconds": False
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
    "paused": False,
    "playing_gallery": False,
    "camera_live": False,
    "cam_last_ping": 0.0,
    "process": None,
    "cam_process": None,
    "last_ffmpeg_error": "",
    "bytes_sent": 0,
    "current_index": 0,
    "current_elapsed": 0.0
}

# =========================================================
# GITHUB SYNC
# =========================================================

def get_github_token() -> str:
    return (os.environ.get("GITHUB_TOKEN") or "").strip()


def _github_upsert_worker(repo_path: str, raw_bytes: bytes, commit_msg: str):
    token = get_github_token()
    if not token:
        return

    with github_sync_lock:
        api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
        headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "ORXAN-TV-Panel",
            "Content-Type": "application/json"
        }

        sha = None
        try:
            req_get = urllib.request.Request(
                f"{api_url}?ref={GITHUB_BRANCH}",
                headers=headers,
                method="GET"
            )
            with urllib.request.urlopen(req_get, timeout=15) as resp:
                info = json.loads(resp.read().decode("utf-8"))
                sha = info.get("sha")
        except Exception:
            sha = None

        payload = {
            "message": commit_msg,
            "content": base64.b64encode(raw_bytes).decode("ascii"),
            "branch": GITHUB_BRANCH
        }
        if sha:
            payload["sha"] = sha

        try:
            req_put = urllib.request.Request(
                api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="PUT"
            )
            with urllib.request.urlopen(req_put, timeout=20):
                pass
        except Exception:
            pass


def _github_delete_worker(repo_path: str, commit_msg: str):
    token = get_github_token()
    if not token:
        return

    with github_sync_lock:
        api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
        headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "ORXAN-TV-Panel",
            "Content-Type": "application/json"
        }
        try:
            req_get = urllib.request.Request(
                f"{api_url}?ref={GITHUB_BRANCH}",
                headers=headers,
                method="GET"
            )
            with urllib.request.urlopen(req_get, timeout=15) as resp:
                info = json.loads(resp.read().decode("utf-8"))
            sha = info.get("sha")
            if not sha:
                return

            payload = {
                "message": commit_msg,
                "sha": sha,
                "branch": GITHUB_BRANCH
            }
            req_del = urllib.request.Request(
                api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="DELETE"
            )
            with urllib.request.urlopen(req_del, timeout=20):
                pass
        except Exception:
            pass


def sync_file_to_github(repo_path: str, raw_bytes: bytes, commit_msg: str):
    if get_github_token():
        threading.Thread(
            target=_github_upsert_worker,
            args=(repo_path, raw_bytes, commit_msg),
            daemon=True
        ).start()


def delete_file_from_github(repo_path: str, commit_msg: str):
    if get_github_token():
        threading.Thread(
            target=_github_delete_worker,
            args=(repo_path, commit_msg),
            daemon=True
        ).start()


# =========================================================
# FILE STORAGE (QALDIĞI SANİYƏNİ VƏ FASİLƏNİ SAXLAYIR)
# =========================================================

def load_clock() -> dict:
    if os.path.exists(CLOCK_FILE):
        try:
            with open(CLOCK_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return {
                        "enabled": bool(data.get("enabled", True)),
                        "show_seconds": bool(data.get("show_seconds", False))
                    }
        except Exception:
            pass
    save_clock(DEFAULT_CLOCK, sync_gh=False)
    return dict(DEFAULT_CLOCK)


def save_clock(clock_data: dict, sync_gh=True):
    raw = json.dumps(clock_data, ensure_ascii=False, indent=2).encode("utf-8")
    with open(CLOCK_FILE, "wb") as f:
        f.write(raw)
    if sync_gh:
        sync_file_to_github(CLOCK_FILE, raw, "Update clock settings from admin panel")


def load_live_source() -> str:
    if os.path.exists(LIVE_SOURCE_FILE):
        try:
            with open(LIVE_SOURCE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return str(data.get("url", "")).strip()
        except Exception:
            pass
    return ""


def save_live_source(url: str, sync_gh=True):
    raw = json.dumps(
        {"url": url.strip(), "updated_at": time.time()},
        ensure_ascii=False,
        indent=2
    ).encode("utf-8")
    with open(LIVE_SOURCE_FILE, "wb") as f:
        f.write(raw)
    if sync_gh:
        sync_file_to_github(LIVE_SOURCE_FILE, raw, "Update live source URL from admin panel")


def load_saved_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return (
                    int(data.get("index", 0)),
                    float(data.get("elapsed", 0.0)),
                    bool(data.get("paused", False))
                )
        except Exception:
            pass
    return 0, 0.0, False


def save_current_state(idx: int, elapsed: float = 0.0, paused: bool = None):
    try:
        if paused is None:
            paused = state.get("paused", False)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "index": idx,
                "elapsed": round(max(0.0, elapsed), 1),
                "paused": bool(paused),
                "updated_at": time.time()
            }, f)
    except Exception:
        pass


def load_epg() -> dict:
    if os.path.exists(EPG_FILE):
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


def save_epg(epg_data: dict, sync_gh=True):
    raw = json.dumps(epg_data, ensure_ascii=False, indent=2).encode("utf-8")
    with open(EPG_FILE, "wb") as f:
        f.write(raw)
    if sync_gh:
        sync_file_to_github(EPG_FILE, raw, "Update EPG from admin panel")


def load_ticker() -> str:
    if os.path.exists(TICKER_FILE):
        try:
            with open(TICKER_FILE, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    save_ticker(DEFAULT_TICKER, sync_gh=False)
    return DEFAULT_TICKER


def save_ticker(text: str, sync_gh=True):
    clean = text.replace("\n", " ").replace("\r", " ").strip()
    out_str = (clean + " • ") if clean else " "
    raw = out_str.encode("utf-8")
    with open(TICKER_FILE, "wb") as f:
        f.write(raw)
    if sync_gh:
        sync_file_to_github(TICKER_FILE, raw, "Update ticker from admin panel")


def load_videos():
    if os.path.exists(PLAYLIST_FILE):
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
    raw = json.dumps(video_list, ensure_ascii=False, indent=2).encode("utf-8")
    with open(PLAYLIST_FILE, "wb") as f:
        f.write(raw)
    if sync_gh:
        sync_file_to_github(PLAYLIST_FILE, raw, "Update playlist from admin panel")


VIDEOS = load_videos()
CURRENT_EPG = load_epg()
CURRENT_CLOCK = load_clock()
CURRENT_TICKER = load_ticker()
save_ticker(CURRENT_TICKER, sync_gh=False)
state["live_source_url"] = load_live_source()
_, _, _init_paused = load_saved_state()
state["paused"] = _init_paused

# =========================================================
# HELPERS
# =========================================================

def clear_hls_files():
    os.makedirs(HLS_DIR, exist_ok=True)
    for f in glob.glob(os.path.join(HLS_DIR, "*")):
        try:
            if os.path.isfile(f):
                os.remove(f)
        except Exception:
            pass


def is_youtube_url(url: str) -> bool:
    u = (url or "").lower()
    return ("youtube.com/" in u) or ("youtu.be/" in u)


def has_yt_cookies() -> bool:
    return os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 10


def has_logo_image() -> bool:
    return os.path.exists(LOGO_IMAGE_FILE) and os.path.getsize(LOGO_IMAGE_FILE) > 0


def has_pause_image() -> bool:
    return os.path.exists(PAUSE_IMAGE_FILE) and os.path.getsize(PAUSE_IMAGE_FILE) > 0


def get_video_display_name(v: str) -> str:
    if "#" in v and v.startswith("http"):
        return v.split("#", 1)[1]
    base = v.split("/")[-1] if "/" in v else v
    if v.startswith(GALLERY_STORAGE_DIR + "/") and "_" in base:
        parts = base.split("_", 1)
        if parts[0].isdigit():
            return parts[1]
    return base


def strip_url_fragment(url: str) -> str:
    if url.startswith("http") and "#" in url:
        return url.split("#", 1)[0]
    return url


def resolve_stream_urls(url: str):
    clean_url = strip_url_fragment(url)
    if not is_youtube_url(clean_url):
        return [clean_url], ""

    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        "-f",
        "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
        "-g"
    ]
    if has_yt_cookies():
        cmd.extend(["--cookies", COOKIES_FILE])
    else:
        cmd.extend(["--extractor-args", "youtube:player_client=android,ios,web"])
    cmd.append(clean_url)

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        lines = [line.strip() for line in res.stdout.splitlines() if line.strip().startswith("http")]
        if lines:
            return lines[:2], ""
        err_msg = (res.stderr or "").strip().splitlines()
        short_err = err_msg[-1] if err_msg else "Link çıxarılmadı"
        if "Sign in to confirm" in res.stderr or "bot" in res.stderr.lower():
            short_err = "YouTube bot bloku! Paneldən Cookies əlavə edin."
        return [], short_err
    except Exception as e:
        return [], str(e)


def upload_to_catbox(file_path: str, filename: str) -> str:
    """Videonu Catbox.moe-ya yükləyib daimi link qaytarır."""
    try:
        res = subprocess.run(
            [
                "curl", "-sS",
                "-F", "reqtype=fileupload",
                "-F", f"fileToUpload=@{file_path}",
                "https://catbox.moe/user/api.php"
            ],
            capture_output=True,
            text=True,
            timeout=300
        )
        out = (res.stdout or "").strip()
        if out.startswith("https://files.catbox.moe/"):
            return out
    except Exception:
        pass
    return ""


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


def xml_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def parse_device_info(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if not ua:
        return "📺 IPTV Pleyer (Naməlum)"
    if "televizo" in ua:
        return "📱 Televizo Pleyer"
    if "tivimate" in ua:
        return "📺 TiviMate (TV Box / Android TV)"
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
    if "iphone" in ua or "ipad" in ua or "cfnetwork" in ua or "avfoundation" in ua:
        return "🍏 iPhone / iPad"
    if "android" in ua:
        return "📱 Android Cihaz"
    if "windows" in ua or "chrome" in ua or "safari" in ua or "mozilla" in ua:
        return "🌐 Veb Brauzer"
    return f"📡 {user_agent[:35]}"


def register_viewer(request: Request):
    forwarded = request.headers.get("x-forwarded-for")
    ip = (
        forwarded.split(",")[0].strip()
        if forwarded
        else (request.client.host if request.client else "Naməlum IP")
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
        expired = [ip for ip, item in viewer_sessions.items() if now - item["last_seen"] > 45]
        for ip in expired:
            viewer_sessions.pop(ip, None)
        return [
            {"ip": item["ip"], "device": item["device"], "raw_ua": item["raw_ua"]}
            for item in viewer_sessions.values()
        ]


def read_ffmpeg_stderr(p):
    err_lines = deque(maxlen=8)
    try:
        for line in iter(p.stderr.readline, b""):
            txt = line.decode("utf-8", errors="ignore").strip()
            if txt:
                err_lines.append(txt)
                state["last_ffmpeg_error"] = " | ".join(list(err_lines)[-2:])
    except Exception:
        pass


# =========================================================
# VIDEO FILTERS (HD 1280x720 + SOL AŞAĞI SAAT)
# =========================================================

def build_ffmpeg_video_args(width=1280, height=720, audio_input_index=0):
    use_logo = has_logo_image()
    use_ticker = bool(CURRENT_TICKER.strip())
    use_clock = bool(CURRENT_CLOCK.get("enabled", True))
    logo_idx = audio_input_index + 1

    # Saat sol tərəfdə aşağıda (qaçan yazının üstündə)
    clock_filter = ""
    if use_clock:
        time_fmt = "%H\\:%M\\:%S" if CURRENT_CLOCK.get("show_seconds", False) else "%H\\:%M"
        clock_y = "h-54-th-10" if use_ticker else "h-th-16"
        clock_filter = (
            f"drawtext=text='%{{localtime\\:{time_fmt}}}':fontcolor=white:fontsize=34:"
            f"box=1:boxcolor=black@0.65:boxborderw=8:x=16:y={clock_y}"
        )

    if use_logo:
        v_chain = f"[0:v]scale={width}:{height}:flags=lanczos,format=yuv420p"
        if use_clock:
            v_chain += f",{clock_filter}"
        if use_ticker:
            v_chain += (
                f",drawbox=x=0:y=ih-54:w=iw:h=54:color=black@0.75:t=fill,"
                f"drawtext=textfile={TICKER_FILE}:reload=1:fontcolor=white:fontsize=32:"
                f"y=h-42:x=w-mod(t*130\\,w+tw)"
            )
        v_chain += "[bg];"
        logo_chain = (
            f"[{logo_idx}:v]crop=in_w:min(in_h\\,in_w*0.52),scale=220:-1,format=rgba,"
            "colorkey=black:0.18:0.12[lg];"
            "[bg][lg]overlay=W-w-16:12[outv]"
        )
        return (
            ["-i", LOGO_IMAGE_FILE],
            ["-filter_complex", v_chain + logo_chain, "-map", "[outv]", "-map", f"{audio_input_index}:a?"]
        )

    filters = [
        f"scale={width}:{height}:flags=lanczos,format=yuv420p",
    ]
    if use_clock:
        filters.append(clock_filter)
    filters.append(
        "drawtext=text='OmTv':fontcolor=white:fontsize=38:box=1:boxcolor=black@0.55:boxborderw=10:x=w-tw-18:y=14"
    )
    if use_ticker:
        filters.append(
            f"drawbox=x=0:y=ih-54:w=iw:h=54:color=black@0.75:t=fill,"
            f"drawtext=textfile={TICKER_FILE}:reload=1:fontcolor=white:fontsize=32:"
            f"y=h-42:x=w-mod(t*130\\,w+tw)"
        )
    if audio_input_index == 0:
        return ([], ["-vf", ",".join(filters)])
    else:
        return ([], ["-vf", ",".join(filters), "-map", "0:v", "-map", f"{audio_input_index}:a?"])


# =========================================================
# HLS PRODUCER (4 SANİYƏ — HD 720p KEYFİYYƏT)
# =========================================================

def build_hls_output_args():
    return [
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-tune", "zerolatency",
        "-threads", "0",
        "-profile:v", "main",
        "-level", "3.1",
        "-r", "25",
        "-g", "100",
        "-keyint_min", "100",
        "-sc_threshold", "0",
        "-force_key_frames", "expr:gte(t,n_forced*4)",
        "-b:v", "2500k",
        "-maxrate", "2800k",
        "-bufsize", "5000k",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-ac", "2",
        "-f", "hls",
        "-hls_time", "4",
        "-hls_list_size", "5",
        "-hls_delete_threshold", "3",
        "-hls_start_number_source", "epoch",
        "-hls_flags", "delete_segments+omit_endlist+independent_segments",
        "-hls_base_url", "/hls/",
        "-hls_segment_filename", HLS_SEGMENT_PATTERN,
        HLS_PLAYLIST
    ]


def track_elapsed_worker(proc, idx, start_offset):
    start_ts = time.time()
    while proc.poll() is None:
        elapsed = start_offset + (time.time() - start_ts)
        state["current_elapsed"] = elapsed
        save_current_state(idx, elapsed)
        time.sleep(5)


def play_pause_screen():
    with producer_lock:
        state["current_url"] = "⏸ FASİLƏ — Birazdan davam edəcək"
        state["last_ffmpeg_error"] = ""
        clear_hls_files()

        if has_pause_image():
            video_input = ["-loop", "1", "-framerate", "25", "-re", "-i", PAUSE_IMAGE_FILE]
            extra_inputs, filter_args = build_ffmpeg_video_args(1280, 720, audio_input_index=1)
        else:
            video_input = ["-f", "lavfi", "-re", "-i", "smptebars=size=1280x720:rate=25"]
            extra_inputs, filter_args = build_ffmpeg_video_args(1280, 720, audio_input_index=1)

        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
        ]
        cmd.extend(video_input)
        cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])
        cmd.extend(extra_inputs)
        cmd.extend(filter_args)
        cmd.extend(build_hls_output_args())

        p = None
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            state["process"] = p
            threading.Thread(target=read_ffmpeg_stderr, args=(p,), daemon=True).start()
            p.wait()
        except Exception as e:
            state["last_ffmpeg_error"] = str(e)
        finally:
            if state.get("process") is p:
                state["process"] = None
        time.sleep(0.5)


def play_single_video(url, display_label=None, start_sec=0.0, track_idx=None):
    with producer_lock:
        # Əgər lokal qalereya faylı serverdə yoxdursa, xəta verməsin, siyahıdan təmizləsin
        if url.startswith(GALLERY_STORAGE_DIR + "/") and not os.path.exists(url):
            if url in VIDEOS:
                VIDEOS.remove(url)
                save_videos(VIDEOS)
            state["current_url"] = f"⚠️ Köhnə fayl silindi: {get_video_display_name(url)}"
            time.sleep(1)
            return

        state["current_url"] = display_label if display_label else get_video_display_name(url)
        state["last_ffmpeg_error"] = ""
        state["bytes_sent"] = 0

        stream_urls, err = resolve_stream_urls(url)
        if not stream_urls:
            state["current_url"] = f"⚠️ Açılmadı ({err}): {get_video_display_name(url)}"
            time.sleep(3)
            return

        clear_hls_files()

        audio_idx = 1 if len(stream_urls) > 1 else 0
        extra_inputs, filter_args = build_ffmpeg_video_args(1280, 720, audio_input_index=audio_idx)

        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-fflags", "+genpts+discardcorrupt",
            "-probesize", "5000000",
            "-analyzeduration", "5000000"
        ]
        for s_url in stream_urls:
            s_str = str(s_url)
            if s_str.startswith("http"):
                cmd.extend([
                    "-user_agent", UA,
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5"
                ])
            if ".m3u8" not in s_str.lower():
                if start_sec > 1.0:
                    cmd.extend(["-ss", str(int(start_sec))])
                cmd.append("-re")
            cmd.extend(["-i", s_str])

        cmd.extend(extra_inputs)
        cmd.extend(filter_args)
        cmd.extend(build_hls_output_args())

        p = None
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            state["process"] = p
            threading.Thread(target=read_ffmpeg_stderr, args=(p,), daemon=True).start()
            if track_idx is not None:
                threading.Thread(
                    target=track_elapsed_worker,
                    args=(p, track_idx, start_sec),
                    daemon=True
                ).start()
            p.wait()
        except Exception as e:
            state["last_ffmpeg_error"] = str(e)
        finally:
            if state.get("process") is p:
                state["process"] = None
        time.sleep(1)


# =========================================================
# CAMERA
# =========================================================

def stop_camera_internal():
    with cam_lock:
        state["camera_live"] = False
        cp = state["cam_process"]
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
# BROADCAST LOOP
# =========================================================

def broadcast_loop():
    idx, resume_sec, saved_paused = load_saved_state()
    state["paused"] = saved_paused
    first_boot = True

    while True:
        try:
            if state["camera_live"]:
                if time.time() - state["cam_last_ping"] > 15:
                    stop_camera_internal()
                else:
                    time.sleep(0.2)
                    continue

            # Fasilə rejimi aktivdirsə fasilə şəklini göstər
            if state.get("paused"):
                state["mode"] = "⏸ FASİLƏ REJİMİ (VİDEOLAR DAYANDIRILIB)"
                play_pause_screen()
                continue

            # Yeni əlavə olunmuş xüsusi video: əvvəlcə efirdə göstər, bitəndə siyahının axırına at
            if state.get("override_url"):
                special_url = state["override_url"]
                special_label = state["override_label"]
                state["override_url"] = None
                state["override_label"] = None
                state["mode"] = "▶️ YENİ VİDEO EFİRDƏ (Bitəndə axıra düşəcək)"
                play_single_video(special_url, special_label)
                if special_url not in VIDEOS:
                    VIDEOS.append(special_url)
                    save_videos(VIDEOS)
                continue

            if state.get("live_source_url"):
                live_url = state["live_source_url"]
                state["mode"] = "📡 CANLI YAYIM (AVTOMATİK 24/7)"
                play_single_video(live_url, f"📡 Canlı Yayım: {get_video_display_name(live_url)}")
                time.sleep(1)
                continue

            if not VIDEOS:
                state["mode"] = "SIYAHI BOSDUR (FASİLƏ EKRANI)"
                play_pause_screen()
                continue

            if idx >= len(VIDEOS):
                idx = 0
                resume_sec = 0.0

            start_at = resume_sec if first_boot else 0.0
            first_boot = False
            resume_sec = 0.0

            state["current_index"] = idx
            state["current_elapsed"] = start_at
            save_current_state(idx, start_at)

            state["mode"] = f"AVTOMATIK 24/7 EFIR ({idx + 1}/{len(VIDEOS)})"
            url = VIDEOS[idx]
            play_single_video(url, start_sec=start_at, track_idx=idx)

            if (
                not state["paused"]
                and not state["override_url"]
                and not state.get("live_source_url")
                and not state["camera_live"]
                and VIDEOS
            ):
                idx = (idx + 1) % len(VIDEOS)
                save_current_state(idx, 0.0)
        except Exception as e:
            state["last_ffmpeg_error"] = str(e)
            time.sleep(2)


@app.on_event("startup")
def start_broadcast():
    threading.Thread(target=broadcast_loop, daemon=True).start()


# =========================================================
# EPG
# =========================================================

@app.get("/epg.xml")
def get_epg_xml():
    az_tz = timezone(timedelta(hours=4))
    now = datetime.now(az_tz)
    hour_start = now.replace(minute=0, second=0, microsecond=0)

    title_text = CURRENT_EPG.get("title", "ORXAN TV — Canlı Yayım")
    desc_text = CURRENT_EPG.get("desc", "")

    if state["camera_live"]:
        title_text = f"🔴 CANLI YAYIM: {title_text}"
        desc_text = f"Hazırda telefon kamerasından canlı efir gedir. {desc_text}"
    elif state.get("paused"):
        title_text = f"⏸ FASİLƏ: {title_text}"
        desc_text = f"Birazdan davam edəcək. {desc_text}"
    elif CURRENT_EPG.get("auto_video", True) and state["current_url"]:
        desc_text = f"{desc_text} | Efirdə: {state['current_url']} ({state['mode']})"

    safe_title = xml_escape(title_text)
    safe_desc = xml_escape(desc_text)
    programmes_xml = ""

    for h in range(-2, 24):
        p_start = hour_start + timedelta(hours=h)
        p_stop = p_start + timedelta(hours=1)
        start_str = p_start.strftime("%Y%m%d%H%M%S %z")
        stop_str = p_stop.strftime("%Y%m%d%H%M%S %z")
        programmes_xml += (
            f'  <programme start="{start_str}" stop="{stop_str}" channel="orxantv">\n'
            f'    <title lang="az">{safe_title}</title>\n'
            f'    <desc lang="az">{safe_desc}</desc>\n'
            f'  </programme>\n'
        )

    xml_content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<tv generator-info-name="ORXAN TV EPG">\n'
        '  <channel id="orxantv">\n'
        '    <display-name lang="az">ORXAN TV</display-name>\n'
        '    <display-name lang="az">OmTv</display-name>\n'
        '  </channel>\n'
        f'{programmes_xml}</tv>'
    )
    return Response(content=xml_content, media_type="application/xml; charset=utf-8")


# =========================================================
# LOGO / PAUSE IMAGE / GALLERY (50 VIDEO + CATBOX.MOE) / CAMERA APIs
# =========================================================

@app.post("/api/upload_logo")
async def api_upload_logo(request: Request):
    try:
        data = await request.body()
        if not data:
            return {"ok": False, "error": "Şəkil boşdur"}
        with open(LOGO_IMAGE_FILE, "wb") as f:
            f.write(data)
        sync_file_to_github(LOGO_IMAGE_FILE, data, "Upload channel logo from admin panel")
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
    delete_file_from_github(LOGO_IMAGE_FILE, "Delete channel logo from admin panel")
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/upload_pause_image")
async def api_upload_pause_image(request: Request):
    try:
        data = await request.body()
        if not data:
            return {"ok": False, "error": "Şəkil boşdur"}
        with open(PAUSE_IMAGE_FILE, "wb") as f:
            f.write(data)
        sync_file_to_github(PAUSE_IMAGE_FILE, data, "Upload pause image from admin panel")
        if state.get("paused"):
            terminate_ffmpeg(state.get("process"))
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/delete_pause_image")
def api_delete_pause_image():
    if os.path.exists(PAUSE_IMAGE_FILE):
        try:
            os.remove(PAUSE_IMAGE_FILE)
        except Exception:
            pass
    delete_file_from_github(PAUSE_IMAGE_FILE, "Delete pause image from admin panel")
    if state.get("paused"):
        terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/pause")
def api_pause():
    state["paused"] = True
    save_current_state(state.get("current_index", 0), state.get("current_elapsed", 0.0), paused=True)
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/resume")
def api_resume():
    state["paused"] = False
    save_current_state(state.get("current_index", 0), state.get("current_elapsed", 0.0), paused=False)
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/upload_play")
async def api_upload_play(request: Request):
    try:
        raw_name = unquote(request.headers.get("x-file-name", "video.mp4"))
        safe_name = "".join(c for c in raw_name if c.isalnum() or c in "._- ") or "video.mp4"
        safe_name = safe_name.strip().replace(" ", "_")
        if not safe_name.lower().endswith(".mp4"):
            safe_name += ".mp4"
        ts = int(time.time() * 1000)
        temp_part = os.path.join(GALLERY_STORAGE_DIR, f"{ts}_{safe_name}.part")
        final_path = os.path.join(GALLERY_STORAGE_DIR, f"{ts}_{safe_name}")
        with open(temp_part, "wb") as f:
            async for chunk in request.stream():
                if chunk:
                    f.write(chunk)

        if not (os.path.exists(temp_part) and os.path.getsize(temp_part) > 0):
            if os.path.exists(temp_part):
                os.remove(temp_part)
            return {"ok": False, "error": "Fayl boşdur"}

        os.replace(temp_part, final_path)

        # Videonu avtomatik Catbox.moe-ya yükləyirik ki, server yenilənəndə silinməsin
        permanent_url = upload_to_catbox(final_path, safe_name)
        if permanent_url:
            try:
                os.remove(final_path)
            except Exception:
                pass
            saved_entry = f"{permanent_url}#{safe_name}"
        else:
            # Catbox cavab verməsə, müvəqqəti lokal saxlayır
            saved_entry = final_path

        if saved_entry not in VIDEOS:
            VIDEOS.append(saved_entry)
            save_videos(VIDEOS)

        return {
            "ok": True,
            "name": safe_name,
            "url": permanent_url or saved_entry,
            "total_videos": len(VIDEOS)
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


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

    extra_inputs, filter_args = build_ffmpeg_video_args(1280, 720, audio_input_index=0)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-fflags", "+genpts+discardcorrupt",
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
        threading.Thread(target=read_ffmpeg_stderr, args=(cam_proc,), daemon=True).start()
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
        cp = state["cam_process"]
        if cp and cp.stdin and cp.poll() is None:
            try:
                cp.stdin.write(data)
                cp.stdin.flush()
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        else:
            return {"ok": False, "error": "FFmpeg prosesi dayandi"}


@app.post("/api/cam_stop")
def api_cam_stop():
    stop_camera_internal()
    return {"ok": True}


# =========================================================
# ADMIN PANEL
# =========================================================

@app.get("/admin", response_class=HTMLResponse)
def admin_panel():
    playlist_rows = ""
    for i, v in enumerate(VIDEOS):
        display_name = get_video_display_name(v)
        badge = "▶️ YT " if is_youtube_url(v) else ("📁 " if v.startswith(GALLERY_STORAGE_DIR + "/") else "")
        safe_v_js = v.replace("'", "\\'")
        playlist_rows += f"""
        <div class="list-item">
          <div class="list-info">
            <b>{i + 1}. {badge}{display_name}</b>
            <div class="list-url">{v}</div>
          </div>
          <div class="list-actions">
            <button type="button" class="btn-icon btn-play" onclick="playUrl('{safe_v_js}')" title="İndi Efirə Ver">▶</button>
            <button type="button" class="btn-icon btn-del" onclick="deleteVideo({i})" title="Siyahıdan Sil">🗑</button>
          </div>
        </div>
        """
    if not playlist_rows:
        playlist_rows = "<p style='color:#94a3b8;'>Siyahıda heç bir video yoxdur. Aşağıdan yeni link və ya qalereyadan video əlavə edin.</p>"

    unique_now = get_unique_viewers()
    safe_ticker_html = CURRENT_TICKER.replace('"', '&quot;')
    safe_epg_title = CURRENT_EPG.get("title", "").replace('"', '&quot;')
    safe_epg_desc = CURRENT_EPG.get("desc", "").replace("<", "&lt;").replace(">", "&gt;")
    safe_live_url = (state.get("live_source_url") or "").replace('"', '&quot;')
    auto_chk = "checked" if CURRENT_EPG.get("auto_video", True) else ""
    clock_en_chk = "checked" if CURRENT_CLOCK.get("enabled", True) else ""
    clock_sec_chk = "checked" if CURRENT_CLOCK.get("show_seconds", False) else ""
    logo_badge = "✅ Şəkil loqo aktivdir" if has_logo_image() else "ℹ️ Hazırda sadə yazı loqosu aktivdir"
    pause_img_badge = "✅ Fasilə şəkli yüklənib" if has_pause_image() else "ℹ️ Fasilə şəkli yüklənməyib (standart rəngli ekran)"
    pause_state_badge = "⏸ HAZIRDA FASİLƏDƏDİR" if state.get("paused") else "▶️ HAZIRDA YAYIM GEDİR"
    cookie_badge = "✅ Cookies aktivdir" if has_yt_cookies() else "⚠️ Cookies yüklənməyib (YouTube bloklasa əlavə edin)"
    gh_badge = "✅ GitHub Yaddaşı Aktivdir (Silinməyəcək)" if get_github_token() else "⚠️ GITHUB_TOKEN tapılmadı"

    html = f"""<!DOCTYPE html>
<html lang="az">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>OmTv - Efir İdarəetməsi</title>
<style>
body {{ font-family: Arial, sans-serif; background: #0f172a; color: #f8fafc; padding: 14px; max-width: 620px; margin: auto; }}
.card {{ background: #1e293b; padding: 16px; border-radius: 12px; margin-bottom: 14px; border: 1px solid #334155; }}
.live-badge {{ background: #ef4444; color: white; padding: 4px 10px; border-radius: 6px; font-weight: bold; font-size: 13px; }}
.gh-badge {{ font-size: 12px; color: #4ade80; font-weight: bold; margin-top: 6px; }}
.viewers {{ font-size: 25px; font-weight: bold; color: #38bdf8; margin: 8px 0; }}
.device-box {{ background: #0f172a; padding: 10px; border-radius: 8px; border: 1px solid #334155; margin-top: 10px; }}
.device-row {{ padding: 6px 0; border-bottom: 1px solid #1e293b; font-size: 13px; }}
.device-row:last-child {{ border-bottom: none; }}
.device-ua {{ font-size: 10px; color: #64748b; word-break: break-all; }}
video {{ width: 100%; border-radius: 10px; background: #000; display: none; margin-top: 10px; border: 2px solid #ef4444; }}
#cam_status, #upload_status, #logo_status, #pause_status {{ font-size: 13px; color: #4ade80; margin-top: 8px; font-weight: bold; }}
input[type=text], input[type=file], textarea, select {{ width: 100%; padding: 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: white; box-sizing: border-box; margin-bottom: 10px; font-family: Arial, sans-serif; }}
.btn-epg {{ width: 100%; padding: 13px; background: #10b981; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
.btn-pause {{ width: 100%; padding: 13px; background: #ef4444; color: white; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; margin-bottom: 8px; }}
.btn-resume {{ width: 100%; padding: 13px; background: #22c55e; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; margin-bottom: 10px; }}
.btn-logo {{ width: 100%; padding: 13px; background: #06b6d4; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
.btn-logo-del {{ width: 100%; padding: 10px; background: #475569; color: white; font-weight: bold; border: none; border-radius: 8px; cursor: pointer; margin-top: 8px; }}
.btn-ticker {{ width: 100%; padding: 13px; background: #eab308; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
.btn-cam-start {{ width: 100%; padding: 13px; background: #ef4444; color: white; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
.btn-cam-stop {{ width: 100%; padding: 13px; background: #64748b; color: white; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; display: none; margin-top: 8px; }}
.btn-gallery {{ width: 100%; padding: 13px; background: #a855f7; color: white; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
.btn-live {{ width: 100%; padding: 13px; background: #22c55e; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
.btn-add {{ width: 100%; padding: 13px; background: #38bdf8; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
.btn-auto {{ width: 100%; padding: 11px; background: #f59e0b; color: black; font-weight: bold; border: none; border-radius: 8px; cursor: pointer; margin-top: 8px; }}
.list-item {{ display: flex; justify-content: space-between; align-items: center; background: #0f172a; padding: 10px 12px; border-radius: 8px; margin-bottom: 8px; border: 1px solid #334155; gap: 10px; }}
.list-info {{ overflow: hidden; }}
.list-url {{ font-size: 11px; color: #94a3b8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 310px; }}
.list-actions {{ display: flex; gap: 6px; flex-shrink: 0; }}
.btn-icon {{ padding: 8px 12px; border: none; border-radius: 6px; font-weight: bold; cursor: pointer; font-size: 14px; }}
.btn-play {{ background: #22c55e; color: black; }}
.btn-del {{ background: #ef4444; color: white; }}
.progress-wrap {{ width: 100%; background: #0f172a; border-radius: 8px; overflow: hidden; height: 12px; margin-top: 8px; display: none; border: 1px solid #475569; }}
.progress-bar {{ height: 100%; width: 0%; background: #a855f7; transition: width 0.2s; }}
</style>
</head>
<body>
<h2>📺 OmTv — Efir İdarəetmə Pultu (HD 720p)</h2>
<div class="card">
  <span class="live-badge">● CANLI EFİR (24/7 ARXA PLAN AKTİVDİR)</span>
  <div class="gh-badge">{gh_badge}</div>
  <div class="viewers">👁 Real İzləyici: <span id="viewer_count">{len(unique_now)}</span> nəfər</div>
  <p><b>Rejim:</b> <span id="efir_mode">{state["mode"]}</span></p>
  <p style="word-break: break-all; font-size: 13px; color: #94a3b8;"><b>Hazırda gedir:</b> <span id="cur_url">{state["current_url"]}</span></p>
  <p style="word-break: break-all; font-size: 12px; color: #f87171;"><b>FFmpeg Xəta:</b> <span id="ff_err">{state["last_ffmpeg_error"] or "Yoxdur"}</span></p>
  <div class="device-box">
    <b style="font-size: 13px; color: #38bdf8;">📡 Hazırda Baxan Cihazlar:</b>
    <div id="devices_list" style="margin-top: 6px;">Yüklənir...</div>
  </div>
</div>

<div class="card">
  <h3>⏸ Yayımı Dayandır / Fasilə Şəkli</h3>
  <p style="font-size: 13px; color: #facc15; font-weight: bold; margin-top: 0;">{pause_state_badge} | {pause_img_badge}</p>
  <button type="button" class="btn-pause" onclick="pauseBroadcast()">⏸ YAYIMI DAYANDIR (FASİLƏ ŞƏKLİ)</button>
  <button type="button" class="btn-resume" onclick="resumeBroadcast()">▶️ 24/7 YAYIMA DAVAM ET</button>
  <input type="file" id="pause_file" accept="image/*">
  <button type="button" class="btn-logo" onclick="uploadPauseImage()">📤 FASİLƏ ŞƏKLİNİ YÜKLƏ</button>
  <button type="button" class="btn-logo-del" onclick="deletePauseImage()">🗑 Fasilə Şəklini Sil</button>
  <div id="pause_status"></div>
</div>

<div class="card">
  <h3>🕒 Sol Aşağı Canlı Saat (Bakı Vaxtı)</h3>
  <label style="display:flex; align-items:center; gap:8px; font-size:14px; margin-bottom:8px; cursor:pointer;">
    <input type="checkbox" id="clock_enabled" {clock_en_chk} style="width:auto; margin:0;"> Saatı efirdə göstər (sol aşağıda)
  </label>
  <label style="display:flex; align-items:center; gap:8px; font-size:14px; margin-bottom:12px; cursor:pointer;">
    <input type="checkbox" id="clock_seconds" {clock_sec_chk} style="width:auto; margin:0;"> Saniyəni də göstər (SS:DD:ss)
  </label>
  <button type="button" class="btn-epg" onclick="saveClock()">💾 SAAT AYARINI YENİLƏ</button>
</div>

<div class="card">
  <h3>📱 Telefonun Qalereyasından Video Yayımla (1–50 Video)</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">Eyni anda <b>50 dənəyə qədər</b> video seçin. Yüklənən videolar avtomatik <b>Catbox.moe</b>-ya saxlanılır, <b>heç vaxt silinmir</b> və 24/7 növbə ilə ard-arda yayımlanır:</p>
  <input type="file" id="gallery_file" accept="video/*" multiple>
  <button type="button" id="btnUploadPlay" class="btn-gallery" onclick="uploadAndPlayGallery()">📤 YÜKLƏ VƏ 24/7 SİYAHIYA ƏLAVƏ ET</button>
  <div class="progress-wrap" id="progWrap"><div class="progress-bar" id="progBar"></div></div>
  <div id="upload_status"></div>
</div>

<div class="card">
  <h3>▶️ Yeni Video Linki Efirə Ver (Bitəndə Siyahının Axırına Düşür)</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">Linki yapışdırıb <b>İNDİ EFİRƏ VER</b> basın. Əvvəlcə bu video gedəcək, <b>bitdikdən sonra siyahının axırına düşəcək</b> və 24/7 ard-arda yayımlanacaq:</p>
  <input type="text" id="custom_url" value="{safe_live_url}" placeholder="https://...mp4 / .m3u8 və ya YouTube linki">
  <button type="button" class="btn-live" onclick="playCustomInput()">🚀 İNDİ EFİRƏ VER</button>
  <button type="button" class="btn-auto" onclick="backAuto()">🔄 Avtomatik 24/7 Siyahıya Qayıt</button>
</div>

<div class="card">
  <h3>🍪 YouTube Cookies (Bot Blokunu Keçmək)</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">{cookie_badge}:</p>
  <textarea id="yt_cookies_text" rows="3" placeholder="# Netscape HTTP Cookie File..."></textarea>
  <button type="button" class="btn-epg" onclick="saveCookies()">💾 YOUTUBE COOKIES SAXLA</button>
</div>

<div class="card">
  <h3>📅 Veriliş Haqqında Məlumat (EPG)</h3>
  <input type="text" id="epg_title" value="{safe_epg_title}" placeholder="Verilişin adı">
  <textarea id="epg_desc" rows="3" placeholder="Yayım və video haqqında ətraflı məlumat...">{safe_epg_desc}</textarea>
  <label style="display:flex; align-items:center; gap:8px; font-size:13px; margin-bottom:10px; cursor:pointer;">
    <input type="checkbox" id="epg_auto_video" {auto_chk} style="width:auto; margin:0;"> Cari videonun adını da avtomatik açıqlamaya əlavə et
  </label>
  <button type="button" class="btn-epg" onclick="saveEpg()">💾 YAYIM MƏLUMATINI YENİLƏ</button>
</div>

<div class="card">
  <h3>🖼️ Sağ Yuxarı Kanal Loqosu (OmTv Şəkli)</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">{logo_badge}:</p>
  <input type="file" id="logo_file" accept="image/*">
  <button type="button" class="btn-logo" onclick="uploadLogo()">📤 LOQO ŞƏKLİNİ YÜKLƏ VƏ EFİRƏ VER</button>
  <button type="button" class="btn-logo-del" onclick="deleteLogo()">🗑 Şəkil Loqonu Sil (Yazıya Qayıt)</button>
  <div id="logo_status"></div>
</div>

<div class="card">
  <h3>📢 Ekranın Aşağısında Gedən Yazı (24/7)</h3>
  <input type="text" id="ticker_input" value="{safe_ticker_html}" placeholder="Məsələn: OmTv CANLI YAYIM — XOŞ İZLƏMƏLƏR!">
  <button type="button" class="btn-ticker" onclick="saveTicker()">💾 AŞAĞI YAZINI YENİLƏ</button>
</div>

<div class="card">
  <h3>📹 Telefon Kamerası ilə Canlı Yayım</h3>
  <select id="cam_facing">
    <option value="environment">Arxa Kamera (Əsas)</option>
    <option value="user">Ön Kamera (Selfie)</option>
  </select>
  <button type="button" id="btnStartCam" class="btn-cam-start" onclick="startCameraLive()">🔴 KAMERANI AÇ VƏ CANLI YAYIMLA</button>
  <button type="button" id="btnStopCam" class="btn-cam-stop" onclick="stopCameraLive()">⏹ CANLI YAYIMI BİTİR</button>
  <div id="cam_status"></div>
  <video id="preview" autoplay muted playsinline></video>
</div>

<div class="card">
  <h3>➕ 24/7 Siyahıya Yeni Link Əlavə Et (YouTube / MP4)</h3>
  <input type="text" id="new_video_url" placeholder="https://youtu.be/... və ya https://files.catbox.moe/...">
  <button type="button" class="btn-add" onclick="addVideo()">➕ SİYAHIYA ƏLAVƏ ET</button>
  <h3 style="margin-top: 18px;">📋 24/7 Efir Siyahısı ({len(VIDEOS)} video)</h3>
  {playlist_rows}
</div>

<script>
async function sendJson(url, payload) {{
  await fetch(url, {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify(payload)
  }});
  window.location.reload();
}}
function pauseBroadcast() {{ sendJson('/api/pause', {{}}); }}
function resumeBroadcast() {{ sendJson('/api/resume', {{}}); }}
async function uploadPauseImage() {{
  const file = document.getElementById('pause_file').files[0];
  if (!file) return alert('Zəhmət olmasa fasilə şəklini seçin!');
  const statusEl = document.getElementById('pause_status');
  statusEl.style.color = '#38bdf8';
  statusEl.innerText = 'Fasilə şəkli yüklənir...';
  const res = await fetch('/api/upload_pause_image', {{ method: 'POST', body: file }});
  const data = await res.json();
  if (data.ok) {{
    alert('✅ Fasilə şəkli yükləndi və yaddaşa yazıldı!');
    window.location.reload();
  }} else {{
    statusEl.style.color = '#f87171';
    statusEl.innerText = 'Xəta: ' + data.error;
  }}
}}
function deletePauseImage() {{ sendJson('/api/delete_pause_image', {{}}); }}
function saveClock() {{
  sendJson('/api/clock', {{
    enabled: document.getElementById('clock_enabled').checked,
    show_seconds: document.getElementById('clock_seconds').checked
  }});
}}
function saveCookies() {{ sendJson('/api/cookies', {{ cookies: document.getElementById('yt_cookies_text').value }}); }}
function saveEpg() {{
  sendJson('/api/epg', {{
    title: document.getElementById('epg_title').value,
    desc: document.getElementById('epg_desc').value,
    auto_video: document.getElementById('epg_auto_video').checked
  }});
}}
async function uploadLogo() {{
  const file = document.getElementById('logo_file').files[0];
  if (!file) return alert('Zəhmət olmasa qalereyadan OmTv loqo şəklini seçin!');
  const statusEl = document.getElementById('logo_status');
  statusEl.style.color = '#38bdf8';
  statusEl.innerText = 'Loqo yüklənir və GitHub yaddaşına yazılır...';
  const res = await fetch('/api/upload_logo', {{ method: 'POST', body: file }});
  const data = await res.json();
  if (data.ok) {{
    alert('✅ OmTv loqosu efirə yerləşdirildi və həmişəlik yaddaşa yazıldı!');
    window.location.reload();
  }} else {{
    statusEl.style.color = '#f87171';
    statusEl.innerText = 'Xəta: ' + data.error;
  }}
}}
function deleteLogo() {{ sendJson('/api/delete_logo', {{}}); }}
function saveTicker() {{ sendJson('/api/ticker', {{ text: document.getElementById('ticker_input').value }}); }}
function playUrl(u) {{ sendJson('/api/play', {{ video_url: u }}); }}
function playCustomInput() {{
  const u = document.getElementById('custom_url').value.trim();
  if (!u) return alert('Link daxil edin!');
  playUrl(u);
}}
function backAuto() {{ sendJson('/api/auto', {{}}); }}
function addVideo() {{
  const u = document.getElementById('new_video_url').value.trim();
  if (!u) return alert('Link daxil edin!');
  sendJson('/api/add_video', {{ new_url: u }});
}}
function deleteVideo(idx) {{
  if (confirm('Bu videonu 24/7 siyahıdan həmişəlik silmək istəyirsiniz?')) {{
    sendJson('/api/delete_video', {{ index: idx }});
  }}
}}
function uploadSingleFile(file, idx, total, statusEl, progBar) {{
  return new Promise((resolve, reject) => {{
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/upload_play', true);
    xhr.setRequestHeader('X-File-Name', encodeURIComponent(file.name));
    xhr.upload.onprogress = function(e) {{
      if (e.lengthComputable) {{
        const pct = Math.round((e.loaded / e.total) * 100);
        progBar.style.width = pct + '%';
        statusEl.innerText = `Video ${{idx + 1}}/${{total}} (${{file.name}}) yüklənir: ${{pct}}%`;
      }}
    }};
    xhr.onload = function() {{
      try {{
        const res = JSON.parse(xhr.responseText);
        if (res.ok) resolve(res);
        else reject(res.error || 'Yüklənmədi');
      }} catch (err) {{
        reject('Server xətası (fayl çox böyük ola bilər)');
      }}
    }};
    xhr.onerror = function() {{ reject('İnternet bağlantısı xətası'); }};
    xhr.send(file);
  }});
}}
async function uploadAndPlayGallery() {{
  const fileInput = document.getElementById('gallery_file');
  const files = Array.from(fileInput.files || []);
  if (files.length === 0) return alert('Zəhmət olmasa əvvəlcə qalereyadan video seçin!');
  if (files.length > 50) return alert('Bir dəfəyə maksimum 50 video seçə bilərsiniz!');
  const statusEl = document.getElementById('upload_status');
  const progWrap = document.getElementById('progWrap');
  const progBar = document.getElementById('progBar');
  const btn = document.getElementById('btnUploadPlay');
  btn.disabled = true;
  progWrap.style.display = 'block';
  statusEl.style.color = '#38bdf8';
  let uploadedOk = 0;
  for (let i = 0; i < files.length; i++) {{
    progBar.style.width = '0%';
    try {{
      await uploadSingleFile(files[i], i, files.length, statusEl, progBar);
      uploadedOk++;
      updateStats();
    }} catch (err) {{
      statusEl.style.color = '#f87171';
      statusEl.innerText = `Xəta (${{i + 1}}-ci video): ${{err}}`;
      btn.disabled = false;
      return;
    }}
  }}
  btn.disabled = false;
  fileInput.value = '';
  statusEl.style.color = '#4ade80';
  statusEl.innerText = `✅ ${{uploadedOk}} video Catbox.moe yaddaşına yazıldı və 24/7 siyahıya əlavə edildi!`;
  setTimeout(() => window.location.reload(), 1200);
}}
let mediaRecorder = null, localStream = null, isStreaming = false, chunkQueue = [], isUploading = false, sentCount = 0;
async function processUploadQueue() {{
  if (isUploading || chunkQueue.length === 0 || !isStreaming) return;
  isUploading = true;
  const blob = chunkQueue.shift();
  try {{
    const res = await fetch('/api/cam_chunk', {{ method: 'POST', body: blob }});
    const data = await res.json();
    if (data.ok) {{
      sentCount++;
      document.getElementById('cam_status').style.color = '#4ade80';
      document.getElementById('cam_status').innerText = '🔴 CANLI EFİR GEDİR (' + sentCount + ' saniyə)';
    }} else {{
      document.getElementById('cam_status').style.color = '#f87171';
      document.getElementById('cam_status').innerText = 'Xəta: ' + (data.error || 'Yayım dayandı');
    }}
  }} catch (e) {{
    document.getElementById('cam_status').innerText = 'İnternet gözlənilir...';
  }}
  isUploading = false;
  if (chunkQueue.length > 0) processUploadQueue();
}}
async function startCameraLive() {{
  const statusEl = document.getElementById('cam_status');
  try {{
    statusEl.style.color = '#38bdf8';
    statusEl.innerText = 'Kamera açılır...';
    const facing = document.getElementById('cam_facing').value;
    localStream = await navigator.mediaDevices.getUserMedia({{
      video: {{ facingMode: facing, width: {{ ideal: 1280 }}, height: {{ ideal: 720 }} }},
      audio: true
    }});
    const videoEl = document.getElementById('preview');
    videoEl.srcObject = localStream;
    videoEl.style.display = 'block';
    await fetch('/api/cam_start', {{ method: 'POST' }});
    isStreaming = true; sentCount = 0; chunkQueue = [];
    let options = {{ mimeType: 'video/webm;codecs=vp8,opus' }};
    if (!MediaRecorder.isTypeSupported(options.mimeType)) options = {{ mimeType: 'video/webm' }};
    if (!MediaRecorder.isTypeSupported(options.mimeType)) options = {{}};
    mediaRecorder = new MediaRecorder(localStream, options);
    mediaRecorder.ondataavailable = (e) => {{
      if (e.data && e.data.size > 0 && isStreaming) {{
        chunkQueue.push(e.data);
        processUploadQueue();
      }}
    }};
    mediaRecorder.start(1000);
    document.getElementById('btnStartCam').style.display = 'none';
    document.getElementById('btnStopCam').style.display = 'block';
  }} catch (err) {{
    statusEl.style.color = '#f87171';
    statusEl.innerText = 'Xəta: ' + err.message;
  }}
}}
async function stopCameraLive() {{
  isStreaming = false; chunkQueue = [];
  if (mediaRecorder && mediaRecorder.state !== 'inactive') mediaRecorder.stop();
  if (localStream) localStream.getTracks().forEach(track => track.stop());
  await fetch('/api/cam_stop', {{ method: 'POST' }}).catch(() => {{}});
  document.getElementById('preview').style.display = 'none';
  document.getElementById('cam_status').innerText = '';
  document.getElementById('btnStartCam').style.display = 'block';
  document.getElementById('btnStopCam').style.display = 'none';
}}
async function updateStats() {{
  try {{
    let res = await fetch('/stats');
    let data = await res.json();
    document.getElementById('viewer_count').innerText = data.izleyici_sayi;
    document.getElementById('efir_mode').innerText = data.rejim;
    document.getElementById('cur_url').innerText = data.hazirda_gedir;
    if (document.getElementById('ff_err')) document.getElementById('ff_err').innerText = data.ffmpeg_xeta || 'Yoxdur';
    const devBox = document.getElementById('devices_list');
    if (!data.cihazlar || data.cihazlar.length === 0) {{
      devBox.innerHTML = "<span style='color:#64748b; font-size:12px;'>Hazırda heç kim izləmir</span>";
    }} else {{
      devBox.innerHTML = data.cihazlar.map((c, idx) =>
        `<div class="device-row"><b>${{idx + 1}}. ${{c.device}}</b> <span style="color:#94a3b8;">(${{c.ip}})</span><div class="device-ua">${{c.raw_ua}}</div></div>`
      ).join('');
    }}
  }} catch (e) {{}}
}}
updateStats();
setInterval(updateStats, 3000);
</script>
</body>
</html>"""
    return html


# =========================================================
# CLOCK / COOKIES / EPG / TICKER / PLAYLIST APIs
# =========================================================

@app.post("/api/clock")
def api_clock(data: dict = Body(...)):
    global CURRENT_CLOCK
    CURRENT_CLOCK = {
        "enabled": bool(data.get("enabled", True)),
        "show_seconds": bool(data.get("show_seconds", False))
    }
    save_clock(CURRENT_CLOCK)
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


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
        "title": str(data.get("title", "")).strip() or "ORXAN TV — Canlı Yayım",
        "desc": str(data.get("desc", "")).strip(),
        "auto_video": bool(data.get("auto_video", True))
    }
    save_epg(CURRENT_EPG)
    return {"ok": True}


@app.post("/api/ticker")
def api_ticker(data: dict = Body(...)):
    global CURRENT_TICKER
    was_empty = (len(CURRENT_TICKER.strip()) == 0)
    CURRENT_TICKER = str(data.get("text", "")).strip()
    is_now_empty = (len(CURRENT_TICKER) == 0)
    save_ticker(CURRENT_TICKER)
    if was_empty != is_now_empty:
        terminate_ffmpeg(state.get("process"))
    return {"ok": True}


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
        if removed.startswith(GALLERY_STORAGE_DIR + "/") and os.path.exists(removed):
            try:
                os.remove(removed)
            except Exception:
                pass
        if state["current_url"] == get_video_display_name(removed):
            terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/play")
def api_play(data: dict = Body(...)):
    u = str(data.get("video_url", "")).strip()
    if u:
        stop_camera_internal()
        state["paused"] = False
        state["live_source_url"] = ""
        state["override_url"] = u
        state["override_label"] = get_video_display_name(u)
        save_current_state(state.get("current_index", 0), state.get("current_elapsed", 0.0), paused=False)
        save_live_source("", sync_gh=True)
        terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/auto")
def api_auto():
    stop_camera_internal()
    state["paused"] = False
    state["live_source_url"] = ""
    state["override_url"] = None
    state["override_label"] = None
    save_current_state(state.get("current_index", 0), state.get("current_elapsed", 0.0), paused=False)
    save_live_source("", sync_gh=True)
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


# =========================================================
# STATS & HLS ENDPOINTS
# =========================================================

@app.get("/stats")
def stats():
    unique_viewers = get_unique_viewers()
    return {
        "status": "ORXAN TV CANLI",
        "izleyici_sayi": len(unique_viewers),
        "cihazlar": unique_viewers,
        "rejim": state["mode"],
        "hazirda_gedir": state["current_url"],
        "fasile": state["paused"],
        "gonderilen_kb": round(state["bytes_sent"] / 1024, 1),
        "ffmpeg_xeta": state["last_ffmpeg_error"]
    }


@app.get("/")
def home():
    return stats()


@app.get("/orxantv")
def tv_compat(request: Request):
    return RedirectResponse(url="/orxantv.m3u8", status_code=307)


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
    return FileResponse(
        HLS_PLAYLIST,
        media_type="application/vnd.apple.mpegurl",
        headers=headers
    )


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
            "Cache-Control": "public, max-age=5",
            "Access-Control-Allow-Origin": "*"
        }
    )
