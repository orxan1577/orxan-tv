import os
import json
import time
import asyncio
import threading
import subprocess
from collections import deque
from fastapi import FastAPI, Body, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse, HTMLResponse

app = FastAPI()

PLAYLIST_FILE = "videos.json"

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
    if state["process"] == p:
        state["process"] = None

def broadcast_loop():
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

def write_to_ffmpeg(proc, data: bytes):
    if proc and proc.stdin and proc.poll() is None:
        proc.stdin.write(data)
        proc.stdin.flush()

# --- TELEFON KAMERASINDAN CANLI YAYIM WEBSOCKET ---
@app.websocket("/ws_camera")
async def camera_websocket(websocket: WebSocket):
    await websocket.accept()
    state["camera_live"] = True
    state["mode"] = "🔴 CANLI KAMERA YAYIMI (TELEFON)"
    state["current_url"] = "Telefon Kamerası (Canlı Efir)"

    old_proc = state["process"]
    if old_proc:
        try:
            old_proc.terminate()
        except Exception:
            pass
    await asyncio.sleep(0.4)

    cam_proc = subprocess.Popen(
        [
            "ffmpeg",
            "-fflags", "+genpts+discardcorrupt",
            "-analyzeduration", "500000",
            "-probesize", "500000",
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
            "-af", "aresample=async=1",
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
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if "bytes" in msg and msg["bytes"]:
                await asyncio.to_thread(write_to_ffmpeg, cam_proc, msg["bytes"])
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        try:
            if cam_proc.stdin:
                cam_proc.stdin.close()
            cam_proc.terminate()
        except Exception:
            pass
        if state["process"] == cam_proc:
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
                <button type="button" class="btn-icon btn-play" onclick="playUrl('{v}')" title="İndi Efirə Ver">▶</button>
                <button type="button" class="btn-icon btn-del" onclick="deleteVideo({i})" title="Siyahıdan Sil">🗑</button>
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
            .list-url {{ font-size: 11px; color: #94a3b8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 310px; }}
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

        <div class="card">
            <h3>📹 Telefon Kamerası ilə Canlı Yayım</h3>
            <select id="cam_facing">
                <option value="environment">Arxa Kamera (Əsas)</option>
                <option value="user">Ön Kamera (Selfie)</option>
            </select>
            <button type="button" id="btnStartCam" class="btn-cam-start" onclick="startCameraLive()">🔴 KAMERANI AÇ VƏ CANLI YAYIMLA</button>
            <button type="button" id="btnStopCam" class="btn-cam-stop" onclick="stopCameraLive()">⏹ CANLI YAYIMI BİTİR</button>
            <video id="preview" autoplay muted playsinline></video>
        </div>

        <div class="card">
            <h3>⚡ Təcili Video Yayımla (1 Dəfəlik)</h3>
            <input type="text" id="custom_url" placeholder="https://files.catbox.moe/xxxxxx.mp4">
            <button type="button" class="btn-live" onclick="playCustomInput()">🚀 İNDİ EFİRƏ VER</button>
            <button type="button" class="btn-auto" onclick="backAuto()">🔄 Avtomatik 24/7 Siyahıya Qayıt</button>
        </div>

        <div class="card">
            <h3>➕ 24/7 Siyahıya Yeni Link Əlavə Et</h3>
            <input type="text" id="new_video_url" placeholder="https://files.catbox.moe/yeni_video.mp4">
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

            let mediaRecorder = null;
            let localStream = null;
            let ws = null;
            let pingTimer = null;

            async function startCameraLive() {{
                try {{
                    const facing = document.getElementById('cam_facing').value;
                    localStream = await navigator.mediaDevices.getUserMedia({{
                        video: {{ facingMode: facing, width: {{ ideal: 640 }}, height: {{ ideal: 480 }} }},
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
                        if (!MediaRecorder.isTypeSupported(options.mimeType)) {{
                            options = {{}};
                        }}
                        mediaRecorder = new MediaRecorder(localStream, options);
                        mediaRecorder.ondataavailable = (e) => {{
                            if (e.data && e.data.size > 0 && ws && ws.readyState === WebSocket.OPEN) {{
                                ws.send(e.data);
                            }}
                        }};
                        mediaRecorder.start(500);

                        pingTimer = setInterval(() => {{
                            if (ws && ws.readyState === WebSocket.OPEN) {{
                                ws.send("ping");
                            }}
                        }}, 10000);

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
                if (pingTimer) {{
                    clearInterval(pingTimer);
                    pingTimer = null;
                }}
                if (mediaRecorder && mediaRecorder.state !== 'inactive') {{
                    mediaRecorder.stop();
                }}
                if (localStream) {{
                    localStream.getTracks().forEach(track => track.stop());
                }}
                if (ws) {{
                    ws.close();
                    ws = null;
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
        state["override_url"] = u
        if state["process"]:
            try:
                state["process"].terminate()
            except Exception:
                pass
    return {"ok": True}

@app.post("/api/auto")
def api_auto():
    state["override_url"] = None
    if state["process"]:
        try:
            state["process"].terminate()
        except Exception:
            pass
    return {"ok": True}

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
