import os
import json
import time
import glob
import base64
import threading
import subprocess
import urllib.request
from datetime import datetime, timezone, timedelta
from collections import deque, Counter
from urllib.parse import unquote
from fastapi import FastAPI, Body, Request
from fastapi.responses import (
    HTMLResponse,
    Response,
    FileResponse,
    RedirectResponse,
)

# Bakı saatı
os.environ["TZ"] = "Asia/Baku"
try:
    time.tzset()
except Exception:
    pass

app = FastAPI()

# =========================================================
# ORXAN TV SETTINGS
# =========================================================
GITHUB_REPO = "orxan1577/orxan-tv"
GITHUB_BRANCH = "main"
TICKER_FILE = "ticker.txt"
CLOCK_FILE = "/tmp/orxan_clock.txt"
LOGO_IMAGE_FILE = "channel_logo.png"
PAUSE_IMAGE_FILE = "pause_image.png"
EPG_FILE = "epg.json"
STATE_FILE = "player_state.json"
COOKIES_FILE = "yt_cookies.txt"
LIVE_SOURCE_FILE = "live_source.json"

# Qalereya videoları silinmir, daimi qovluqda qalır
GALLERY_LIBRARY_DIR = os.path.abspath("gallery_library")
HLS_DIR = "/tmp/orxan_hls"
HLS_PLAYLIST = os.path.join(HLS_DIR, "index.m3u8")
HLS_SEGMENT_PATTERN = os.path.join(HLS_DIR, "seg_%06d.ts")

os.makedirs(GALLERY_LIBRARY_DIR, exist_ok=True)
os.makedirs(HLS_DIR, exist_ok=True)

DEFAULT_TICKER = (
    "ORXAN TV CANLI YAYIM — XOŞ İZLƏMƏLƏR! "
    "• REKLAM VƏ ƏLAQƏ ÜÇÜN: 050 893 24 36 • "
)

DEFAULT_EPG = {
    "title": "ORXAN TV — Canlı Yayım",
    "desc": "24/7 fasiləsiz musiqi, meyxana, maraqlı videolar və canlı efir. Reklam və əlaqə: 050 893 24 36",
    "auto_video": True,
}

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# =========================================================
# LOCKS AND STATE
# =========================================================
github_sync_lock = threading.Lock()
viewer_lock = threading.Lock()
cam_lock = threading.Lock()
producer_lock = threading.Lock()

viewer_sessions = {}

state = {
    "mode": "AVTOMATIK 24/7 EFIR",
    "current_url": "",
    "live_source_url": "",
    "paused": False,
    "priority_queue": deque(),
    "camera_live": False,
    "cam_last_ping": 0.0,
    "process": None,
    "cam_process": None,
    "last_ffmpeg_error": "",
    "bytes_sent": 0,
    "current_index": 0,
    "current_elapsed": 0.0,
    # Kəsilən videonun davam etməsi üçün
    "resume_pending": False,
    "resume_index": 0,
    "resume_elapsed": 0.0,
}

# =========================================================
# CANLI SAAT YENİLƏYİCİSİ (100% İŞLƏYƏN ÜSUL)
# =========================================================
def clock_updater_worker():
    az_tz = timezone(timedelta(hours=4))
    tmp_path = CLOCK_FILE + ".tmp"
    while True:
        try:
            now_str = datetime.now(az_tz).strftime("%H:%M:%S")
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(now_str)
            os.replace(tmp_path, CLOCK_FILE)
        except Exception:
            pass
        time.sleep(1)

# İlk dəfə dərhal yaz
try:
    with open(CLOCK_FILE, "w", encoding="utf-8") as _cf:
        _cf.write(datetime.now(timezone(timedelta(hours=4))).strftime("%H:%M:%S"))
except Exception:
    pass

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
            "Content-Type": "application/json",
        }
        sha = None
        try:
            req_get = urllib.request.Request(
                f"{api_url}?ref={GITHUB_BRANCH}", headers=headers, method="GET"
            )
            with urllib.request.urlopen(req_get, timeout=15) as resp:
                info = json.loads(resp.read().decode("utf-8"))
                sha = info.get("sha")
        except Exception:
            sha = None
        payload = {
            "message": commit_msg,
            "content": base64.b64encode(raw_bytes).decode("ascii"),
            "branch": GITHUB_BRANCH,
        }
        if sha:
            payload["sha"] = sha
        try:
            req_put = urllib.request.Request(
                api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="PUT",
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
            "Content-Type": "application/json",
        }
        try:
            req_get = urllib.request.Request(
                f"{api_url}?ref={GITHUB_BRANCH}", headers=headers, method="GET"
            )
            with urllib.request.urlopen(req_get, timeout=15) as resp:
                info = json.loads(resp.read().decode("utf-8"))
                sha = info.get("sha")
            if not sha:
                return
            payload = {
                "message": commit_msg,
                "sha": sha,
                "branch": GITHUB_BRANCH,
            }
            req_del = urllib.request.Request(
                api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="DELETE",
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
            daemon=True,
        ).start()


def delete_file_from_github(repo_path: str, commit_msg: str):
    if get_github_token():
        threading.Thread(
            target=_github_delete_worker,
            args=(repo_path, commit_msg),
            daemon=True,
        ).start()


# =========================================================
# FILE STORAGE
# =========================================================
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
        indent=2,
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
                return int(data.get("index", 0)), float(data.get("elapsed", 0.0))
        except Exception:
            pass
    return 0, 0.0


def save_current_state(idx: int, elapsed: float = 0.0):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "index": idx,
                    "elapsed": round(max(0.0, elapsed), 1),
                    "updated_at": time.time(),
                },
                f,
            )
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
                        "auto_video": bool(data.get("auto_video", True)),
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


CURRENT_EPG = load_epg()
CURRENT_TICKER = load_ticker()
save_ticker(CURRENT_TICKER, sync_gh=False)
state["live_source_url"] = load_live_source()

# =========================================================
# HELPERS
# =========================================================
def get_gallery_library_files():
    files = sorted(glob.glob(os.path.join(GALLERY_LIBRARY_DIR, "*.mp4")))
    return [f for f in files if os.path.exists(f) and os.path.getsize(f) > 0]


def save_interrupt_point():
    """Cari 7/24 videosunun qaldığı saniyəni yadda saxlayır."""
    if (
        not state["paused"]
        and not state["camera_live"]
        and not state.get("live_source_url")
        and state["current_elapsed"] > 1.0
    ):
        state["resume_pending"] = True
        state["resume_index"] = state["current_index"]
        state["resume_elapsed"] = state["current_elapsed"]
        save_current_state(state["current_index"], state["current_elapsed"])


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


def is_local_file(path: str) -> bool:
    return bool(path) and os.path.isfile(path)


def has_yt_cookies() -> bool:
    return os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 10


def has_logo_image() -> bool:
    return os.path.exists(LOGO_IMAGE_FILE) and os.path.getsize(LOGO_IMAGE_FILE) > 0


def has_pause_image() -> bool:
    return os.path.exists(PAUSE_IMAGE_FILE) and os.path.getsize(PAUSE_IMAGE_FILE) > 0


def resolve_stream_urls(url: str):
    if is_local_file(url) or not is_youtube_url(url):
        return [url], ""

    def _run_ytdlp(use_cookies: bool, client_args: str = "", fmt: str = ""):
        cmd = [
            "yt-dlp",
            "--no-playlist",
            "--no-warnings",
            "--no-check-certificates",
            "--geo-bypass",
        ]
        if fmt:
            cmd.extend(["-f", fmt])
        cmd.append("-g")
        if use_cookies and has_yt_cookies():
            cmd.extend(["--cookies", COOKIES_FILE])
        if client_args:
            cmd.extend(["--extractor-args", f"youtube:player_client={client_args}"])
        cmd.append(url)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)

    attempts = [
        (False, "android_vr", ""),
        (False, "ios", ""),
        (False, "android", ""),
        (False, "tv", ""),
        (False, "mweb", ""),
    ]
    if has_yt_cookies():
        attempts.extend([
            (True, "web", ""),
            (True, "mweb", ""),
            (True, "tv", ""),
        ])

    errors_seen = []
    for use_ck, c_args, fmt in attempts:
        try:
            res = _run_ytdlp(use_ck, c_args, fmt)
            lines = [
                line.strip()
                for line in res.stdout.splitlines()
                if line.strip().startswith("http")
            ]
            if lines:
                return lines[:2], ""
            err_lines = [l.strip() for l in (res.stderr or "").splitlines() if l.strip()]
            tag = f"{'CK' if use_ck else 'NO-CK'}:{c_args or 'default'}"
            msg = err_lines[-1][:90] if err_lines else "Boş cavab"
            errors_seen.append(f"[{tag}] {msg}")
        except Exception as e:
            errors_seen.append(f"[{c_args or 'default'}] {str(e)[:70]}")

    return [], " || ".join(list(dict.fromkeys(errors_seen))[:3])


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
    # Hər cihaz ayrı sayılsın (IP + User-Agent kombinasiyası)
    session_key = f"{ip}|{ua[:80]}"
    with viewer_lock:
        viewer_sessions[session_key] = {
            "ip": ip,
            "device": parse_device_info(ua),
            "raw_ua": ua,
            "last_seen": time.time(),
        }


def get_unique_viewers():
    now = time.time()
    with viewer_lock:
        expired = [
            k for k, item in viewer_sessions.items() if now - item["last_seen"] > 45
        ]
        for k in expired:
            viewer_sessions.pop(k, None)
        return [
            {"ip": item["ip"], "device": item["device"], "raw_ua": item["raw_ua"]}
            for item in viewer_sessions.values()
        ]


def get_device_summary(viewers):
    counts = Counter(v["device"] for v in viewers)
    return [{"device": dev, "count": cnt} for dev, cnt in counts.most_common()]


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
# VIDEO FILTERS (HD 1280x720 + CANLI SAAT AŞAĞI SOLDA)
# =========================================================
def build_ffmpeg_video_args(width=1280, height=720, audio_input_index=0):
    use_logo = has_logo_image()
    use_ticker = bool(CURRENT_TICKER.strip())
    logo_idx = audio_input_index + 1

    # Canlı saat — arxasında qara kölgə yoxdur, daha aşağıdadır
    clock_filter = (
        f"drawtext=textfile={CLOCK_FILE}:reload=1:"
        "fontcolor=white:fontsize=30:"
        "x=18:y=h-84"
    )

    if use_logo:
        v_chain = f"[0:v]scale={width}:{height}:flags=lanczos,format=yuv420p"
        if use_ticker:
            v_chain += (
                f",drawbox=x=0:y=ih-54:w=iw:h=54:color=black@0.75:t=fill,"
                f"drawtext=textfile={TICKER_FILE}:reload=1:fontcolor=white:fontsize=32:"
                f"y=h-42:x=w-mod(t*130\\,w+tw)"
            )
        v_chain += f",{clock_filter}[bg];"
        logo_chain = (
            f"[{logo_idx}:v]crop=in_w:min(in_h\\,in_w*0.52),scale=220:-1,format=rgba,"
            "colorkey=black:0.18:0.12[lg];"
            "[bg][lg]overlay=W-w-16:12[outv]"
        )
        return (
            ["-i", LOGO_IMAGE_FILE],
            [
                "-filter_complex",
                v_chain + logo_chain,
                "-map",
                "[outv]",
                "-map",
                f"{audio_input_index}:a?",
            ],
        )

    filters = [
        f"scale={width}:{height}:flags=lanczos,format=yuv420p",
        "drawtext=text='OmTv':fontcolor=white:fontsize=38:box=1:boxcolor=black@0.55:boxborderw=10:x=w-tw-18:y=14",
        clock_filter,
    ]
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
# HLS PRODUCER (4 SANİYƏ — HD 720p)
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
        HLS_PLAYLIST,
    ]


def track_elapsed_worker(proc, idx, start_offset):
    start_ts = time.time()
    while proc.poll() is None:
        elapsed = start_offset + (time.time() - start_ts)
        state["current_elapsed"] = elapsed
        save_current_state(idx, elapsed)
        time.sleep(2)


def play_pause_screen():
    with producer_lock:
        state["mode"] = "⏸️ EFİR FASİLƏDƏDİR (ŞƏKİL AKTİVDİR)"
        state["current_url"] = "Fasilə şəkli" if has_pause_image() else "Fasilə ekranı (Qara)"
        state["last_ffmpeg_error"] = ""
        clear_hls_files()

        extra_inputs, filter_args = build_ffmpeg_video_args(1280, 720, audio_input_index=1)
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]

        if has_pause_image():
            cmd.extend(["-loop", "1", "-framerate", "25", "-re", "-i", PAUSE_IMAGE_FILE])
        else:
            cmd.extend(["-f", "lavfi", "-re", "-i", "color=c=black:s=1280x720:r=25"])

        cmd.extend(["-f", "lavfi", "-re", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])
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
        state["current_url"] = display_label if display_label else url
        state["last_ffmpeg_error"] = ""
        state["bytes_sent"] = 0

        # Əgər YouTube linkidirsə: yt-dlp -> pipe:0 -> FFmpeg (403 Forbidden OLMUR!)
        if not is_local_file(url) and is_youtube_url(url):
            clear_hls_files()
            extra_inputs, filter_args = build_ffmpeg_video_args(
                1280, 720, audio_input_index=0
            )
            yt_cmd = [
                "yt-dlp",
                "--no-playlist",
                "--no-warnings",
                "--no-check-certificates",
                "--geo-bypass",
                "-f", "b[height<=720]/b/best",
                "--extractor-args", "youtube:player_client=android_vr,ios,android",
                "-o", "-",
                url,
            ]
            if has_yt_cookies():
                yt_cmd.insert(1, COOKIES_FILE)
                yt_cmd.insert(1, "--cookies")

            ff_cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel", "error",
                "-fflags", "+genpts+discardcorrupt",
                "-probesize", "10M",
                "-analyzeduration", "10M",
                "-re",
                "-i", "pipe:0",
            ]
            ff_cmd.extend(extra_inputs)
            ff_cmd.extend(filter_args)
            ff_cmd.extend(build_hls_output_args())

            yt_proc = None
            ff_proc = None
            try:
                yt_proc = subprocess.Popen(
                    yt_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE
                )
                ff_proc = subprocess.Popen(
                    ff_cmd,
                    stdin=yt_proc.stdout,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                yt_proc.stdout.close()
                state["process"] = ff_proc
                threading.Thread(
                    target=read_ffmpeg_stderr, args=(ff_proc,), daemon=True
                ).start()
                threading.Thread(
                    target=read_ffmpeg_stderr, args=(yt_proc,), daemon=True
                ).start()
                ff_proc.wait()
            except Exception as e:
                state["last_ffmpeg_error"] = str(e)
            finally:
                terminate_ffmpeg(yt_proc)
                if state.get("process") is ff_proc:
                    state["process"] = None
                time.sleep(0.5)
            return

        # Lokal qalereya videosu və ya birbaşa .m3u8 linki
        stream_urls, err = resolve_stream_urls(url)
        if not stream_urls:
            state["last_ffmpeg_error"] = err
            state["current_url"] = f"⚠️ Açılmadı ({err}): {url}"
            time.sleep(3)
            return

        clear_hls_files()
        audio_idx = 1 if len(stream_urls) > 1 else 0
        extra_inputs, filter_args = build_ffmpeg_video_args(
            1280, 720, audio_input_index=audio_idx
        )
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-fflags", "+genpts+discardcorrupt",
            "-probesize", "5000000",
            "-analyzeduration", "5000000",
        ]
        for s_url in stream_urls:
            s_str = str(s_url)
            if s_str.startswith("http"):
                cmd.extend([
                    "-user_agent", UA,
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5",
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
                    daemon=True,
                ).start()
            p.wait()
        except Exception as e:
            state["last_ffmpeg_error"] = str(e)
        finally:
            if state.get("process") is p:
                state["process"] = None
            time.sleep(0.5)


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
# BROADCAST LOOP (YENİ VİDEO -> SONRA KÖHNƏ VİDEO QALDIĞI YERDƏN)
# =========================================================
def broadcast_loop():
    idx, resume_sec = load_saved_state()
    first_boot = True

    while True:
        try:
            if state["camera_live"]:
                if time.time() - state["cam_last_ping"] > 15:
                    stop_camera_internal()
                else:
                    time.sleep(0.2)
                continue

            # 1. Efir fasilədədirsə şəkli saxla
            if state["paused"]:
                play_pause_screen()
                continue

            # 2. Yeni video əlavə olunubsa BİRİNCİ onu yayımla
            if state["priority_queue"]:
                next_file = state["priority_queue"].popleft()
                if os.path.exists(next_file):
                    orig_name = os.path.basename(next_file).split("_", 1)[-1]
                    state["mode"] = f"🆕 YENİ VİDEO EFİRDƏDİR (Növbədə {len(state['priority_queue'])})"
                    play_single_video(next_file, f"📱 Yeni Video: {orig_name}", track_idx=None)
                continue

            # 3. Xüsusi canlı yayım linki
            if state.get("live_source_url"):
                live_url = state["live_source_url"]
                state["mode"] = "📡 CANLI YAYIM (AVTOMATİK 24/7)"
                play_single_video(live_url, f"📡 Canlı Yayım: {live_url}", track_idx=None)
                time.sleep(1)
                continue

            # 4. 7/24 Avtomatik Qalereya Siyahısı
            playlist = get_gallery_library_files()
            if not playlist:
                state["mode"] = "QALEREYA BOŞDUR (VİDEO ƏLAVƏ EDİN)"
                state["current_url"] = "-"
                time.sleep(1)
                continue

            # Əgər yeni video və ya fasilə əvvəlki videonu kəsibsə, həmin saniyədən davam et!
            if state["resume_pending"]:
                idx = state["resume_index"]
                start_at = state["resume_elapsed"]
                state["resume_pending"] = False
            elif first_boot:
                start_at = resume_sec
                first_boot = False
            else:
                start_at = 0.0

            if idx >= len(playlist):
                idx = 0
                start_at = 0.0

            state["current_index"] = idx
            state["current_elapsed"] = start_at
            save_current_state(idx, start_at)

            url = playlist[idx]
            label = f"📱 Qalereya: {os.path.basename(url).split('_', 1)[-1]}"
            state["mode"] = f"AVTOMATIK 24/7 EFIR ({idx + 1}/{len(playlist)})"
            play_single_video(url, display_label=label, start_sec=start_at, track_idx=idx)

            # Yalnız video normal şəkildə bitəndə növbəti videoya keç
            if (
                not state["paused"]
                and not state["priority_queue"]
                and not state["resume_pending"]
                and not state.get("live_source_url")
                and not state["camera_live"]
            ):
                playlist_after = get_gallery_library_files()
                if playlist_after:
                    idx = (idx + 1) % len(playlist_after)
                    save_current_state(idx, 0.0)
        except Exception as e:
            state["last_ffmpeg_error"] = str(e)
            time.sleep(2)


@app.on_event("startup")
def start_broadcast():
    threading.Thread(target=clock_updater_worker, daemon=True).start()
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
    elif state["paused"]:
        title_text = f"⏸️ FASİLƏ: {title_text}"
    elif CURRENT_EPG.get("auto_video", True) and state["current_url"]:
        cur_name = (
            state["current_url"].split("/")[-1]
            if "/" in state["current_url"]
            else state["current_url"]
        )
        desc_text = f"{desc_text} | Efirdə: {cur_name} ({state['mode']})"
    safe_title = xml_escape(title_text)
    safe_desc = xml_escape(desc_text)
    programmes_xml = ""
    for h in range(-2, 24):
        p_start = hour_start + timedelta(hours=h)
        p_stop = p_start + timedelta(hours=1)
        start_str = p_start.strftime("%Y%m%d%H%M%S %z")
        stop_str = p_stop.strftime("%Y%m%d%H%M%S %z")
        programmes_xml += (
            f' <programme start="{start_str}" stop="{stop_str}" channel="orxantv">\n'
            f' <title lang="az">{safe_title}</title>\n'
            f' <desc lang="az">{safe_desc}</desc>\n'
            f" </programme>\n"
        )
    xml_content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<tv generator-info-name="ORXAN TV EPG">\n'
        ' <channel id="orxantv">\n'
        ' <display-name lang="az">ORXAN TV</display-name>\n'
        ' <display-name lang="az">OmTv</display-name>\n'
        " </channel>\n"
        f"{programmes_xml}</tv>"
    )
    return Response(content=xml_content, media_type="application/xml; charset=utf-8")


# =========================================================
# PAUSE / LOGO / GALLERY / CAMERA APIs
# =========================================================
@app.post("/api/upload_pause_image")
async def api_upload_pause_image(request: Request):
    try:
        data = await request.body()
        if not data:
            return {"ok": False, "error": "Şəkil boşdur"}
        with open(PAUSE_IMAGE_FILE, "wb") as f:
            f.write(data)
        sync_file_to_github(PAUSE_IMAGE_FILE, data, "Upload pause image from admin panel")
        if state["paused"]:
            terminate_ffmpeg(state.get("process"))
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/pause")
def api_pause():
    save_interrupt_point()
    stop_camera_internal()
    state["paused"] = True
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/resume")
def api_resume():
    state["paused"] = False
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/upload_logo")
async def api_upload_logo(request: Request):
    try:
        data = await request.body()
        if not data:
            return {"ok": False, "error": "Şəkil boşdur"}
        with open(LOGO_IMAGE_FILE, "wb") as f:
            f.write(data)
        sync_file_to_github(LOGO_IMAGE_FILE, data, "Upload channel logo from admin panel")
        save_interrupt_point()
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
    save_interrupt_point()
    terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/upload_play")
async def api_upload_play(request: Request):
    try:
        raw_name = unquote(request.headers.get("x-file-name", "video.mp4"))
        safe_name = "".join(c for c in raw_name if c.isalnum() or c in "._-") or "video.mp4"
        if not safe_name.lower().endswith(".mp4"):
            safe_name += ".mp4"
        ts = int(time.time() * 1000)
        temp_part = os.path.join(GALLERY_LIBRARY_DIR, f"{ts}_{safe_name}.part")
        final_path = os.path.join(GALLERY_LIBRARY_DIR, f"{ts}_{safe_name}")
        with open(temp_part, "wb") as f:
            async for chunk in request.stream():
                if chunk:
                    f.write(chunk)
        if os.path.exists(temp_part) and os.path.getsize(temp_part) > 0:
            os.replace(temp_part, final_path)
            save_interrupt_point()
            stop_camera_internal()
            state["paused"] = False
            state["priority_queue"].append(final_path)
            terminate_ffmpeg(state.get("process"))
            return {"ok": True, "library_count": len(get_gallery_library_files())}
        else:
            if os.path.exists(temp_part):
                os.remove(temp_part)
            return {"ok": False, "error": "Fayl boşdur"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/delete_gallery")
def api_delete_gallery(data: dict = Body(...)):
    filename = str(data.get("filename", "")).strip()
    if "/" in filename or "\\" in filename or not filename:
        return {"ok": False}
    target = os.path.join(GALLERY_LIBRARY_DIR, filename)
    if os.path.exists(target):
        try:
            os.remove(target)
            if state["current_url"].endswith(filename.split("_", 1)[-1]):
                terminate_ffmpeg(state.get("process"))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    return {"ok": False}


@app.post("/api/cam_start")
def api_cam_start():
    save_interrupt_point()
    stop_camera_internal()
    state["paused"] = False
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
        "-loglevel",
        "error",
        "-fflags",
        "+genpts+discardcorrupt",
        "-i",
        "pipe:0",
    ]
    cmd.extend(extra_inputs)
    cmd.extend(filter_args)
    cmd.extend(build_hls_output_args())
    try:
        cam_proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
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
    gallery_files = get_gallery_library_files()
    gallery_rows = ""
    for i, gf in enumerate(gallery_files):
        fname = os.path.basename(gf)
        display_name = fname.split("_", 1)[-1]
        gallery_rows += f"""
        <div class="list-item">
          <div class="list-info">
            <b>{i + 1}. 📱 {display_name}</b>
          </div>
          <div class="list-actions">
            <button type="button" class="btn-icon btn-del" onclick="deleteGallery('{fname}')" title="Sil">🗑</button>
          </div>
        </div>"""
    if not gallery_rows:
        gallery_rows = "<p style='color:#94a3b8; font-size:12px;'>Yaddaşda qalereya videosu yoxdur.</p>"

    unique_now = get_unique_viewers()
    safe_ticker_html = CURRENT_TICKER.replace('"', "&quot;")
    safe_epg_title = CURRENT_EPG.get("title", "").replace('"', "&quot;")
    safe_epg_desc = CURRENT_EPG.get("desc", "").replace("<", "&lt;").replace(">", "&gt;")
    safe_live_url = (state.get("live_source_url") or "").replace('"', "&quot;")
    auto_chk = "checked" if CURRENT_EPG.get("auto_video", True) else ""
    logo_badge = "✅ Şəkil loqo aktivdir" if has_logo_image() else "ℹ️ Hazırda sadə yazı loqosu aktivdir"
    pause_badge = "✅ Fasilə şəkli yüklənib" if has_pause_image() else "ℹ️ Şəkil yüklənməyib (qara ekran görünəcək)"
    cookie_badge = f"✅ Cookies aktivdir ({os.path.getsize(COOKIES_FILE)} bayt)" if has_yt_cookies() else "⚠️ Cookies yüklənməyib"
    gh_badge = "✅ GitHub Yaddaşı Aktivdir" if get_github_token() else "⚠️ GITHUB_TOKEN tapılmadı"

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
  .device-row {{ padding: 6px 0; border-bottom: 1px solid #1e293b; font-size: 13px; display: flex; justify-content: space-between; align-items: center; }}
  .device-row:last-child {{ border-bottom: none; }}
  .badge-cnt {{ background: #38bdf8; color: #0f172a; font-weight: bold; padding: 2px 8px; border-radius: 10px; font-size: 12px; }}
  video {{ width: 100%; border-radius: 10px; background: #000; display: none; margin-top: 10px; border: 2px solid #ef4444; }}
  #cam_status, #upload_status, #logo_status, #pause_status {{ font-size: 13px; color: #4ade80; margin-top: 8px; font-weight: bold; }}
  input[type=text], input[type=file], textarea, select {{ width: 100%; padding: 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: white; box-sizing: border-box; margin-bottom: 10px; font-family: Arial, sans-serif; }}
  button {{ width: 100%; padding: 13px; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; margin-top: 4px; }}
  .btn-epg {{ background: #10b981; color: black; }}
  .btn-logo {{ background: #06b6d4; color: black; }}
  .btn-logo-del {{ background: #475569; color: white; margin-top: 8px; }}
  .btn-ticker {{ background: #eab308; color: black; }}
  .btn-cam-start {{ background: #ef4444; color: white; }}
  .btn-cam-stop {{ background: #64748b; color: white; display: none; margin-top: 8px; }}
  .btn-gallery {{ background: #a855f7; color: white; }}
  .btn-live {{ background: #22c55e; color: black; }}
  .btn-auto {{ background: #f59e0b; color: black; margin-top: 8px; }}
  .btn-pause {{ background: #f97316; color: white; }}
  .btn-resume {{ background: #22c55e; color: black; margin-top: 8px; }}
  .list-item {{ display: flex; justify-content: space-between; align-items: center; background: #0f172a; padding: 10px 12px; border-radius: 8px; margin-bottom: 8px; border: 1px solid #334155; gap: 10px; }}
  .list-info {{ overflow: hidden; }}
  .list-actions {{ display: flex; gap: 6px; flex-shrink: 0; }}
  .btn-icon {{ width: auto; padding: 8px 12px; margin: 0; font-size: 14px; }}
  .btn-del {{ background: #ef4444; color: white; }}
  .progress-wrap {{ width: 100%; background: #0f172a; border-radius: 8px; overflow: hidden; height: 12px; margin-top: 8px; display: none; border: 1px solid #475569; }}
  .progress-bar {{ height: 100%; width: 0%; background: #a855f7; transition: width 0.2s; }}
</style>
</head>
<body>
<h2>📺 OmTv — Efir İdarəetmə Pultu (HD 720p)</h2>

<div class="card">
  <span class="live-badge">● CANLI EFİR (7/24 + CANLI SAAT AKTİVDİR)</span>
  <div class="gh-badge">{gh_badge}</div>
  <div class="viewers">👁 Qoşulan Cihaz Sayı: <span id="viewer_count">{len(unique_now)}</span></div>
  <p><b>Rejim:</b> <span id="efir_mode">{state["mode"]}</span></p>
  <p style="word-break: break-all; font-size: 13px; color: #94a3b8;"><b>Hazırda gedir:</b> <span id="cur_url">{state["current_url"]}</span></p>
  <p style="word-break: break-all; font-size: 12px; color: #f87171;"><b>FFmpeg / YT Xəta:</b> <span id="ff_err">{state["last_ffmpeg_error"] or "Yoxdur"}</span></p>
  <div class="device-box">
    <b style="font-size: 13px; color: #38bdf8;">📊 Cihaz Növünə Görə Sayı:</b>
    <div id="device_summary" style="margin-top: 6px;">Yüklənir...</div>
  </div>
  <div class="device-box">
    <b style="font-size: 13px; color: #38bdf8;">📡 Hazırda Baxan Bütün Cihazlar:</b>
    <div id="devices_list" style="margin-top: 6px;">Yüklənir...</div>
  </div>
</div>

<div class="card">
  <h3>⏸️ Efirə Fasilə Ver / Şəkil Saxla</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">{pause_badge}. Fasilə verəndə ekranda bu şəkil qalır:</p>
  <input type="file" id="pause_file" accept="image/*">
  <button type="button" class="btn-logo" onclick="uploadPauseImage()">📤 FASİLƏ ŞƏKLİNİ YÜKLƏ</button>
  <button type="button" class="btn-pause" onclick="pauseBroadcast()">⏸️ EFİRƏ FASİLƏ VER (ŞƏKLİ GÖSTƏR)</button>
  <button type="button" class="btn-resume" onclick="resumeBroadcast()">▶️ EFİRİ DAVAM ETDİR</button>
  <div id="pause_status"></div>
</div>

<div class="card">
  <h3>📱 Telefonun Qalereyasından Video Yayımla (7/24 Yaddaşda Qalır)</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">Yeni video yükləyəndə <b>birinci o yayımlanır</b>. Bitəndən sonra köhnə video <b>kəsildiyi saniyədən</b> davam edir:</p>
  <input type="file" id="gallery_file" accept="video/*" multiple>
  <button type="button" id="btnUploadPlay" class="btn-gallery" onclick="uploadAndPlayGallery()">📤 YÜKLƏ VƏ İNDİ EFİRƏ VER</button>
  <div class="progress-wrap" id="progWrap"><div class="progress-bar" id="progBar"></div></div>
  <div id="upload_status"></div>
  <h4 style="margin-top: 14px; margin-bottom: 8px;">💾 Yaddaşdakı Qalereya Videoları ({len(gallery_files)})</h4>
  {gallery_rows}
</div>

<div class="card">
  <h3>📡 Canlı Yayım Linki (M3U8 / AzTV / ATV / YouTube — 24/7)</h3>
  <input type="text" id="custom_url" value="{safe_live_url}" placeholder="https://...m3u8 və ya YouTube linki">
  <button type="button" class="btn-live" onclick="playCustomInput()">🚀 İNDİ EFİRƏ VER (24/7)</button>
  <button type="button" class="btn-auto" onclick="backAuto()">🔄 Avtomatik 24/7 Siyahıya Qayıt</button>
</div>

<div class="card">
  <h3>🍪 YouTube Cookies</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">{cookie_badge}</p>
  <textarea id="yt_cookies_text" rows="3" placeholder="# Netscape HTTP Cookie File..."></textarea>
  <button type="button" class="btn-epg" onclick="saveCookies()">💾 YOUTUBE COOKIES SAXLA</button>
</div>

<div class="card">
  <h3>📅 Veriliş Haqqında Məlumat (EPG)</h3>
  <input type="text" id="epg_title" value="{safe_epg_title}" placeholder="Verilişin adı">
  <textarea id="epg_desc" rows="3" placeholder="Açıqlama...">{safe_epg_desc}</textarea>
  <label style="display:flex; align-items:center; gap:8px; font-size:13px; margin-bottom:10px; cursor:pointer;">
    <input type="checkbox" id="epg_auto_video" {auto_chk} style="width:auto; margin:0;"> Cari videonun adını da əlavə et
  </label>
  <button type="button" class="btn-epg" onclick="saveEpg()">💾 YAYIM MƏLUMATINI YENİLƏ</button>
</div>

<div class="card">
  <h3>🖼️ Sağ Yuxarı Kanal Loqosu</h3>
  <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">{logo_badge}</p>
  <input type="file" id="logo_file" accept="image/*">
  <button type="button" class="btn-logo" onclick="uploadLogo()">📤 LOQO ŞƏKLİNİ YÜKLƏ</button>
  <button type="button" class="btn-logo-del" onclick="deleteLogo()">🗑 Şəkil Loqonu Sil</button>
  <div id="logo_status"></div>
</div>

<div class="card">
  <h3>📢 Ekranın Aşağısında Gedən Yazı</h3>
  <input type="text" id="ticker_input" value="{safe_ticker_html}">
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

<script>
async function sendJson(url, payload) {{
  await fetch(url, {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }}, body: JSON.stringify(payload) }});
  window.location.reload();
}}
async function uploadPauseImage() {{
  const file = document.getElementById('pause_file').files[0];
  if (!file) return alert('Zəhmət olmasa fasilə şəkli seçin!');
  const s = document.getElementById('pause_status');
  s.innerText = 'Yüklənir...';
  const res = await fetch('/api/upload_pause_image', {{ method: 'POST', body: file }});
  const data = await res.json();
  if (data.ok) {{ s.innerText = '✅ Fasilə şəkli yükləndi!'; setTimeout(() => location.reload(), 600); }}
  else {{ s.style.color = '#f87171'; s.innerText = 'Xəta: ' + data.error; }}
}}
function pauseBroadcast() {{ sendJson('/api/pause', {{}}); }}
function resumeBroadcast() {{ sendJson('/api/resume', {{}}); }}
function saveCookies() {{ sendJson('/api/cookies', {{ cookies: document.getElementById('yt_cookies_text').value }}); }}
function saveEpg() {{ sendJson('/api/epg', {{ title: document.getElementById('epg_title').value, desc: document.getElementById('epg_desc').value, auto_video: document.getElementById('epg_auto_video').checked }}); }}
async function uploadLogo() {{
  const file = document.getElementById('logo_file').files[0];
  if (!file) return alert('Loqo şəkli seçin!');
  const res = await fetch('/api/upload_logo', {{ method: 'POST', body: file }});
  const data = await res.json();
  if (data.ok) window.location.reload();
}}
function deleteLogo() {{ sendJson('/api/delete_logo', {{}}); }}
function saveTicker() {{ sendJson('/api/ticker', {{ text: document.getElementById('ticker_input').value }}); }}
function playCustomInput() {{
  const u = document.getElementById('custom_url').value.trim();
  if (!u) return alert('Link daxil edin!');
  sendJson('/api/play', {{ video_url: u }});
}}
function backAuto() {{ sendJson('/api/auto', {{}}); }}
function deleteGallery(fname) {{
  if (confirm('Bu qalereya videosunu yaddaşdan silmək istəyirsiniz?')) sendJson('/api/delete_gallery', {{ filename: fname }});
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
        statusEl.innerText = `Video ${{idx + 1}}/${{total}} yüklənir: ${{pct}}%`;
      }}
    }};
    xhr.onload = function() {{
      try {{
        const res = JSON.parse(xhr.responseText);
        if (res.ok) resolve(res); else reject(res.error || 'Yüklənmədi');
      }} catch (err) {{ reject('Server xətası'); }}
    }};
    xhr.onerror = function() {{ reject('İnternet xətası'); }};
    xhr.send(file);
  }});
}}
async function uploadAndPlayGallery() {{
  const fileInput = document.getElementById('gallery_file');
  const files = Array.from(fileInput.files || []);
  if (files.length === 0) return alert('Video seçin!');
  const statusEl = document.getElementById('upload_status');
  const progWrap = document.getElementById('progWrap');
  const progBar = document.getElementById('progBar');
  const btn = document.getElementById('btnUploadPlay');
  btn.disabled = true; progWrap.style.display = 'block';
  for (let i = 0; i < files.length; i++) {{
    progBar.style.width = '0%';
    try {{ await uploadSingleFile(files[i], i, files.length, statusEl, progBar); }}
    catch (err) {{ statusEl.style.color = '#f87171'; statusEl.innerText = 'Xəta: ' + err; btn.disabled = false; return; }}
  }}
  statusEl.innerText = '✅ Video yükləndi! İndi birinci yayımlanır, bitəndə köhnə video qaldığı yerdən davam edəcək.';
  setTimeout(() => location.reload(), 1000);
}}
let mediaRecorder = null, localStream = null, isStreaming = false, chunkQueue = [], isUploading = false, sentCount = 0;
async function processUploadQueue() {{
  if (isUploading || chunkQueue.length === 0 || !isStreaming) return;
  isUploading = true; const blob = chunkQueue.shift();
  try {{
    const res = await fetch('/api/cam_chunk', {{ method: 'POST', body: blob }});
    const data = await res.json();
    if (data.ok) {{ sentCount++; document.getElementById('cam_status').innerText = '🔴 CANLI EFİR (' + sentCount + ' san)'; }}
  }} catch (e) {{}}
  isUploading = false; if (chunkQueue.length > 0) processUploadQueue();
}}
async function startCameraLive() {{
  const statusEl = document.getElementById('cam_status');
  try {{
    const facing = document.getElementById('cam_facing').value;
    localStream = await navigator.mediaDevices.getUserMedia({{ video: {{ facingMode: facing, width: {{ ideal: 1280 }}, height: {{ ideal: 720 }} }}, audio: true }});
    const videoEl = document.getElementById('preview'); videoEl.srcObject = localStream; videoEl.style.display = 'block';
    await fetch('/api/cam_start', {{ method: 'POST' }});
    isStreaming = true; sentCount = 0; chunkQueue = [];
    let options = {{ mimeType: 'video/webm;codecs=vp8,opus' }};
    if (!MediaRecorder.isTypeSupported(options.mimeType)) options = {{}};
    mediaRecorder = new MediaRecorder(localStream, options);
    mediaRecorder.ondataavailable = (e) => {{ if (e.data && e.data.size > 0 && isStreaming) {{ chunkQueue.push(e.data); processUploadQueue(); }} }};
    mediaRecorder.start(1000);
    document.getElementById('btnStartCam').style.display = 'none';
    document.getElementById('btnStopCam').style.display = 'block';
  }} catch (err) {{ statusEl.style.color = '#f87171'; statusEl.innerText = 'Xəta: ' + err.message; }}
}}
async function stopCameraLive() {{
  isStreaming = false; chunkQueue = [];
  if (mediaRecorder && mediaRecorder.state !== 'inactive') mediaRecorder.stop();
  if (localStream) localStream.getTracks().forEach(t => t.stop());
  await fetch('/api/cam_stop', {{ method: 'POST' }}).catch(() => {{}});
  document.getElementById('preview').style.display = 'none';
  document.getElementById('btnStartCam').style.display = 'block';
  document.getElementById('btnStopCam').style.display = 'none';
}}
async function updateStats() {{
  try {{
    let res = await fetch('/stats'); let data = await res.json();
    document.getElementById('viewer_count').innerText = data.izleyici_sayi;
    document.getElementById('efir_mode').innerText = data.rejim;
    document.getElementById('cur_url').innerText = data.hazirda_gedir;
    document.getElementById('ff_err').innerText = data.ffmpeg_xeta || 'Yoxdur';

    const sumBox = document.getElementById('device_summary');
    if (!data.cihaz_saylari || data.cihaz_saylari.length === 0) {{
      sumBox.innerHTML = "<span style='color:#64748b; font-size:12px;'>Hazırda qoşulan cihaz yoxdur</span>";
    }} else {{
      sumBox.innerHTML = data.cihaz_saylari.map(s =>
        `<div class="device-row"><span>${{s.device}}</span><span class="badge-cnt">${{s.count}} ədəd</span></div>`
      ).join('');
    }}

    const devBox = document.getElementById('devices_list');
    if (!data.cihazlar || data.cihazlar.length === 0) {{
      devBox.innerHTML = "<span style='color:#64748b; font-size:12px;'>Hazırda heç kim izləmir</span>";
    }} else {{
      devBox.innerHTML = data.cihazlar.map((c, idx) =>
        `<div class="device-row"><span><b>${{idx + 1}}. ${{c.device}}</b></span><span style="color:#94a3b8; font-size:11px;">${{c.ip}}</span></div>`
      ).join('');
    }}
  }} catch (e) {{}}
}}
updateStats(); setInterval(updateStats, 3000);
</script>
</body>
</html>"""
    return html


# =========================================================
# COOKIES / EPG / TICKER / LIVE APIs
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
        "title": str(data.get("title", "")).strip() or "ORXAN TV — Canlı Yayım",
        "desc": str(data.get("desc", "")).strip(),
        "auto_video": bool(data.get("auto_video", True)),
    }
    save_epg(CURRENT_EPG)
    return {"ok": True}


@app.post("/api/ticker")
def api_ticker(data: dict = Body(...)):
    global CURRENT_TICKER
    was_empty = len(CURRENT_TICKER.strip()) == 0
    CURRENT_TICKER = str(data.get("text", "")).strip()
    is_now_empty = len(CURRENT_TICKER) == 0
    save_ticker(CURRENT_TICKER)
    if was_empty != is_now_empty:
        save_interrupt_point()
        terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/play")
def api_play(data: dict = Body(...)):
    u = str(data.get("video_url", "")).strip()
    if u:
        save_interrupt_point()
        stop_camera_internal()
        state["paused"] = False
        state["live_source_url"] = u
        save_live_source(u, sync_gh=True)
        terminate_ffmpeg(state.get("process"))
    return {"ok": True}


@app.post("/api/auto")
def api_auto():
    stop_camera_internal()
    state["paused"] = False
    state["live_source_url"] = ""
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
        "cihaz_saylari": get_device_summary(unique_viewers),
        "cihazlar": unique_viewers,
        "qalereya_novbe": len(get_gallery_library_files()),
        "rejim": state["mode"],
        "hazirda_gedir": state["current_url"],
        "gonderilen_kb": round(state["bytes_sent"] / 1024, 1),
        "ffmpeg_xeta": state["last_ffmpeg_error"],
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
        "Access-Control-Allow-Origin": "*",
    }
    if not os.path.isfile(HLS_PLAYLIST):
        return Response(
            content="#EXTM3U\n#EXT-X-VERSION:3\n",
            media_type="application/vnd.apple.mpegurl",
            headers=headers,
        )
    return FileResponse(
        HLS_PLAYLIST, media_type="application/vnd.apple.mpegurl", headers=headers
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
            "Access-Control-Allow-Origin": "*",
        },
    )
