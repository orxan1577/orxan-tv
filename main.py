import os
import json
import time
import threading
import subprocess
from collections import deque
from fastapi import FastAPI, Form, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse, HTMLResponse

app = FastAPI()

PLAYLIST_FILE = "videos.json"

# Ilkin 12 video (server ilk defe acilanda bu siyahidan baslayir)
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

state = {
    "mode": "AVTOMATIK 24/7 EFIR",
    "current_url": "",
    "override_url": None,
    "camera_live": False,
    "process": None
}

def broadcast_chunks(p):
    """FFmpeg-den cixan goruntunu butun izleyicilere paylayir"""
    while True:
        chunk = p.stdout.read(32768)
        if not chunk:
            break
        with lock:
            for q in list(clients):
                q.append(chunk)
                if len(q) > 100:
                    q.popleft()

def play_single_video(url):
    """Tek bir video linkini canli yayimlayir"""
    state["current_url"] = url
    p = subprocess.Popen(
        [
            "ffmpeg",
            "-user_agent", UA,
            "-re",
            "-i", url,
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-tune", "zerolatency",
            "-g", "30",
            "-keyint_min", "30",
            "-sc_threshold", "0",
            "-b:v", "1200k",
            "-maxrate", "1200k",
            "-bufsize", "2400k",
            "-s", "854x480",
            "-c:a", "aac",
            "-b:a", "128k",
            "-ar", "44100",
            "-ac", "2",
            "-mpegts_flags", "+resend_headers",
            "-f", "mpegts",
            "pipe:1"
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL
    )
    state["process"] = p
    broadcast_chunks(p)
    p.wait()
    state["process"] = None

def broadcast_loop():
    """24/7 Efir Idareetme Dongusu"""
    idx = 0
    while True:
        if state["camera_live"]:
            time.sleep(0.2)
            continue

        if state["override_url"]:
            special_url = state["override_url"]
            state["override_url"] = None
            state["mode"] = "XUSUSI VIDEO YAYIMI"
            play_single_video(special_url)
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

# --- TELEFON KAMERASINDAN CANLI YAYIM WEBSOCKET ---
@app.websocket("/ws_camera")
async def camera_websocket(websocket: WebSocket):
    await websocket.accept()
    state["camera_live"] = True
    state["mode"] = "🔴 CANLI KAMERA YAYIMI (TELEFON)"
    state["current_url"] = "Telefon Kamerası (Canlı Efir)"

    if state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
    time.sleep(0.3)

    cam_proc = subprocess.Popen(
        [
            "ffmpeg",
            "-i", "pipe:0",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-tune", "zerolatency",
            "-g", "30",
            "-keyint_min", "30",
            "-sc_threshold", "0",
            "-b:v", "1200k",
            "-maxrate", "1200k",
            "-bufsize", "2400k",
            "-s", "854x480",
            "-c:a", "aac",
            "-b:a", "128k",
            "-ar", "44100",
            "-ac", "2",
            "-mpegts_flags", "+resend_headers",
            "-f", "mpegts",
            "pipe:1"
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL
    )
    state["process"] = cam_proc

    out_thread = threading.Thread(target=broadcast_chunks, args=(cam_proc,), daemon=True)
    out_thread.start()

    try:
        while True:
            data = await websocket.receive_bytes()
            if cam_proc.stdin:
                cam_proc.stdin.write(data)
                cam_proc.stdin.flush()
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        try:
            if cam_proc.stdin:
                cam_proc.stdin.close()
            cam_proc.terminate()
        except Exception:
            pass
        state["process"] = None
        state["camera_live"] = False

# --- REJISSOR PULTU (/admin) ---
@app.get("/admin", response_class=HTMLResponse)
def admin_panel():
    playlist_rows = ""
    for i, v in enumerate(VIDEOS):
        short_name = v.split("/")[-1] if "/" in v else v
        playlist_rows += f"""
        <div class="list-item">
            <div class="list-info">
                <b>{i + 1}. {short_name}</b>
                <div class="list-url">{v}</div>
            </div>
            <div class="list-actions">
                <form method="post" action="/play" style="margin:0;">
                    <input type="hidden" name="video_url" value="{v}">
                    <button type="submit" class="btn-icon btn-play" title="İndi Efirə Ver">▶</button>
                </form>
                <form method="post" action="/delete_video" style="margin:0;" onsubmit="return confirm('Bu videonu 24/7 siyahıdan silmək istəyirsiniz?');">
                    <input type="hidden" name="index" value="{i}">
                    <button type="submit" class="btn-icon btn-del" title="Siyahıdan Sil">🗑</button>
                </form>
            </div>
        </div>
        """

    if not playlist_rows:
        playlist_rows = "<p style='color:#94a3b8;'>Siyahıda heç bir video yoxdur. Aşağıdan yeni link əlavə edin.</p>"

    html = f"""
    <!DOCTYPE html>
    <html lang="az">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>ORXAN TV - Efir İdarəetməsi</title>
        <style>
            body {{ font-family: Arial, sans-serif; background: #0f172a; color: #f8fafc; padding: 14px; max-width: 620px; margin: auto; }}
            .card {{ background: #1e293b; padding: 16px; border-radius: 12px; margin-bottom: 14px; border: 1px solid #334155; }}
            .live-badge {{ background: #ef4444; color: white; padding: 4px 10px; border-radius: 6px; font-weight: bold; font-size: 13px; }}
            .viewers {{ font-size: 25px; font-weight: bold; color: #38bdf8; margin: 8px 0; }}
            video {{ width: 100%; border-radius: 10px; background: #000; display: none; margin-top: 10px; border: 2px solid #ef4444; }}
            input[type=text], select {{ width: 100%; padding: 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: white; box-sizing: border-box; margin-bottom: 10px; }}
            .btn-cam-start {{ width: 100%; padding: 13px; background: #ef4444; color: white; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
            .btn-cam-stop {{ width: 100%; padding: 13px; background: #64748b; color: white; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; display: none; margin-top: 8px; }}
            .btn-live {{ width: 100%; padding: 13px; background: #22c55e; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
            .btn-add {{ width: 100%; padding: 13px; background: #38bdf8; color: black; font-weight: bold; font-size: 15px; border: none; border-radius: 8px; cursor: pointer; }}
            .btn-auto {{ width: 100%; padding: 11px; background: #f59e0b; color: black; font-weight: bold; border: none; border-radius: 8px; cursor: pointer; margin-top: 8px; }}
            .list-item {{ display: flex; justify-content: space-between; align-items: center; background: #0f172a; padding: 10px 12px; border-radius: 8px; margin-bottom: 8px; border: 1px solid #334155; gap: 10px; }}
            .list-info {{ overflow: hidden; }}
            .list-url {{ font-size: 11px; color: #94a3b8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 340px; }}
            .list-actions {{ display: flex; gap: 6px; flex-shrink: 0; }}
            .btn-icon {{ padding: 8px 12px; border: none; border-radius: 6px; font-weight: bold; cursor: pointer; font-size: 14px; }}
            .btn-play {{ background: #22c55e; color: black; }}
            .btn-del {{ background: #ef4444; color: white; }}
        </style>
    </head>
    <body>
        <h2>📺 ORXAN TV — Efir İdarəetmə Pultu</h2>

        <div class="card">
            <span class="live-badge">● CANLI EFİR</span>
            <div class="viewers">👁 Canlı İzləyici: <span id="viewer_count">{len(clients)}</span> nəfər</div>
            <p><b>Rejim:</b> <span id="efir_mode">{state["mode"]}</span></p>
            <p style="word-break: break-all; font-size: 13px; color: #94a3b8;"><b>Hazırda gedir:</b> <span id="cur_url">{state["current_url"]}</span></p>
        </div>

        <!-- TELEFON KAMERASI -->
        <div class="card">
            <h3>📹 Telefon Kamerası ilə Canlı Yayım</h3>
            <select id="cam_facing">
                <option value="environment">Arxa Kamera (Əsas)</option>
                <option value="user">Ön Kamera (Selfie)</option>
            </select>
            <button id="btnStartCam" class="btn-cam-start" onclick="startCameraLive()">🔴 KAMERANI AÇ VƏ CANLI YAYIMLA</button>
            <button id="btnStopCam" class="btn-cam-stop" onclick="stopCameraLive()">⏹ CANLI YAYIMI BİTİR</button>
            <video id="preview" autoplay muted playsinline></video>
        </div>

        <!-- BIRDEFELIK TECILI VIDEO -->
        <div class="card">
            <h3>⚡ Təcili Video Yayımla (1 Dəfəlik)</h3>
            <form method="post" action="/play">
                <input type="text" name="video_url" placeholder="https://files.catbox.moe/xxxxxx.mp4" required>
                <button type="submit" class="btn-live">🚀 İNDİ EFİRƏ VER</button>
            </form>
            <form method="post" action="/auto">
                <button type="submit" class="btn-auto">🔄 Avtomatik 24/7 Siyahıya Qayıt</button>
            </form>
        </div>

        <!-- 24/7 SIYAHINI IDARE ET (ELAVE ET / SIL) -->
        <div class="card">
            <h3>➕ 24/7 Siyahıya Yeni Link Əlavə Et</h3>
            <form method="post" action="/add_video">
                <input type="text" name="new_url" placeholder="https://files.catbox.moe/yeni_video.mp4" required>
                <button type="submit" class="btn-add">➕ SİYAHIYA ƏLAVƏ ET</button>
            </form>

            <h3 style="margin-top: 18px;">📋 24/7 Efir Siyahısı ({len(VIDEOS)} video)</h3>
            {playlist_rows}
        </div>

        <script>
            let mediaRecorder = null;
            let localStream = null;
            let ws = null;

            async function startCameraLive() {{
                try {{
                    const facing = document.getElementById('cam_facing').value;
                    localStream = await navigator.mediaDevices.getUserMedia({{
                        video: {{ facingMode: facing, width: {{ ideal: 854 }}, height: {{ ideal: 480 }} }},
                        audio: true
                    }});

                    const videoEl = document.getElementById('preview');
                    videoEl.srcObject = localStream;
                    videoEl.style.display = 'block';

                    const proto = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
                    ws = new WebSocket(proto + window.location.host + '/ws_camera');

                    ws.onopen = () => {{
                        let options = {{ mimeType: 'video/webm;codecs=vp8,opus' }};
                        if (!MediaRecorder.isTypeSupported(options.mimeType)) {{
                            options = {{ mimeType: 'video/webm' }};
                        }}
                        mediaRecorder = new MediaRecorder(localStream, options);
                        mediaRecorder.ondataavailable = (e) => {{
                            if (e.data && e.data.size > 0 && ws.readyState === WebSocket.OPEN) {{
                                ws.send(e.data);
                            }}
                        }};
                        mediaRecorder.start(500);

                        document.getElementById('btnStartCam').style.display = 'none';
                        document.getElementById('btnStopCam').style.display = 'block';
                    }};

                    ws.onclose = () => {{
                        stopCameraLive();
                    }};
                }} catch (err) {{
                    alert("Kameraya icazə verilmədi və ya xəta baş verdi: " + err.message);
                }}
            }}

            function stopCameraLive() {{
                if (mediaRecorder && mediaRecorder.state !== 'inactive') {{
                    mediaRecorder.stop();
                }}
                if (localStream) {{
                    localStream.getTracks().forEach(track => track.stop());
                }}
                if (ws) {{
                    ws.close();
                }}
                document.getElementById('preview').style.display = 'none';
                document.getElementById('btnStartCam').style.display = 'block';
                document.getElementById('btnStopCam').style.display = 'none';
            }}

            setInterval(async () => {{
                try {{
                    let res = await fetch('/stats');
                    let data = await res.json();
                    document.getElementById('viewer_count').innerText = data.izleyici_sayi;
                    document.getElementById('efir_mode').innerText = data.rejim;
                    document.getElementById('cur_url').innerText = data.hazirda_gedir;
                }} catch (e) {{}}
            }}, 3000);
        </script>
    </body>
    </html>
    """
    return html

@app.post("/add_video", response_class=HTMLResponse)
def add_video(new_url: str = Form(...)):
    clean_url = new_url.strip()
    if clean_url and clean_url not in VIDEOS:
        VIDEOS.append(clean_url)
        save_videos(VIDEOS)
    return '<script>window.location.href = "/admin";</script>'

@app.post("/delete_video", response_class=HTMLResponse)
def delete_video(index: int = Form(...)):
    if 0 <= index < len(VIDEOS):
        removed = VIDEOS.pop(index)
        save_videos(VIDEOS)
        # Eger silinen video hazirda efirde gedirdise, derhal dayandirib novbetine kecir
        if state["current_url"] == removed and state["process"]:
            try:
                state["process"].terminate()
            except Exception:
                pass
    return '<script>window.location.href = "/admin";</script>'

@app.post("/play", response_class=HTMLResponse)
def play_custom(video_url: str = Form(...)):
    state["override_url"] = video_url.strip()
    if state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
    return '<script>window.location.href = "/admin";</script>'

@app.post("/auto", response_class=HTMLResponse)
def back_to_auto():
    state["override_url"] = None
    if state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
    return '<script>window.location.href = "/admin";</script>'

@app.get("/stats")
def stats():
    return {
        "status": "ORXAN TV CANLI",
        "izleyici_sayi": len(clients),
        "rejim": state["mode"],
        "hazirda_gedir": state["current_url"]
    }

@app.get("/")
def home():
    return stats()

def client_stream():
    q = deque()
    with lock:
        clients.append(q)
    try:
        while True:
            if q:
                yield q.popleft()
            else:
                time.sleep(0.01)
    finally:
        with lock:
            if q in clients:
                clients.remove(q)

@app.get("/orxantv")
def tv():
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    return StreamingResponse(client_stream(), media_type="video/mp2t", headers=headers)
