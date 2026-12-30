import os, json, time, glob, base64, threading, subprocess, urllib.request, html
from datetime import datetime, timezone, timedelta
from collections import deque
from urllib.parse import unquote
from fastapi import FastAPI, Body, Request
from fastapi.responses import StreamingResponse, HTMLResponse, Response, FileResponse, RedirectResponse

app = FastAPI()

# =========================================================
# ORXAN TV SETTINGS
# Railway Volume mount path: /data
# =========================================================
GITHUB_REPO = "orxan1577/orxan-tv"
GITHUB_BRANCH = "main"
DATA_DIR = os.environ.get("DATA_DIR", "/data")
if not os.path.isdir(DATA_DIR) or not os.access(DATA_DIR, os.W_OK):
    DATA_DIR = "/tmp/orxantv-data"
os.makedirs(DATA_DIR, exist_ok=True)

PLAYLIST_FILE = os.path.join(DATA_DIR, "videos.json")
TICKER_FILE = os.path.join(DATA_DIR, "ticker.txt")
LOGO_IMAGE_FILE = os.path.join(DATA_DIR, "channel_logo.png")
EPG_FILE = os.path.join(DATA_DIR, "epg.json")
STATE_FILE = os.path.join(DATA_DIR, "player_state.json")
COOKIES_FILE = os.path.join(DATA_DIR, "yt_cookies.txt")
LIVE_SOURCE_FILE = os.path.join(DATA_DIR, "live_source.json")
GALLERY_DIR = os.path.join(DATA_DIR, "gallery")
PRIORITY_FILE = os.path.join(DATA_DIR, "priority_queue.json")
PAUSE_FILE = os.path.join(DATA_DIR, "pause.json")
HLS_DIR = "/tmp/orxan_hls"
HLS_PLAYLIST = os.path.join(HLS_DIR, "index.m3u8")
HLS_SEGMENT_PATTERN = os.path.join(HLS_DIR, "seg_%06d.ts")
os.makedirs(GALLERY_DIR, exist_ok=True)
os.makedirs(HLS_DIR, exist_ok=True)
os.environ["TZ"] = "Asia/Baku"
if hasattr(time, "tzset"):
    time.tzset()

DEFAULT_TICKER = "ORXAN TV CANLI YAYIM — XOŞ İZLƏMƏLƏR! • REKLAM VƏ ƏLAQƏ ÜÇÜN: 050 893 24 36 •"
DEFAULT_EPG = {"title": "ORXAN TV — Canlı Yayım", "desc": "24/7 fasiləsiz musiqi, meyxana, maraqlı videolar və canlı efir. Reklam və əlaqə: 050 893 24 36", "auto_video": True}
DEFAULT_VIDEOS = [
    "https://files.catbox.moe/ryxzkf.mp4", "https://files.catbox.moe/0k22w7.mp4",
    "https://files.catbox.moe/fqh6kl.mp4", "https://files.catbox.moe/3jvkft.mp4",
    "https://files.catbox.moe/vw01fx.mp4", "https://files.catbox.moe/1f3w6a.mp4",
    "https://files.catbox.moe/xbs7ez.mp4", "https://files.catbox.moe/tf08q2.mp4",
    "https://files.catbox.moe/q3nkb7.mp4", "https://files.catbox.moe/yk8j0f.mp4",
    "https://files.catbox.moe/ynx5ww.mp4", "https://files.catbox.moe/ii55o1.mp4"
]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"

# =========================================================
# LOCKS / STATE
# =========================================================
github_sync_lock = threading.Lock()
viewer_lock = threading.Lock()
cam_lock = threading.Lock()
producer_lock = threading.Lock()
viewer_sessions = {}
state = {
    "mode": "AVTOMATIK 24/7 EFIR", "current_url": "", "override_url": None,
    "override_label": None, "live_source_url": "", "playing_gallery": False,
    "camera_live": False, "cam_last_ping": 0.0, "process": None,
    "cam_process": None, "last_ffmpeg_error": "", "bytes_sent": 0,
    "current_index": 0, "current_elapsed": 0.0, "paused": False,
    "current_gallery_path": None
}

# =========================================================
# JSON / GITHUB STORAGE
# =========================================================
def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def write_json(path, value):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def get_github_token():
    return (os.environ.get("GITHUB_TOKEN") or "").strip()

def _github_upsert_worker(repo_path, raw_bytes, commit_msg):
    token = get_github_token()
    if not token: return
    with github_sync_lock:
        api = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
        headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json", "User-Agent": "ORXAN-TV-Panel"}
        sha = None
        try:
            req = urllib.request.Request(f"{api}?ref={GITHUB_BRANCH}", headers=headers)
            with urllib.request.urlopen(req, timeout=15) as r: sha = json.loads(r.read()).get("sha")
        except Exception: pass
        payload = {"message": commit_msg, "content": base64.b64encode(raw_bytes).decode(), "branch": GITHUB_BRANCH}
        if sha: payload["sha"] = sha
        try:
            req = urllib.request.Request(api, data=json.dumps(payload).encode(), headers=headers, method="PUT")
            with urllib.request.urlopen(req, timeout=20): pass
        except Exception: pass

def _github_delete_worker(repo_path, commit_msg):
    token = get_github_token()
    if not token: return
    with github_sync_lock:
        api = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
        headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json", "User-Agent": "ORXAN-TV-Panel"}
        try:
            req = urllib.request.Request(f"{api}?ref={GITHUB_BRANCH}", headers=headers)
            with urllib.request.urlopen(req, timeout=15) as r: sha = json.loads(r.read()).get("sha")
            if not sha: return
            payload = {"message": commit_msg, "sha": sha, "branch": GITHUB_BRANCH}
            req = urllib.request.Request(api, data=json.dumps(payload).encode(), headers=headers, method="DELETE")
            with urllib.request.urlopen(req, timeout=20): pass
        except Exception: pass

def sync_file_to_github(repo_path, raw_bytes, msg):
    if get_github_token(): threading.Thread(target=_github_upsert_worker, args=(repo_path, raw_bytes, msg), daemon=True).start()
def delete_file_from_github(repo_path, msg):
    if get_github_token(): threading.Thread(target=_github_delete_worker, args=(repo_path, msg), daemon=True).start()

def save_live_source(url, sync_gh=True):
    raw = json.dumps({"url": url.strip(), "updated_at": time.time()}, ensure_ascii=False, indent=2).encode()
    with open(LIVE_SOURCE_FILE, "wb") as f: f.write(raw)
    if sync_gh: sync_file_to_github("live_source.json", raw, "Update live source URL")

def load_live_source(): return str(read_json(LIVE_SOURCE_FILE, {}).get("url", "")).strip()
def load_saved_state():
    d = read_json(STATE_FILE, {})
    try: return int(d.get("index", 0)), float(d.get("elapsed", 0))
    except Exception: return 0, 0.0

def save_current_state(idx, elapsed=0.0):
    try: write_json(STATE_FILE, {"index": int(idx), "elapsed": round(max(0.0, elapsed), 1), "updated_at": time.time()})
    except Exception: pass

def load_epg():
    d = read_json(EPG_FILE, None)
    if isinstance(d, dict): return {"title": d.get("title", DEFAULT_EPG["title"]), "desc": d.get("desc", DEFAULT_EPG["desc"]), "auto_video": bool(d.get("auto_video", True))}
    save_epg(DEFAULT_EPG, False); return dict(DEFAULT_EPG)
def save_epg(d, sync_gh=True):
    raw = json.dumps(d, ensure_ascii=False, indent=2).encode()
    with open(EPG_FILE, "wb") as f: f.write(raw)
    if sync_gh: sync_file_to_github("epg.json", raw, "Update EPG")
def load_ticker():
    if os.path.isfile(TICKER_FILE):
        try:
            with open(TICKER_FILE, encoding="utf-8") as f: return f.read().strip()
        except Exception: pass
    save_ticker(DEFAULT_TICKER, False); return DEFAULT_TICKER
def save_ticker(text, sync_gh=True):
    clean = text.replace("\n", " ").replace("\r", " ").strip()
    raw = ((clean + " • ") if clean else " ").encode()
    with open(TICKER_FILE, "wb") as f: f.write(raw)
    if sync_gh: sync_file_to_github("ticker.txt", raw, "Update ticker")
def load_videos():
    d = read_json(PLAYLIST_FILE, None)
    if isinstance(d, list): return d
    save_videos(DEFAULT_VIDEOS, False); return list(DEFAULT_VIDEOS)
def save_videos(items, sync_gh=True):
    raw = json.dumps(items, ensure_ascii=False, indent=2).encode()
    with open(PLAYLIST_FILE, "wb") as f: f.write(raw)
    if sync_gh: sync_file_to_github("videos.json", raw, "Update playlist")

VIDEOS = load_videos()
CURRENT_EPG = load_epg()
CURRENT_TICKER = load_ticker()
state["live_source_url"] = load_live_source()
state["paused"] = bool(read_json(PAUSE_FILE, {}).get("paused", False))

# =========================================================
# GALLERY: permanent library + one-time priority queue
# =========================================================
def get_gallery_library():
    return sorted([p for p in glob.glob(os.path.join(GALLERY_DIR, "*.mp4")) if os.path.isfile(p) and os.path.getsize(p) > 0])
def load_priority():
    q = read_json(PRIORITY_FILE, [])
    if not isinstance(q, list): q = []
    q = [p for p in q if isinstance(p, str) and os.path.isfile(p)]
    return q
def save_priority(q): write_json(PRIORITY_FILE, q)
def get_gallery_queue(): return load_priority()
def clear_gallery_queue(): save_priority([])
def remove_priority_item(path): save_priority([p for p in load_priority() if os.path.abspath(p) != os.path.abspath(path)])
def is_paused(): return bool(state.get("paused"))
def set_paused(value):
    state["paused"] = bool(value)
    write_json(PAUSE_FILE, {"paused": bool(value), "updated_at": time.time()})

def clear_hls_files():
    os.makedirs(HLS_DIR, exist_ok=True)
    for f in glob.glob(os.path.join(HLS_DIR, "*")):
        try:
            if os.path.isfile(f): os.remove(f)
        except Exception: pass

def is_youtube_url(url):
    u = (url or "").lower(); return "youtube.com/" in u or "youtu.be/" in u
def has_yt_cookies(): return os.path.isfile(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 10
def has_logo_image(): return os.path.isfile(LOGO_IMAGE_FILE) and os.path.getsize(LOGO_IMAGE_FILE) > 0

def resolve_stream_urls(url):
    if not is_youtube_url(url): return [url], ""
    cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "-f", "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b", "-g"]
    if has_yt_cookies(): cmd.extend(["--cookies", COOKIES_FILE])
    else: cmd.extend(["--extractor-args", "youtube:player_client=android,ios,web"])
    cmd.append(url)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        lines = [x.strip() for x in r.stdout.splitlines() if x.strip().startswith("http")]
        if lines: return lines[:2], ""
        err = (r.stderr or "").strip().splitlines(); return [], (err[-1] if err else "Link çıxarılmadı")
    except Exception as e: return [], str(e)

def terminate_ffmpeg(proc):
    if not proc: return
    try:
        if proc.poll() is None: proc.terminate(); proc.wait(timeout=4)
    except Exception:
        try: proc.kill()
        except Exception: pass

def xml_escape(s): return html.escape(str(s), quote=True)

def parse_device_info(ua):
    u = (ua or "").lower()
    if "televizo" in u: return "📱 Televizo Pleyer"
    if "tivimate" in u: return "📺 TiviMate"
    if "ott" in u: return "📺 OTT Navigator"
    if "smarters" in u: return "📱 IPTV Smart Player"
    if "vlc" in u: return "💻 VLC Media Player"
    if "android" in u or "dalvik" in u: return "📱 Android Cihaz"
    if "tizen" in u or "samsung" in u: return "📺 Samsung Smart TV"
    if "webos" in u or "lg" in u: return "📺 LG Smart TV"
    if "iphone" in u or "ipad" in u: return "🍏 iPhone / iPad"
    if "windows" in u or "chrome" in u: return "🌐 Veb Brauzer"
    return "📺 IPTV Pleyer (Naməlum)"

def register_viewer(request):
    fwd = request.headers.get("x-forwarded-for")
    ip = fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "Naməlum")
    ua = request.headers.get("user-agent", "")
    with viewer_lock: viewer_sessions[ip] = {"ip": ip, "device": parse_device_info(ua), "raw_ua": ua, "last_seen": time.time()}
def get_unique_viewers():
    now = time.time()
    with viewer_lock:
        for ip in [k for k,v in viewer_sessions.items() if now-v["last_seen"] > 45]: viewer_sessions.pop(ip, None)
        return [{"ip":v["ip"], "device":v["device"], "raw_ua":v["raw_ua"]} for v in viewer_sessions.values()]
def read_ffmpeg_stderr(p):
    lines = deque(maxlen=8)
    try:
        for line in iter(p.stderr.readline, b""):
            s = line.decode("utf-8", errors="ignore").strip()
            if s: lines.append(s); state["last_ffmpeg_error"] = " | ".join(list(lines)[-2:])
    except Exception: pass

# =========================================================
# FFMPEG FILTERS / HLS
# =========================================================
def build_ffmpeg_video_args(width=1280, height=720, audio_input_index=0):
    # Clock is rendered by FFmpeg using server timezone Asia/Baku.
    clock = "drawtext=text='%{localtime\\:%H\\\\:%M\\\\:%S}':fontcolor=white:fontsize=27:box=1:boxcolor=black@0.65:boxborderw=8:x=18:y=h-96"
    ticker = bool(CURRENT_TICKER.strip())
    logo_idx = audio_input_index + 1
    if has_logo_image():
        chain = f"[0:v]scale={width}:{height}:flags=lanczos,format=yuv420p,{clock}"
        if ticker:
            chain += f",drawbox=x=0:y=ih-54:w=iw:h=54:color=black@0.75:t=fill,drawtext=textfile={TICKER_FILE}:reload=1:fontcolor=white:fontsize=32:y=h-42:x=w-mod(t*130\\,w+tw)"
        chain += "[bg];"
        chain += f"[{logo_idx}:v]crop=in_w:min(in_h\\,in_w*0.52),scale=220:-1,format=rgba,colorkey=black:0.18:0.12[lg];[bg][lg]overlay=W-w-16:12[outv]"
        return (["-i", LOGO_IMAGE_FILE], ["-filter_complex", chain, "-map", "[outv]", "-map", f"{audio_input_index}:a?"])
    filters = [f"scale={width}:{height}:flags=lanczos,format=yuv420p", "drawtext=text='OmTv':fontcolor=white:fontsize=38:box=1:boxcolor=black@0.55:boxborderw=10:x=w-tw-18:y=14", clock]
    if ticker: filters.append(f"drawbox=x=0:y=ih-54:w=iw:h=54:color=black@0.75:t=fill,drawtext=textfile={TICKER_FILE}:reload=1:fontcolor=white:fontsize=32:y=h-42:x=w-mod(t*130\\,w+tw)")
    if audio_input_index == 0: return ([], ["-vf", ",".join(filters)])
    return ([], ["-vf", ",".join(filters), "-map", "0:v", "-map", f"{audio_input_index}:a?"])

def build_hls_output_args():
    return ["-c:v","libx264","-preset","veryfast","-tune","zerolatency","-threads","0","-profile:v","main","-level","3.1","-r","25","-g","100","-keyint_min","100","-sc_threshold","0","-force_key_frames","expr:gte(t,n_forced*4)","-b:v","2500k","-maxrate","2800k","-bufsize","5000k","-c:a","aac","-b:a","128k","-ar","44100","-ac","2","-f","hls","-hls_time","4","-hls_list_size","5","-hls_delete_threshold","3","-hls_start_number_source","epoch","-hls_flags","delete_segments+omit_endlist+independent_segments","-hls_base_url","/hls/","-hls_segment_filename",HLS_SEGMENT_PATTERN,HLS_PLAYLIST]

def track_elapsed_worker(proc, idx, start_offset):
    start = time.time()
    while proc.poll() is None:
        elapsed = start_offset + time.time() - start
        state["current_elapsed"] = elapsed
        save_current_state(idx, elapsed)
        time.sleep(3)

def play_pause_screen():
    with producer_lock:
        state["mode"] = "⏸ FASİLƏ"
        state["current_url"] = "FASİLƏ — BİRAZDAN DAVAM EDƏCƏK"
        clear_hls_files()
        cmd = ["ffmpeg","-hide_banner","-loglevel","error","-re","-f","lavfi","-i","smptebars=size=1280x720:rate=25","-vf","drawtext=text='FASİLƏ':fontcolor=white:fontsize=86:box=1:boxcolor=black@0.7:boxborderw=24:x=(w-tw)/2:y=(h-th)/2,drawtext=text='%{localtime\\:%H\\\\:%M\\\\:%S}':fontcolor=white:fontsize=28:x=18:y=h-55","-an"] + build_hls_output_args()
        p = None
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            state["process"] = p
            threading.Thread(target=read_ffmpeg_stderr, args=(p,), daemon=True).start()
            while is_paused() and p.poll() is None: time.sleep(0.5)
        except Exception as e: state["last_ffmpeg_error"] = str(e)
        finally:
            terminate_ffmpeg(p)
            if state.get("process") is p: state["process"] = None

def play_single_video(url, display_label=None, start_sec=0.0, track_idx=None):
    with producer_lock:
        state["current_url"] = display_label or url
        state["last_ffmpeg_error"] = ""
        state["bytes_sent"] = 0
        stream_urls, err = resolve_stream_urls(url)
        if not stream_urls:
            state["current_url"] = f"⚠️ Açılmadı ({err}): {url}"; time.sleep(3); return False
        clear_hls_files()
        audio_idx = 1 if len(stream_urls) > 1 else 0
        extra_inputs, filter_args = build_ffmpeg_video_args(1280, 720, audio_idx)
        cmd = ["ffmpeg","-hide_banner","-loglevel","error","-fflags","+genpts+discardcorrupt","-probesize","5000000","-analyzeduration","5000000"]
        for s in stream_urls:
            if s.startswith("http"): cmd += ["-user_agent",UA,"-reconnect","1","-reconnect_streamed","1","-reconnect_delay_max","5"]
            if ".m3u8" not in s.lower():
                if start_sec > 1: cmd += ["-ss", str(int(start_sec))]
                cmd += ["-re"]
            cmd += ["-i",s]
        cmd += extra_inputs + filter_args + build_hls_output_args()
        p = None
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            state["process"] = p
            threading.Thread(target=read_ffmpeg_stderr,args=(p,),daemon=True).start()
            if track_idx is not None: threading.Thread(target=track_elapsed_worker,args=(p,track_idx,start_sec),daemon=True).start()
            p.wait()
        except Exception as e: state["last_ffmpeg_error"] = str(e)
        finally:
            if state.get("process") is p: state["process"] = None
        return not is_paused()

# =========================================================
# CAMERA
# =========================================================
def stop_camera_internal():
    with cam_lock:
        state["camera_live"] = False
        cp = state["cam_process"]; state["cam_process"] = None
        if cp:
            try:
                if cp.stdin and not cp.stdin.closed: cp.stdin.close()
            except Exception: pass
            try: cp.wait(timeout=4)
            except Exception: terminate_ffmpeg(cp)

# =========================================================
# BROADCAST LOOP
# =========================================================
def broadcast_loop():
    idx, resume_sec = load_saved_state()
    first_boot = True
    gallery_idx = 0
    while True:
        try:
            if is_paused():
                play_pause_screen(); time.sleep(0.3); continue
            if state["camera_live"]:
                if time.time() - state["cam_last_ping"] > 15: stop_camera_internal()
                else: time.sleep(0.2); continue
            # Newly uploaded files play once immediately; originals stay in library.
            q = get_gallery_queue()
            if q:
                path = q[0]
                remove_priority_item(path)
                if os.path.isfile(path):
                    state["playing_gallery"] = True; state["current_gallery_path"] = path
                    state["mode"] = f"📱 YENİ QALEREYA VİDEOSU ({len(q)-1} növbədə)"
                    play_single_video(path, "📱 Yeni video: " + os.path.basename(path))
                    state["playing_gallery"] = False; state["current_gallery_path"] = None
                continue
            # Then repeat all permanent gallery videos in sorted order.
            gallery = get_gallery_library()
            if gallery:
                if gallery_idx >= len(gallery): gallery_idx = 0
                path = gallery[gallery_idx]
                state["playing_gallery"] = True; state["current_gallery_path"] = path
                state["mode"] = f"📚 DAİMİ QALEREYA ({gallery_idx+1}/{len(gallery)})"
                play_single_video(path, "📚 Qalereya: " + os.path.basename(path))
                state["playing_gallery"] = False; state["current_gallery_path"] = None
                if not is_paused() and not get_gallery_queue(): gallery_idx = (gallery_idx + 1) % max(1,len(gallery))
                continue
            if state.get("live_source_url"):
                u = state["live_source_url"]; state["mode"] = "📡 CANLI YAYIM (AVTOMATİK 24/7)"
                play_single_video(u, "📡 Canlı Yayım: " + u); time.sleep(1); continue
            if state.get("override_url"):
                u, label = state["override_url"], state["override_label"]
                state["override_url"] = None; state["override_label"] = None
                state["mode"] = "XÜSUSİ VIDEO YAYIMI"; play_single_video(u,label); continue
            if not VIDEOS:
                state["mode"] = "SİYAHI BOŞDUR (LİNK ƏLAVƏ EDİN)"; state["current_url"] = "-"; time.sleep(1); continue
            if idx >= len(VIDEOS): idx = 0; resume_sec = 0
            start_at = resume_sec if first_boot else 0
            first_boot = False; resume_sec = 0
            state["current_index"] = idx; state["current_elapsed"] = start_at; save_current_state(idx,start_at)
            state["mode"] = f"AVTOMATİK 24/7 EFİR ({idx+1}/{len(VIDEOS)})"
            completed = play_single_video(VIDEOS[idx], start_sec=start_at, track_idx=idx)
            if is_paused():
                _, saved_elapsed = load_saved_state(); resume_sec = saved_elapsed
                continue
            if state.get("override_url") or state.get("live_source_url") or state["camera_live"] or get_gallery_queue(): continue
            idx = (idx + 1) % len(VIDEOS); save_current_state(idx,0)
        except Exception as e:
            state["last_ffmpeg_error"] = str(e); time.sleep(2)

@app.on_event("startup")
def start_broadcast(): threading.Thread(target=broadcast_loop,daemon=True).start()

# =========================================================
# EPG
# =========================================================
@app.get("/epg.xml")
def get_epg_xml():
    tz = timezone(timedelta(hours=4)); now = datetime.now(tz); hour = now.replace(minute=0,second=0,microsecond=0)
    title = CURRENT_EPG.get("title",DEFAULT_EPG["title"]); desc = CURRENT_EPG.get("desc","")
    if state["camera_live"]: title = "🔴 CANLI YAYIM: " + title
    elif CURRENT_EPG.get("auto_video",True) and state["current_url"]: desc += " | Efirdə: " + state["current_url"] + " (" + state["mode"] + ")"
    body = ""
    for h in range(-2,24):
        a = hour+timedelta(hours=h); b=a+timedelta(hours=1)
        body += f'<programme start="{a.strftime("%Y%m%d%H%M%S %z")}" stop="{b.strftime("%Y%m%d%H%M%S %z")}" channel="orxantv"><title lang="az">{xml_escape(title)}</title><desc lang="az">{xml_escape(desc)}</desc></programme>\n'
    return Response('<?xml version="1.0" encoding="UTF-8"?><tv generator-info-name="ORXAN TV"><channel id="orxantv"><display-name>ORXAN TV</display-name></channel>'+body+'</tv>',media_type="application/xml; charset=utf-8")

# =========================================================
# ADMIN PANEL
# =========================================================
def admin_page():
    videos_html = "".join(f'<div class="item"><div><b>{i+1}. {html.escape(v)}</b></div><button onclick="playUrl({json.dumps(v)})">▶</button><button onclick="deleteVideo({i})">🗑</button></div>' for i,v in enumerate(VIDEOS)) or "Siyahı boşdur"
    gallery_html = "".join(f'<div class="item"><div><b>{html.escape(os.path.basename(p))}</b></div><button class="del" onclick="deleteGallery({json.dumps(os.path.basename(p))})">🗑 Sil</button></div>' for p in get_gallery_library()) or "Qalereyada video yoxdur"
    checked = "checked" if CURRENT_EPG.get("auto_video",True) else ""
    return f'''<!doctype html><html lang="az"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ORXAN TV Admin</title><style>
body{{font-family:Arial;background:#0f172a;color:#f8fafc;padding:14px;max-width:700px;margin:auto}}.card{{background:#1e293b;padding:16px;border-radius:12px;margin:12px 0;border:1px solid #334155}}input,textarea,select{{width:100%;box-sizing:border-box;padding:12px;margin:6px 0 10px;background:#0f172a;color:white;border:1px solid #475569;border-radius:8px}}button{{padding:11px;border:0;border-radius:7px;background:#38bdf8;font-weight:bold;margin:3px;cursor:pointer}}.green{{background:#22c55e}}.red{{background:#ef4444;color:white}}.purple{{background:#a855f7;color:white}}.yellow{{background:#eab308}}.item{{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:9px;background:#0f172a;border-radius:7px;margin:6px 0;overflow-wrap:anywhere}}small{{color:#cbd5e1}}#status{{color:#4ade80;white-space:pre-wrap}}
</style></head><body><h2>📺 ORXAN TV — Efir idarəetməsi</h2><div class="card"><b>Rejim:</b> <span id="mode">{html.escape(state['mode'])}</span><p><b>Hazırda:</b> <span id="current">{html.escape(state['current_url'])}</span></p><p>İzləyici: <span id="viewers">0</span> | Növbə: <span id="queue">0</span></p><p id="err">{html.escape(state['last_ffmpeg_error'])}</p><button class="yellow" onclick="pauseTV()">⏸ FASİLƏ</button><button class="green" onclick="resumeTV()">▶ DAVAM ET</button><button onclick="autoTV()">🔄 Avtomatik rejim</button></div>
<div class="card"><h3>📱 Telefon qalereyasından video yüklə</h3><small>Videolar daimi saxlanılır, yeni yüklənən əvvəlcə yayımlanır, sonra qalereya dövrünə qoşulur.</small><input id="gallery" type="file" accept="video/mp4,video/*" multiple><button class="purple" onclick="uploadGallery()">📤 YÜKLƏ VƏ İLK EFİRƏ VER</button><div id="status"></div><h4>Daimi qalereya ({len(get_gallery_library())})</h4>{gallery_html}</div>
<div class="card"><h3>📡 Canlı yayım linki</h3><input id="live" value="{html.escape(state.get('live_source_url') or '',quote=True)}" placeholder="M3U8 / MP4 / YouTube linki"><button class="green" onclick="playCustom()">İNDİ EFİRƏ VER</button></div>
<div class="card"><h3>➕ 24/7 playlist</h3><input id="newurl" placeholder="Video linki"><button onclick="addVideo()">Əlavə et</button>{videos_html}</div>
<div class="card"><h3>📢 Ekran yazısı</h3><input id="ticker" value="{html.escape(CURRENT_TICKER,quote=True)}"><button class="yellow" onclick="post('/api/ticker',{{text:val('ticker')}})">Yazını saxla</button></div>
<div class="card"><h3>📅 EPG məlumatı</h3><input id="epgt" value="{html.escape(CURRENT_EPG.get('title',''),quote=True)}"><textarea id="epgd">{html.escape(CURRENT_EPG.get('desc',''))}</textarea><label><input style="width:auto" type="checkbox" id="epga" {checked}> Cari video adını göstər</label><button onclick="post('/api/epg',{{title:val('epgt'),desc:val('epgd'),auto_video:document.getElementById('epga').checked}})">EPG saxla</button></div>
<div class="card"><h3>🖼 Kanal loqosu</h3><input id="logo" type="file" accept="image/*"><button onclick="uploadLogo()">Loqo yüklə</button><button class="red" onclick="post('/api/delete_logo',{{}})">Loqonu sil</button></div>
<div class="card"><h3>📹 Telefon kamerası ilə canlı yayım</h3><select id="facing"><option value="environment">Arxa kamera</option><option value="user">Ön kamera</option></select><video id="preview" autoplay muted playsinline style="display:none;width:100%;margin-top:8px"></video><button class="red" id="camstart" onclick="startCam()">🔴 Kameranı aç</button><button id="camstop" style="display:none" onclick="stopCam()">Yayımı bitir</button><p id="cammsg"></p></div>
<div class="card"><h3>🍪 YouTube Cookies</h3><textarea id="cookies" placeholder="Netscape cookie mətni"></textarea><button onclick="post('/api/cookies',{{cookies:val('cookies')}})">Cookies saxla</button></div>
<script>
const val=id=>document.getElementById(id).value;async function post(url,data){{let r=await fetch(url,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(data)}});let d=await r.json();if(!d.ok)alert(d.error||'Xəta');else location.reload();}}
function playUrl(u){{post('/api/play',{{video_url:u}})}}function playCustom(){{post('/api/play',{{video_url:val('live')}})}}function autoTV(){{post('/api/auto',{{}})}}function pauseTV(){{post('/api/pause',{{}})}}function resumeTV(){{post('/api/resume',{{}})}}function addVideo(){{post('/api/add_video',{{new_url:val('newurl')}})}}function deleteVideo(i){{if(confirm('Siyahıdan silinsin?'))post('/api/delete_video',{{index:i}})}}function deleteGallery(n){{if(confirm('Daimi qalereyadan silinsin?'))post('/api/delete_gallery',{{name:n}})}}
async function uploadLogo(){{let f=document.getElementById('logo').files[0];if(!f)return alert('Şəkil seçin');let r=await fetch('/api/upload_logo',{{method:'POST',body:f}});let d=await r.json();if(d.ok)location.reload();else alert(d.error)}}
async function uploadGallery(){{let fs=[...document.getElementById('gallery').files];if(!fs.length)return alert('Video seçin');if(fs.length>10)return alert('Maksimum 10 video');let s=document.getElementById('status');for(let i=0;i<fs.length;i++){{s.innerText=`${{i+1}}/${{fs.length}} yüklənir...`;let r=await fetch('/api/upload_play',{{method:'POST',headers:{{'X-File-Name':encodeURIComponent(fs[i].name)}},body:fs[i]}});let d=await r.json();if(!d.ok){{s.innerText='Xəta: '+d.error;return}}}}s.innerText='Yükləmə tamamlandı';location.reload()}}
let camStream=null, camRecorder=null, camQueue=[], camBusy=false;async function camSend(){{if(camBusy||!camQueue.length)return;camBusy=true;let blob=camQueue.shift();try{{await fetch('/api/cam_chunk',{{method:'POST',body:blob}})}}catch(e){{}}camBusy=false;if(camQueue.length)camSend()}}async function startCam(){{try{{camStream=await navigator.mediaDevices.getUserMedia({{video:{{facingMode:val('facing'),width:{{ideal:1280}},height:{{ideal:720}}}},audio:true}});let v=document.getElementById('preview');v.srcObject=camStream;v.style.display='block';let r=await fetch('/api/cam_start',{{method:'POST'}});let d=await r.json();if(!d.ok)throw Error(d.error||'Kamera yayımı başlamadı');let mt='video/webm;codecs=vp8,opus';if(!MediaRecorder.isTypeSupported(mt))mt='video/webm';camRecorder=new MediaRecorder(camStream,MediaRecorder.isTypeSupported(mt)?{{mimeType:mt}}:{{}});camRecorder.ondataavailable=e=>{{if(e.data&&e.data.size){{camQueue.push(e.data);camSend()}}}};camRecorder.start(1000);document.getElementById('camstart').style.display='none';document.getElementById('camstop').style.display='inline-block';document.getElementById('cammsg').innerText='🔴 Canlı kamera yayımı gedir'}}catch(e){{document.getElementById('cammsg').innerText='Xəta: '+e.message}}}}async function stopCam(){{if(camRecorder&&camRecorder.state!=='inactive')camRecorder.stop();if(camStream)camStream.getTracks().forEach(t=>t.stop());camQueue=[];await fetch('/api/cam_stop',{{method:'POST'}});document.getElementById('preview').style.display='none';document.getElementById('camstart').style.display='inline-block';document.getElementById('camstop').style.display='none';document.getElementById('cammsg').innerText='Kamera yayımı bitdi'}}
async function stats(){{try{{let d=await(await fetch('/stats')).json();document.getElementById('mode').innerText=d.rejim;document.getElementById('current').innerText=d.hazirda_gedir;document.getElementById('viewers').innerText=d.izleyici_sayi;document.getElementById('queue').innerText=d.qalereya_novbe;document.getElementById('err').innerText=d.ffmpeg_xeta||''}}catch(e){{}}}}setInterval(stats,3000);stats();
</script></body></html>'''

@app.get("/admin", response_class=HTMLResponse)
def admin_panel(): return admin_page()

# =========================================================
# APIs
# =========================================================
@app.post("/api/upload_logo")
async def api_upload_logo(request: Request):
    try:
        data = await request.body()
        if not data: return {"ok":False,"error":"Şəkil boşdur"}
        with open(LOGO_IMAGE_FILE,"wb") as f: f.write(data)
        sync_file_to_github("channel_logo.png",data,"Upload channel logo")
        terminate_ffmpeg(state.get("process")); return {"ok":True}
    except Exception as e: return {"ok":False,"error":str(e)}

@app.post("/api/delete_logo")
def api_delete_logo():
    try:
        if os.path.exists(LOGO_IMAGE_FILE): os.remove(LOGO_IMAGE_FILE)
    except Exception: pass
    delete_file_from_github("channel_logo.png","Delete channel logo"); terminate_ffmpeg(state.get("process")); return {"ok":True}

@app.post("/api/upload_play")
async def api_upload_play(request: Request):
    try:
        raw = unquote(request.headers.get("x-file-name","video.mp4"))
        name = "".join(c for c in os.path.basename(raw) if c.isalnum() or c in "._-") or "video.mp4"
        if not name.lower().endswith(".mp4"): name += ".mp4"
        final = os.path.join(GALLERY_DIR,f"{int(time.time()*1000)}_{name}"); tmp = final+".part"
        with open(tmp,"wb") as f:
            async for chunk in request.stream():
                if chunk: f.write(chunk)
        if not os.path.isfile(tmp) or os.path.getsize(tmp)==0:
            if os.path.exists(tmp): os.remove(tmp)
            return {"ok":False,"error":"Fayl boşdur"}
        os.replace(tmp,final)
        q=load_priority(); q.append(final); save_priority(q)
        stop_camera_internal(); terminate_ffmpeg(state.get("process"))
        return {"ok":True,"queue_count":len(get_gallery_queue()),"gallery_count":len(get_gallery_library())}
    except Exception as e: return {"ok":False,"error":str(e)}

@app.post("/api/delete_gallery")
def api_delete_gallery(data:dict=Body(...)):
    name=os.path.basename(str(data.get("name","")))
    if not name or name != str(data.get("name","")): return {"ok":False,"error":"Yanlış fayl adı"}
    path=os.path.join(GALLERY_DIR,name)
    if not os.path.isfile(path): return {"ok":False,"error":"Video tapılmadı"}
    save_priority([p for p in load_priority() if os.path.abspath(p)!=os.path.abspath(path)])
    if state.get("current_gallery_path") and os.path.abspath(state["current_gallery_path"])==os.path.abspath(path): terminate_ffmpeg(state.get("process"))
    try: os.remove(path); return {"ok":True}
    except Exception as e: return {"ok":False,"error":str(e)}

@app.post("/api/pause")
def api_pause():
    set_paused(True); terminate_ffmpeg(state.get("process")); state["mode"]="⏸ FASİLƏ"; return {"ok":True}
@app.post("/api/resume")
def api_resume():
    set_paused(False); terminate_ffmpeg(state.get("process")); return {"ok":True}

@app.post("/api/cam_start")
def api_cam_start():
    stop_camera_internal(); terminate_ffmpeg(state.get("process")); clear_hls_files()
    state["camera_live"]=True; state["cam_last_ping"]=time.time(); state["mode"]="🔴 CANLI KAMERA YAYIMI"; state["current_url"]="Telefon Kamerası (Canlı Efir)"
    extra,filters=build_ffmpeg_video_args(1280,720,0)
    cmd=["ffmpeg","-hide_banner","-loglevel","error","-fflags","+genpts+discardcorrupt","-i","pipe:0"]+extra+filters+build_hls_output_args()
    try:
        p=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE); state["cam_process"]=p
        threading.Thread(target=read_ffmpeg_stderr,args=(p,),daemon=True).start(); return {"ok":True}
    except Exception as e: state["camera_live"]=False; state["last_ffmpeg_error"]=str(e); return {"ok":False,"error":str(e)}
@app.post("/api/cam_chunk")
async def api_cam_chunk(request:Request):
    if not state["camera_live"]: return {"ok":False,"error":"Kamera aktiv deyil"}
    data=await request.body(); state["cam_last_ping"]=time.time()
    with cam_lock:
        p=state["cam_process"]
        if p and p.stdin and p.poll() is None:
            try: p.stdin.write(data); p.stdin.flush(); return {"ok":True}
            except Exception as e: return {"ok":False,"error":str(e)}
    return {"ok":False,"error":"FFmpeg prosesi dayandı"}
@app.post("/api/cam_stop")
def api_cam_stop(): stop_camera_internal(); return {"ok":True}

@app.post("/api/cookies")
def api_cookies(data:dict=Body(...)):
    s=str(data.get("cookies"," ")).strip()
    if s:
        with open(COOKIES_FILE,"w",encoding="utf-8") as f: f.write(s+"\n")
    elif os.path.exists(COOKIES_FILE): os.remove(COOKIES_FILE)
    return {"ok":True}
@app.post("/api/epg")
def api_epg(data:dict=Body(...)):
    global CURRENT_EPG
    CURRENT_EPG={"title":str(data.get("title","")).strip() or DEFAULT_EPG["title"],"desc":str(data.get("desc","")).strip(),"auto_video":bool(data.get("auto_video",True))}
    save_epg(CURRENT_EPG); return {"ok":True}
@app.post("/api/ticker")
def api_ticker(data:dict=Body(...)):
    global CURRENT_TICKER
    old=bool(CURRENT_TICKER.strip()); CURRENT_TICKER=str(data.get("text","")).strip(); save_ticker(CURRENT_TICKER)
    if old != bool(CURRENT_TICKER.strip()): terminate_ffmpeg(state.get("process"))
    return {"ok":True}
@app.post("/api/add_video")
def api_add_video(data:dict=Body(...)):
    u=str(data.get("new_url","")).strip()
    if u and u not in VIDEOS: VIDEOS.append(u); save_videos(VIDEOS)
    return {"ok":True}
@app.post("/api/delete_video")
def api_delete_video(data:dict=Body(...)):
    try: i=int(data.get("index",-1))
    except Exception: i=-1
    if 0<=i<len(VIDEOS):
        removed=VIDEOS.pop(i); save_videos(VIDEOS)
        if state["current_url"]==removed: terminate_ffmpeg(state.get("process"))
    return {"ok":True}
@app.post("/api/play")
def api_play(data:dict=Body(...)):
    u=str(data.get("video_url","")).strip()
    if u:
        stop_camera_internal(); state["live_source_url"]=u; state["override_url"]=None; state["override_label"]=None
        save_live_source(u); terminate_ffmpeg(state.get("process"))
    return {"ok":True}
@app.post("/api/auto")
def api_auto():
    stop_camera_internal(); clear_gallery_queue(); state["live_source_url"]=""; state["override_url"]=None; state["override_label"]=None
    save_live_source(""); terminate_ffmpeg(state.get("process")); return {"ok":True}

# =========================================================
# STATS / HLS
# =========================================================
@app.get("/stats")
def stats():
    viewers=get_unique_viewers()
    return {"status":"ORXAN TV CANLI","izleyici_sayi":len(viewers),"cihazlar":viewers,"qalereya_novbe":len(get_gallery_queue()),"qalereya_sayi":len(get_gallery_library()),"rejim":state["mode"],"hazirda_gedir":state["current_url"],"gonderilen_kb":round(state["bytes_sent"]/1024,1),"ffmpeg_xeta":state["last_ffmpeg_error"],"paused":is_paused()}
@app.get("/")
def home(): return stats()
@app.get("/orxantv")
def tv_compat(request:Request): return RedirectResponse(url="/orxantv.m3u8",status_code=307)
@app.get("/orxantv.m3u8")
def tv_hls(request:Request):
    register_viewer(request); headers={"Cache-Control":"no-cache, no-store, must-revalidate","Pragma":"no-cache","Expires":"0","Access-Control-Allow-Origin":"*"}
    if not os.path.isfile(HLS_PLAYLIST): return Response("#EXTM3U\n#EXT-X-VERSION:3\n",media_type="application/vnd.apple.mpegurl",headers=headers)
    return FileResponse(HLS_PLAYLIST,media_type="application/vnd.apple.mpegurl",headers=headers)
@app.get("/hls/{filename}")
def hls_segment(filename:str,request:Request):
    register_viewer(request)
    if not filename.startswith("seg_") or not filename.endswith(".ts") or "/" in filename or "\\" in filename: return Response(status_code=404)
    path=os.path.join(HLS_DIR,filename)
    if not os.path.isfile(path): return Response(status_code=404)
    return FileResponse(path,media_type="video/mp2t",headers={"Cache-Control":"public, max-age=5","Access-Control-Allow-Origin":"*"})
