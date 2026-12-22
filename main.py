import os
import json
import time
import threading
import subprocess
from datetime import datetime, timezone, timedelta
from collections import deque
from fastapi import FastAPI, Body, Request
from fastapi.responses import StreamingResponse, HTMLResponse, Response

app = FastAPI()

PLAYLIST_FILE = "videos.json"
TICKER_FILE = "ticker.txt"
LOGO_IMAGE_FILE = "channel_logo.png"
EPG_FILE = "epg.json"
GALLERY_TEMP_FILE = "/tmp/gallery_live.mp4"

DEFAULT_TICKER = "ORXAN TV CANLI YAYIM — XOŞ İZLƏMƏLƏR! • REKLAM VƏ ƏLAQƏ ÜÇÜN: 050 893 24 36 • "

DEFAULT_EPG = {
    "title": "ORXAN TV — Canlı Yayım",
    "desc": "24/7 fasiləsiz musiqi, meyxana, maraqlı videolar və canlı efir. Reklam və əlaqə: 050 893 24 36",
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

def is_youtube_url(url: str) -> bool:
    u = (url or "").lower()
    return ("youtube.com/" in u) or ("youtu.be/" in u)

def resolve_stream_url(url: str) -> str:
    """YouTube linkidirsə yt-dlp ilə real video axını linkini çıxarır"""
    if not is_youtube_url(url):
        return url
    try:
        res = subprocess.run(
            [
                "yt-dlp",
                "-f", "best[height<=480][ext=mp4]/best[height<=480]/best",
                "--no-playlist",
                "-g",
                url
            ],
            capture_output=True,
            text=True,
            timeout=25
        )
        lines = [line.strip() for line in res.stdout.splitlines() if line.strip().startswith("http")]
        if lines:
            return lines[0]
    except Exception:
        pass
    return ""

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
    save_epg(DEFAULT_EPG)
    return dict(DEFAULT_EPG)

def save_epg(epg_data: dict):
    with open(EPG_FILE, "w", encoding="utf-8") as f:
        json.dump(epg_data, f, ensure_ascii=False, indent=2)

CURRENT_EPG = load_epg()

def load_ticker() -> str:
    if os.path.exists(TICKER_FILE):
        try:
            with open(TICKER_FILE, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    save_ticker(DEFAULT_TICKER)
    return DEFAULT_TICKER

def save_ticker(text: str):
    clean = text.replace("\n", " ").replace("\r", " ").strip()
    with open(TICKER_FILE, "w", encoding="utf-8") as f:
        if clean:
            f.write(clean + "     •     ")
        else:
            f.write(" ")

CURRENT_TICKER = load_ticker()
save_ticker(CURRENT_TICKER)

def has_logo_image() -> bool:
    return os.path.exists(LOGO_IMAGE_FILE) and os.path.getsize(LOGO_IMAGE_FILE) > 0

def build_ffmpeg_video_args(width=854, height=480):
    use_logo = has_logo_image()
    use_ticker = bool(CURRENT_TICKER.strip())

    if use_logo:
        v_chain = f"[0:v]scale={width}:{height},format=yuv420p"
        if use_ticker:
            v_chain += (
                f",drawbox=x=0:y=ih-36:w=iw:h=36:color=black@0.75:t=fill,"
                f"drawtext=textfile={TICKER_FILE}:reload=1:fontcolor=white:fontsize=20:"
                f"y=h-27:x=w-mod(t*90\\,w+tw)"
            )
        v_chain += "[bg];"

        logo_chain = (
            "[1:v]crop=in_w:min(in_h\\,in_w*0.52),scale=135:-1,format=rgba,"
            "colorkey=black:0.18:0.12[lg];"
            "[bg][lg]overlay=W-w-8:6[outv]"
        )
        return (
            ["-i", LOGO_IMAGE_FILE],
            ["-filter_complex", v_chain + logo_chain, "-map", "[outv]", "-map", "0:a?"]
        )

    filters = [
        f"scale={width}:{height},format=yuv420p",
        "drawtext=text='OmTv':fontcolor=white:fontsize=24:box=1:boxcolor=black@0.55:boxborderw=8:x=w-tw-12:y=10"
    ]
    if use_ticker:
        filters.append(
            f"drawbox=x=0:y=ih-36:w=iw:h=36:color=black@0.75:t=fill,"
            f"drawtext=textfile={TICKER_FILE}:reload=1:fontcolor=white:fontsize=20:"
            f"y=h-27:x=w-mod(t*90\\,w+tw)"
        )
    return ([], ["-vf", ",".join(filters)])

def load_videos():
    if os.path.exists(PLAYLIST_FILE):
        try:
            with open(PLAYLIST_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
    save_videos(DEFAULT_VIDEOS)
    return list(DEFAULT_VIDEOS)

def save_videos(video_list):
    with open(PLAYLIST_FILE, "w", encoding="utf-8") as f:
        json.dump(video_list, f, ensure_ascii=False, indent=2)

VIDEOS = load_videos()

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"

clients = []
lock = threading.Lock()
cam_lock = threading.Lock()

state = {
    "mode": "AVTOMATIK 24/7 EFIR",
    "current_url": "",
    "override_url": None,
    "override_label": None,
    "camera_live": False,
    "cam_last_ping": 0.0,
    "process": None,
    "cam_process": None
}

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

def get_unique_viewers():
    with lock:
        snapshot = list(clients)
    unique = {}
    for c in snapshot:
        ip = c["ip"]
        if ip not in unique:
            unique[ip] = {
                "ip": ip,
                "device": c["device"],
                "raw_ua": c["raw_ua"]
            }
    return list(unique.values())

def broadcast_chunks(p):
    while True:
        chunk = p.stdout.read(32768)
        if not chunk:
            break
        with lock:
            for c in list(clients):
                q = c["queue"]
                q.append(chunk)
                if len(q) > 100:
                    q.popleft()

def play_single_video(url, display_label=None):
    state["current_url"] = display_label if display_label else url

    real_url = resolve_stream_url(url)
    if not real_url:
        state["current_url"] = f"⚠️ Açılmadı: {url}"
        time.sleep(2)
        return

    extra_inputs, filter_args = build_ffmpeg_video_args(854, 480)

    cmd = ["ffmpeg"]
    if str(real_url).startswith("http"):
        cmd.extend(["-user_agent", UA, "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])

    cmd.extend(["-re", "-i", real_url])
    cmd.extend(extra_inputs)
    cmd.extend(filter_args)
    cmd.extend([
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-g", "30",
        "-keyint_min", "30",
        "-sc_threshold", "0",
        "-b:v", "1200k",
        "-maxrate", "1200k",
        "-bufsize", "2400k",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-ac", "2",
        "-mpegts_flags", "+resend_headers",
        "-f", "mpegts",
        "pipe:1"
    ])

    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    state["process"] = p
    broadcast_chunks(p)
    p.wait()
    if state["process"] == p:
        state["process"] = None

def stop_camera_internal():
    with cam_lock:
        state["camera_live"] = False
        cp = state["cam_process"]
        state["cam_process"] = None
        if cp:
            try:
                if cp.stdin:
                    cp.stdin.close()
                cp.terminate()
            except Exception:
                pass

def broadcast_loop():
    idx = 0
    while True:
        if state["camera_live"]:
            if time.time() - state["cam_last_ping"] > 15:
                stop_camera_internal()
            else:
                time.sleep(0.2)
                continue

        if state["override_url"]:
            special_url = state["override_url"]
            special_label = state["override_label"]
            state["override_url"] = None
            state["override_label"] = None
            state["mode"] = "XUSUSI VIDEO YAYIMI"
            play_single_video(special_url, special_label)
            continue

        if not VIDEOS:
            state["mode"] = "SIYAHI BOSDUR (LINK ELAVE EDIN)"
            state["current_url"] = "-"
            time.sleep(1)
            continue

        if idx >= len(VIDEOS):
            idx = 0

        state["mode"] = f"AVTOMATIK 24/7 EFIR ({idx + 1}/{len(VIDEOS)})"
        url = VIDEOS[idx]
        play_single_video(url)

        if not state["override_url"] and not state["camera_live"] and VIDEOS:
            idx = (idx + 1) % len(VIDEOS)

@app.on_event("startup")
def start_broadcast():
    t = threading.Thread(target=broadcast_loop, daemon=True)
    t.start()

# --- EPG (XMLTV) YAYIM MELUMATI ENDPOINTI ---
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
    elif CURRENT_EPG.get("auto_video", True) and state["current_url"]:
        cur_name = state["current_url"].split("/")[-1] if "/" in state["current_url"] else state["current_url"]
        desc_text = f"{desc_text} | Efirdə: {cur_name} ({state['mode']})"

    safe_title = xml_escape(title_text)
    safe_desc = xml_escape(desc_text)

    programmes_xml = ""
    for h in range(-2, 24):
        p_start = hour_start + timedelta(hours=h)
        p_stop = p_start + timedelta(hours=1)
        start_str = p_start.strftime("%Y%m%d%H%M%S %z")
        stop_str = p_stop.strftime("%Y%m%d%H%M%S %z")
        programmes_xml += f"""  <programme start="{start_str}" stop="{stop_str}" channel="orxantv">
    <title lang="az">{safe_title}</title>
    <desc lang="az">{safe_desc}</desc>
  </programme>\n"""

    xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv generator-info-name="ORXAN TV EPG">
  <channel id="orxantv">
    <display-name lang="az">ORXAN TV</display-name>
    <display-name lang="az">OmTv</display-name>
  </channel>
{programmes_xml}</tv>"""

    return Response(content=xml_content, media_type="application/xml; charset=utf-8")

# --- LOQO SEKLI YUKLEME VE SILME API ---
@app.post("/api/upload_logo")
async def api_upload_logo(request: Request):
    try:
        with open(LOGO_IMAGE_FILE, "wb") as f:
            async for chunk in request.stream():
                if chunk:
                    f.write(chunk)
        if has_logo_image():
            if state["process"]:
                try:
                    state["process"].terminate()
                except Exception:
                    pass
            return {"ok": True}
        return {"ok": False, "error": "Şəkil boşdur"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@app.post("/api/delete_logo")
def api_delete_logo():
    if os.path.exists(LOGO_IMAGE_FILE):
        try:
            os.remove(LOGO_IMAGE_FILE)
        except Exception:
            pass
    if state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
    return {"ok": True}

# --- QALEREYADAN VIDEO YUKLEME VE YAYIMLAMA API ---
@app.post("/api/upload_play")
async def api_upload_play(request: Request):
    try:
        with open(GALLERY_TEMP_FILE, "wb") as f:
            async for chunk in request.stream():
                if chunk:
                    f.write(chunk)

        if os.path.exists(GALLERY_TEMP_FILE) and os.path.getsize(GALLERY_TEMP_FILE) > 0:
            stop_camera_internal()
            state["override_url"] = GALLERY_TEMP_FILE
            state["override_label"] = "📱 Telefon Qalereyasından Seçilən Video"
            if state["process"]:
                try:
                    state["process"].terminate()
                except Exception:
                    pass
            return {"ok": True}
        return {"ok": False, "error": "Fayl boşdur"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

# --- TELEFON KAMERASI API ---
@app.post("/api/cam_start")
def api_cam_start():
    stop_camera_internal()
    state["camera_live"] = True
    state["cam_last_ping"] = time.time()
    state["mode"] = "🔴 CANLI KAMERA YAYIMI (TELEFON)"
    state["current_url"] = "Telefon Kamerası (Canlı Efir)"

    if state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
    time.sleep(0.3)

    extra_inputs, filter_args = build_ffmpeg_video_args(640, 480)
    cmd = [
        "ffmpeg",
        "-fflags", "+genpts+discardcorrupt",
        "-i", "pipe:0"
    ]
    cmd.extend(extra_inputs)
    cmd.extend(filter_args)
    cmd.extend([
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-r", "24",
        "-g", "24",
        "-keyint_min", "24",
        "-sc_threshold", "0",
        "-b:v", "1000k",
        "-maxrate", "1000k",
        "-bufsize", "2000k",
        "-af", "aresample=async=1:first_pts=0",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-ac", "2",
        "-mpegts_flags", "+resend_headers",
        "-f", "mpegts",
        "pipe:1"
    ])

    cam_proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    state["cam_process"] = cam_proc
    threading.Thread(target=broadcast_chunks, args=(cam_proc,), daemon=True).start()
    return {"ok": True}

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

# --- REJISSOR PULTU (/admin) ---
@app.get("/admin", response_class=HTMLResponse)
def admin_panel():
    playlist_rows = ""
    for i, v in enumerate(VIDEOS):
        short_name = v.split("/")[-1] if "/" in v else v
        badge = "▶️ YT " if is_youtube_url(v) else ""
        playlist_rows += f"""
        <div class="list-item">
            <div class="list-info">
                <b>{i + 1}. {badge}{short_name}</b>
                <div class="list-url">{v}</div>
            </div>
            <div class="list-actions">
                <button type="button" class="btn-icon btn-play" onclick="playUrl('{v}')" title="İndi Efirə Ver">▶</button>
                <button type="button" class="btn-icon btn-del" onclick="deleteVideo({i})" title="Siyahıdan Sil">🗑</button>
            </div>
        </div>
        """

    if not playlist_rows:
        playlist_rows = "<p style='color:#94a3b8;'>Siyahıda heç bir video yoxdur. Aşağıdan yeni link əlavə edin.</p>"

    unique_now = get_unique_viewers()
    safe_ticker_html = CURRENT_TICKER.replace('"', '&quot;')
    safe_epg_title = CURRENT_EPG.get("title", "").replace('"', '&quot;')
    safe_epg_desc = CURRENT_EPG.get("desc", "").replace("<", "&lt;").replace(">", "&gt;")
    auto_chk = "checked" if CURRENT_EPG.get("auto_video", True) else ""
    logo_badge = "✅ Şəkil loqo aktivdir" if has_logo_image() else "ℹ️ Hazırda sadə yazı loqosu aktivdir (şəkil yükləyə bilərsiniz)"

    html = f"""
    <!DOCTYPE html>
    <html lang="az">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>OmTv - Efir İdarəetməsi</title>
        <style>
            body {{ font-family: Arial, sans-serif; background: #0f172a; color: #f8fafc; padding: 14px; max-width: 620px; margin: auto; }}
            .card {{ background: #1e293b; padding: 16px; border-radius: 12px; margin-bottom: 14px; border: 1px solid #334155; }}
            .live-badge {{ background: #ef4444; color: white; padding: 4px 10px; border-radius: 6px; font-weight: bold; font-size: 13px; }}
            .viewers {{ font-size: 25px; font-weight: bold; color: #38bdf8; margin: 8px 0; }}
            .device-box {{ background: #0f172a; padding: 10px; border-radius: 8px; border: 1px solid #334155; margin-top: 10px; }}
            .device-row {{ padding: 6px 0; border-bottom: 1px solid #1e293b; font-size: 13px; }}
            .device-row:last-child {{ border-bottom: none; }}
            .device-ua {{ font-size: 10px; color: #64748b; word-break: break-all; }}
            video {{ width: 100%; border-radius: 10px; background: #000; display: none; margin-top: 10px; border: 2px solid #ef4444; }}
            #cam_status, #upload_status, #logo_status {{ font-size: 13px; color: #4ade80; margin-top: 8px; font-weight: bold; }}
            input[type=text], input[type=file], textarea, select {{ width: 100%; padding: 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: white; box-sizing: border-box; margin-bottom: 10px; font-family: Arial, sans-serif; }}
            .btn-epg {{ width: 100%; padding: 13px; background: #10b981; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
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
        <h2>📺 OmTv — Efir İdarəetmə Pultu</h2>

        <div class="card">
            <span class="live-badge">● CANLI EFİR</span>
            <div class="viewers">👁 Real İzləyici: <span id="viewer_count">{len(unique_now)}</span> nəfər</div>
            <p><b>Rejim:</b> <span id="efir_mode">{state["mode"]}</span></p>
            <p style="word-break: break-all; font-size: 13px; color: #94a3b8;"><b>Hazırda gedir:</b> <span id="cur_url">{state["current_url"]}</span></p>

            <div class="device-box">
                <b style="font-size: 13px; color: #38bdf8;">📡 Hazırda Baxan Cihazlar:</b>
                <div id="devices_list" style="margin-top: 6px;">Yüklənir...</div>
            </div>
        </div>

        <!-- LINK YAYIMLAMA (YOUTUBE VE YA MP4) -->
        <div class="card">
            <h3>▶️ YouTube və ya Video Linki Yayımla (1 Dəfəlik)</h3>
            <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">YouTube video, YouTube Canlı Yayım və ya birbaşa .mp4 linki yapışdırın:</p>
            <input type="text" id="custom_url" placeholder="https://www.youtube.com/watch?v=... və ya https://youtu.be/...">
            <button type="button" class="btn-live" onclick="playCustomInput()">🚀 İNDİ EFİRƏ VER</button>
            <button type="button" class="btn-auto" onclick="backAuto()">🔄 Avtomatik 24/7 Siyahıya Qayıt</button>
        </div>

        <!-- EPG / YAYIM HAQQINDA MELUMAT -->
        <div class="card">
            <h3>📅 Veriliş Haqqında Məlumat (EPG)</h3>
            <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">IPTV pleyerdə videonun altında görünən veriliş adı və açıqlaması:</p>
            <input type="text" id="epg_title" value="{safe_epg_title}" placeholder="Verilişin adı (Məs: ORXAN TV — Musiqi Saatı)">
            <textarea id="epg_desc" rows="3" placeholder="Yayım və video haqqında ətraflı məlumat...">{safe_epg_desc}</textarea>
            <label style="display:flex; align-items:center; gap:8px; font-size:13px; margin-bottom:10px; cursor:pointer;">
                <input type="checkbox" id="epg_auto_video" {auto_chk} style="width:auto; margin:0;">
                Cari videonun adını da avtomatik açıqlamaya əlavə et
            </label>
            <button type="button" class="btn-epg" onclick="saveEpg()">💾 YAYIM MƏLUMATINI YENİLƏ</button>
        </div>

        <!-- SAG YUXARI KANAL LOQOSU (SEKIL) -->
        <div class="card">
            <h3>🖼️ Sağ Yuxarı Kanal Loqosu (OmTv Şəkli)</h3>
            <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">{logo_badge} — Qara fonu avtomatik silinib tam sağ yuxarı küncə yerləşdirilir:</p>
            <input type="file" id="logo_file" accept="image/*">
            <button type="button" class="btn-logo" onclick="uploadLogo()">📤 LOQO ŞƏKLİNİ YÜKLƏ VƏ EFİRƏ VER</button>
            <button type="button" class="btn-logo-del" onclick="deleteLogo()">🗑 Şəkil Loqonu Sil (Yazıya Qayıt)</button>
            <div id="logo_status"></div>
        </div>

        <!-- 24/7 ASAGIDA QACAN YAZI (TICKER) -->
        <div class="card">
            <h3>📢 Ekranın Aşağısında Gedən Yazı (24/7)</h3>
            <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">Videodan asılı olmayaraq ekranın altında dayanmadan axır:</p>
            <input type="text" id="ticker_input" value="{safe_ticker_html}" placeholder="Məsələn: OmTv CANLI YAYIM — XOŞ İZLƏMƏLƏR!">
            <button type="button" class="btn-ticker" onclick="saveTicker()">💾 AŞAĞI YAZINI YENİLƏ</button>
        </div>

        <!-- QALEREYADAN VIDEO SECIB YAYIMLAMA -->
        <div class="card">
            <h3>📱 Telefonun Qalereyasından Video Yayımla</h3>
            <p style="font-size: 12px; color: #cbd5e1; margin-top: 0;">Qalereyadan video seçin, yüklənən kimi dərhal canlı efirə veriləcək:</p>
            <input type="file" id="gallery_file" accept="video/*">
            <button type="button" id="btnUploadPlay" class="btn-gallery" onclick="uploadAndPlayGallery()">📤 YÜKLƏ VƏ İNDİ EFİRƏ VER</button>
            <div class="progress-wrap" id="progWrap"><div class="progress-bar" id="progBar"></div></div>
            <div id="upload_status"></div>
        </div>

        <!-- TELEFON KAMERASI ILƏ CANLI YAYIM -->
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

        <!-- 24/7 SIYAHI IDAREETMESI -->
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

            function saveEpg() {{
                const title = document.getElementById('epg_title').value;
                const desc = document.getElementById('epg_desc').value;
                const auto_video = document.getElementById('epg_auto_video').checked;
                sendJson('/api/epg', {{ title: title, desc: desc, auto_video: auto_video }});
            }}

            async function uploadLogo() {{
                const fileInput = document.getElementById('logo_file');
                const file = fileInput.files[0];
                if (!file) return alert('Zəhmət olmasa qalereyadan OmTv loqo şəklini seçin!');
                const statusEl = document.getElementById('logo_status');
                statusEl.style.color = '#38bdf8';
                statusEl.innerText = 'Loqo yüklənir...';

                const res = await fetch('/api/upload_logo', {{ method: 'POST', body: file }});
                const data = await res.json();
                if (data.ok) {{
                    alert('✅ OmTv loqosu efirə yerləşdirildi!');
                    window.location.reload();
                }} else {{
                    statusEl.style.color = '#f87171';
                    statusEl.innerText = 'Xəta: ' + data.error;
                }}
            }}

            function deleteLogo() {{
                sendJson('/api/delete_logo', {{}});
            }}

            function saveTicker() {{
                const t = document.getElementById('ticker_input').value;
                sendJson('/api/ticker', {{ text: t }});
            }}

            function playUrl(u) {{
                sendJson('/api/play', {{ video_url: u }});
            }}

            function playCustomInput() {{
                const u = document.getElementById('custom_url').value.trim();
                if (!u) return alert('Link daxil edin!');
                playUrl(u);
            }}

            function backAuto() {{
                sendJson('/api/auto', {{}});
            }}

            function addVideo() {{
                const u = document.getElementById('new_video_url').value.trim();
                if (!u) return alert('Link daxil edin!');
                sendJson('/api/add_video', {{ new_url: u }});
            }}

            function deleteVideo(idx) {{
                if (confirm('Bu videonu 24/7 siyahıdan silmək istəyirsiniz?')) {{
                    sendJson('/api/delete_video', {{ index: idx }});
                }}
            }}

            function uploadAndPlayGallery() {{
                const fileInput = document.getElementById('gallery_file');
                const file = fileInput.files[0];
                if (!file) return alert('Zəhmət olmasa əvvəlcə qalereyadan video seçin!');

                const statusEl = document.getElementById('upload_status');
                const progWrap = document.getElementById('progWrap');
                const progBar = document.getElementById('progBar');
                const btn = document.getElementById('btnUploadPlay');

                btn.disabled = true;
                progWrap.style.display = 'block';
                progBar.style.width = '0%';
                statusEl.style.color = '#38bdf8';
                statusEl.innerText = 'Video serverə yüklənir: 0%';

                const xhr = new XMLHttpRequest();
                xhr.open('POST', '/api/upload_play', true);

                xhr.upload.onprogress = function(e) {{
                    if (e.lengthComputable) {{
                        const pct = Math.round((e.loaded / e.total) * 100);
                        progBar.style.width = pct + '%';
                        statusEl.innerText = 'Video serverə yüklənir: ' + pct + '%';
                    }}
                }};

                xhr.onload = function() {{
                    btn.disabled = false;
                    try {{
                        const res = JSON.parse(xhr.responseText);
                        if (res.ok) {{
                            statusEl.style.color = '#4ade80';
                            statusEl.innerText = '✅ Yükləndi! Video dərhal efirə verildi!';
                            fileInput.value = '';
                            updateStats();
                        }} else {{
                            statusEl.style.color = '#f87171';
                            statusEl.innerText = 'Xəta: ' + (res.error || 'Yüklənmədi');
                        }}
                    }} catch (err) {{
                        statusEl.style.color = '#f87171';
                        statusEl.innerText = 'Server cavab vermədi (fayl çox böyük ola bilər).';
                    }}
                }};

                xhr.onerror = function() {{
                    btn.disabled = false;
                    statusEl.style.color = '#f87171';
                    statusEl.innerText = 'İnternet bağlantısı xətası!';
                }};

                xhr.send(file);
            }}

            let mediaRecorder = null;
            let localStream = null;
            let isStreaming = false;
            let chunkQueue = [];
            let isUploading = false;
            let sentCount = 0;

            async function processUploadQueue() {{
                if (isUploading || chunkQueue.length === 0 || !isStreaming) return;
                isUploading = true;
                const blob = chunkQueue.shift();
                try {{
                    const res = await fetch('/api/cam_chunk', {{
                        method: 'POST',
                        body: blob
                    }});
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
                        video: {{ facingMode: facing, width: {{ ideal: 640 }}, height: {{ ideal: 480 }} }},
                        audio: true
                    }});

                    const videoEl = document.getElementById('preview');
                    videoEl.srcObject = localStream;
                    videoEl.style.display = 'block';

                    await fetch('/api/cam_start', {{ method: 'POST' }});

                    isStreaming = true;
                    sentCount = 0;
                    chunkQueue = [];

                    let options = {{ mimeType: 'video/webm;codecs=vp8,opus' }};
                    if (!MediaRecorder.isTypeSupported(options.mimeType)) {{
                        options = {{ mimeType: 'video/webm' }};
                    }}
                    if (!MediaRecorder.isTypeSupported(options.mimeType)) {{
                        options = {{}};
                    }}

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
                isStreaming = false;
                chunkQueue = [];
                if (mediaRecorder && mediaRecorder.state !== 'inactive') {{
                    mediaRecorder.stop();
                }}
                if (localStream) {{
                    localStream.getTracks().forEach(track => track.stop());
                }}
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

                    const devBox = document.getElementById('devices_list');
                    if (!data.cihazlar || data.cihazlar.length === 0) {{
                        devBox.innerHTML = "<span style='color:#64748b; font-size:12px;'>Hazırda heç kim izləmir</span>";
                    }} else {{
                        devBox.innerHTML = data.cihazlar.map((c, idx) =>
                            `<div class="device-row">
                                <b>${{idx + 1}}. ${{c.device}}</b> <span style="color:#94a3b8;">(${{c.ip}})</span>
                                <div class="device-ua">${{c.raw_ua}}</div>
                            </div>`
                        ).join('');
                    }}
                }} catch (e) {{}}
            }}

            updateStats();
            setInterval(updateStats, 3000);
        </script>
    </body>
    </html>
    """
    return html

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
    if was_empty != is_now_empty and state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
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
    idx = int(data.get("index", -1))
    if 0 <= idx < len(VIDEOS):
        removed = VIDEOS.pop(idx)
        save_videos(VIDEOS)
        if state["current_url"] == removed and state["process"]:
            try:
                state["process"].terminate()
            except Exception:
                pass
    return {"ok": True}

@app.post("/api/play")
def api_play(data: dict = Body(...)):
    u = str(data.get("video_url", "")).strip()
    if u:
        stop_camera_internal()
        state["override_url"] = u
        state["override_label"] = None
        if state["process"]:
            try:
                state["process"].terminate()
            except Exception:
                pass
    return {"ok": True}

@app.post("/api/auto")
def api_auto():
    stop_camera_internal()
    state["override_url"] = None
    state["override_label"] = None
    if state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
    return {"ok": True}

@app.get("/stats")
def stats():
    unique_viewers = get_unique_viewers()
    return {
        "status": "ORXAN TV CANLI",
        "izleyici_sayi": len(unique_viewers),
        "cihazlar": unique_viewers,
        "rejim": state["mode"],
        "hazirda_gedir": state["current_url"]
    }

@app.get("/")
def home():
    return stats()

def client_stream(client_obj):
    q = client_obj["queue"]
    with lock:
        clients.append(client_obj)
    try:
        while True:
            if q:
                yield q.popleft()
            else:
                time.sleep(0.01)
    finally:
        with lock:
            if client_obj in clients:
                clients.remove(client_obj)

@app.get("/orxantv")
def tv(request: Request):
    forwarded = request.headers.get("x-forwarded-for")
    client_ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "Naməlum IP")
    raw_ua = request.headers.get("user-agent", "")

    client_obj = {
        "queue": deque(),
        "ip": client_ip,
        "device": parse_device_info(raw_ua),
        "raw_ua": raw_ua
    }

    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    return StreamingResponse(client_stream(client_obj), media_type="video/mp2t", headers=headers)
