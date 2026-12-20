"""
Dashboard for the DJGreen Event Uploader  ->  http://localhost:8765 (or the next free port)

Started by run_with_truststore.py. It reads the text the uploader prints (which also goes to the GUI's Status Output)
to show the current upload and a history, and looks at the recordings folder for the clips that are waiting.
Nothing here changes how the uploader works. Binds to this PC only.
"""
import collections
import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.join(os.path.expanduser("~"), ".ytuploader")
FORM_VALUES = os.path.join(HOME, "yt_form_values.json")
TOKEN_FILE = os.path.join(HOME, "yt-oauth2-youtube.json")
HISTORY_FILE = os.path.join(HOME, "dashboard_history.json")
VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".flv", ".ts", ".m4v", ".webm", ".wmv")
# Files whose names start with one of these are recordings OBS has not renamed yet (e.g. "2026-10-25 02-44-34.mp4"),
# so the dashboard raises no warnings for them (no sound).
IGNORE_PREFIXES = ("2026",)
SILENT_DB = -60        # a mean volume below this counts as no sound (same threshold as FRUIT's dashboard)
PORT = 8765
# Off by default: the dashboard is then only reachable from this PC. Set FRC_DASHBOARD_LAN=1 (see Start Uploader.bat)
# to let other computers on the same network open it too. It is read-only, but has no password.
LAN = os.environ.get("FRC_DASHBOARD_LAN", "").strip().lower() in ("1", "true", "yes", "on")
BIND = "0.0.0.0" if LAN else "127.0.0.1"

lock = threading.Lock()
started = time.time()
console = collections.deque(maxlen=250)
errors = collections.deque(maxlen=30)
history = []           # finished uploads, newest last
current = None         # the upload in progress
last_failure = None    # the most recent failed upload (cleared by the next successful one)
buffer = ""
online = {"ok": None, "checked": 0.0}
sizes = {}             # video path -> (time, size) to tell if it is still being written
account = {"name": None, "handle": None, "id": None, "error": None}   # the YouTube channel the saved sign-in belongs to


def now_s():
    return time.strftime("%H:%M:%S")


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    try:
        os.makedirs(HOME, exist_ok=True)
        with open(path, "w") as f:
            json.dump(data, f)
    except OSError:
        pass


queue_state = {"items": [], "enabled": True}   # what the uploader window has queued (it tells us through set_queue)


def set_queue(items, enabled=True):
    """Called by the uploader whenever its upload queue (or the Uploads Enabled switch) changes.
    items: [{"video": file name, "thumb": file name or "", "title": YouTube title}, ...] in upload order."""
    queue_state["items"] = list(items)
    queue_state["enabled"] = bool(enabled)


# ---------------- reading what the uploader prints ----------------
def feed(text):
    """Called with every piece of text the uploader prints."""
    global buffer
    with lock:
        buffer += text.replace("\r", "\n")
        *lines, buffer = buffer.split("\n")
        for line in lines:
            if line.strip():
                handle_line(line.strip())


def backup_label(event_name):
    """The last two words of the event name, made safe for a file name: letters and digits only, words joined by
    underscores ("Qualifier #2" -> "Qualifier_2"). Returns "" if nothing usable is left."""
    words = [re.sub(r"[^A-Za-z0-9]", "", w) for w in str(event_name or "").split()]
    return "_".join([w for w in words if w][-2:])


def _backup_current_history(label=""):
    """Rename the history file to dashboard_history_backup_[<label>_]<date>_<time>.json; returns the new path (None
    if there was nothing to keep)."""
    if not os.path.isfile(HISTORY_FILE):
        return None
    label = re.sub(r"[^A-Za-z0-9_]", "", label or "")
    name = "dashboard_history_backup_" + (label + "_" if label else "") + time.strftime("%Y-%m-%d_%H-%M-%S")
    base = os.path.join(HOME, name)
    path, n = base + ".json", 1
    while os.path.exists(path):
        n += 1
        path = f"{base}_{n}.json"
    os.replace(HISTORY_FILE, path)
    return path


def clear_history(event_name=""):
    """Start the dashboard's history over: the old file is kept as a backup and a blank one is made.
    Returns the backup's path (None if there was no history file)."""
    global last_failure
    with lock:
        backup = _backup_current_history(backup_label(event_name))
        history.clear()
        last_failure = None   # an old event's failure alert shouldn't greet the next event
        save_json(HISTORY_FILE, [])
    return backup


def restore_history(path):
    """Replace the history with a backed up history file (the current history is backed up first).
    Returns (number of uploads, backup path of the history that was replaced). Raises ValueError for a bad file."""
    global last_failure
    data = load_json(path, None)
    if not isinstance(data, list) or not all(isinstance(h, dict) and "file" in h for h in data):
        raise ValueError("That doesn't look like an upload history file.")
    with lock:
        backup = _backup_current_history()
        history[:] = data
        last_failure = None
        save_json(HISTORY_FILE, data[-200:])
    return len(data), backup


def finish(ok, message=""):
    global current, last_failure
    if current is None:
        return
    last_failure = None if ok else {"file": current["file"], "message": message, "video_id": current.get("video_id")}
    current.update(ok=ok, message=message, ended=now_s(), progress=1.0 if ok else current.get("progress", 0))
    history.append(current)
    save_json(HISTORY_FILE, history[-200:])
    current = None


def handle_line(line):
    global current, last_failure
    console.append(f"{now_s()}  {line}")
    m = re.match(r"Found (.+) to upload", line)
    if m:
        if current:
            finish(False, "interrupted")
        name = os.path.basename(m.group(1))
        dur, db = clip_media(folders()["where"], name)
        current = {"file": name, "dur": dur, "db": db, "title": "", "progress": 0.0, "started": now_s(),
                   "video_id": None, "thumb": None, "thumb_file": None, "moved": False, "steps": ["found file"]}
        return
    if current is not None:
        if line.startswith("Thumbnail file is "):
            name = line[len("Thumbnail file is "):]
            current["thumb_file"] = None if name == "(none)" else name
        elif line.startswith("YouTube title is "):
            current["title"] = line[len("YouTube title is "):]
        elif (m := re.match(r"([\d.]+)% uploaded", line)):
            current["progress"] = float(m.group(1)) / 100
        elif (m := re.search(r"watch\?v=([\w-]+)", line)) and line.startswith("Video link"):
            current["video_id"] = m.group(1)
            current["steps"].append("uploaded")
        elif line.startswith("Thumbnail added"):
            current["thumb"] = True
            current["steps"].append("thumbnail set")
        elif line.startswith("No thumbnail selected"):
            current["thumb"] = False
        elif line.startswith("Added to playlist"):
            current["steps"].append("added to playlist")
        elif line.startswith("Moving file"):
            current["moved"] = True
        elif line.startswith("DONE UPLOADING"):
            finish(True)
            return
        elif line.startswith(("Failed to Upload", "Title cannot exceed", "Upload failed:", "An HTTP error")):
            finish(False, line)
            return
    elif line.startswith("Upload failed:"):   # failed before a file was picked
        last_failure = {"file": None, "message": line}
    low = line.lower()
    if any(k in low for k in ("error", "failed", "could not", "invalid_grant", "exceeded", "traceback")):
        errors.append({"t": now_s(), "message": line[:300]})


# ---------------- state ----------------
def folders():
    row = load_json(FORM_VALUES, {})
    if not isinstance(row, dict):
        row = {}
    where, sendto = row.get("where"), row.get("sendto")
    return {"where": where if isinstance(where, str) else "", "sendto": sendto if isinstance(sendto, str) else "",
            "privacy": row.get("privacy"), "event": row.get("ename") or ""}


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
media = {}             # video path -> {"key": (mtime, size), "dur": seconds, "db": mean volume dB}
media_tools = {"ok": shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None}


def run_tool(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=120, creationflags=NO_WINDOW)


def probe(path):
    """(duration seconds, mean volume dB) of a clip; either may be None"""
    dur = db = None
    out = run_tool(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).stdout.strip()
    if re.fullmatch(r"[\d.]+", out or ""):
        dur = float(out)
    err = run_tool(["ffmpeg", "-hide_banner", "-nostdin", "-i", path, "-vn", "-af", "volumedetect", "-f", "null", "-"]).stderr
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", err)
    if m:
        db = float(m.group(1))
    elif "Audio:" not in err:
        db = -91.0  # no audio stream at all counts as silent
    return dur, db


def media_loop():
    """Measure length and sound of each finished clip once (in the background; ffmpeg takes a few seconds)."""
    while True:
        try:
            where = folders()["where"]
            for v in waiting_videos(where):
                path = os.path.join(where, v["name"])
                key = (v["mtime"], v["mb"])
                if v["writing"] or (path in media and media[path]["key"] == key):
                    continue
                dur, db = probe(path)
                media[path] = {"key": key, "dur": dur, "db": db}
        except Exception:
            pass
        time.sleep(5)


def clip_media(where, name):
    m = media.get(os.path.join(where, name)) if where else None
    return (m["dur"], m["db"]) if m else (None, None)


def waiting_videos(where, queued=()):
    out = []
    if not (where and os.path.isdir(where)):
        return out
    t = time.time()
    for f in os.scandir(where):
        if not (f.is_file() and f.name.lower().endswith(VIDEO_EXTS)):
            continue
        st = f.stat()
        prev = sizes.get(f.path)
        writing = (t - st.st_mtime < 15) or (prev is not None and st.st_size != prev[1])
        sizes[f.path] = (t, st.st_size)
        dur, db = clip_media(where, f.name)
        out.append({"name": f.name, "mb": round(st.st_size / 1e6), "dur": dur, "db": db, "time": time.strftime("%H:%M:%S", time.localtime(st.st_mtime)),
                    "writing": writing, "mtime": st.st_mtime, "ignored": f.name.startswith(IGNORE_PREFIXES),
                    "queued": f.name in queued})
    out.sort(key=lambda v: v["mtime"])
    return out


def snapshot():
    cfg = folders()
    where = cfg["where"]
    items = list(queue_state["items"])
    with lock:
        uploading = current["file"] if current else None
    queue = [{"n": i + 1, "video": it["video"], "thumb": it.get("thumb", ""), "title": it.get("title", ""),
              "state": "uploading" if it["video"] == uploading else "waiting"} for i, it in enumerate(items)]
    waiting = waiting_videos(where, {it["video"] for it in items})
    uploaded = 0
    if cfg["sendto"] and os.path.isdir(cfg["sendto"]):
        uploaded = len([f for f in os.listdir(cfg["sendto"]) if f.lower().endswith(VIDEO_EXTS)])
    alerts = []
    with lock:
        recent_errors = list(errors)
        if any("invalid_grant" in e["message"] for e in recent_errors):
            alerts.append("Google sign-in expired or revoked: close the uploader and run sign_in.py, then restart.")
        if any("uploadLimitExceeded" in e["message"] or "quotaExceeded" in e["message"] for e in recent_errors):
            alerts.append("YouTube upload/quota limit reached: uploads are paused or failing.")
        if last_failure:
            lf = last_failure
            after = (f"The video DID reach YouTube first (youtu.be/{lf['video_id']}): check it in Studio before resubmitting."
                     if lf.get("video_id") else "Nothing was uploaded: fix the problem and submit it again.")
            alerts.append(f"Upload FAILED{' for ' + lf['file'] if lf['file'] else ''}: {lf['message'].removeprefix('Upload failed: ')}. "
                          f"{after} (This clears after the next successful upload.)")
        snap = {"current": dict(current) if current else None, "history": list(history[-100:]),
                "console": list(console)[-60:], "errors": recent_errors[-8:]}
    if not os.path.exists(TOKEN_FILE):
        alerts.append("Not signed in to Google (no saved sign-in): run sign_in.py.")
    if items and not queue_state["enabled"]:
        alerts.append(f"Uploads are turned OFF in the uploader (Queue menu > Uploads Enabled): {len(items)} queued video(s) will not upload until they are turned on.")
    if online["ok"] is False:
        alerts.append("No internet connection to Google: uploads will fail until it's back (clips stay in the folder).")
    if not where or not os.path.isdir(where):
        alerts.append("Video / Thumbnail Folder is not set or doesn't exist (set it in the uploader's Event Values tab).")
    if not media_tools["ok"]:
        alerts.append("ffmpeg/ffprobe not found on this PC: clip length and sound can't be checked.")
    else:
        silent = [v["name"] for v in waiting if v["db"] is not None and v["db"] < SILENT_DB and not v["ignored"]]
        if silent:
            alerts.append("No sound in: " + ", ".join(silent[:5]) + ("..." if len(silent) > 5 else ""))
    if current and current.get("db") is not None and current["db"] < SILENT_DB:
        alerts.append(f"The clip being uploaded ({current['file']}) has no sound.")
    snap.update({
        "now": now_s(), "uptime_min": round((time.time() - started) / 60), "alerts": alerts, "folders": cfg, "waiting": waiting,
        "uploaded_folder": uploaded, "signed_in": os.path.exists(TOKEN_FILE), "online": online["ok"], "account": dict(account),
        "queue": queue, "uploads_enabled": queue_state["enabled"],
        "disk_free_gb": round(shutil.disk_usage(where).free / 1e9, 1) if where and os.path.isdir(where) else None,
    })
    return snap


def fetch_channel():
    """(title, @handle, channel id) of the signed-in channel. Costs 1 YouTube API quota unit."""
    import httplib2
    from oauth2client.file import Storage
    creds = Storage(TOKEN_FILE).get()
    if creds is None or creds.invalid:
        raise RuntimeError("no valid sign-in")
    http = creds.authorize(httplib2.Http(timeout=20))   # separate from the uploader's own connection
    resp, content = http.request("https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true")
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    items = json.loads(content).get("items", [])
    if not items:
        raise RuntimeError("this Google account has no YouTube channel")
    return items[0]["snippet"].get("title"), items[0]["snippet"].get("customUrl"), items[0]["id"]


def account_loop():
    """Look up the channel once per sign-in (not on a timer, to save API quota); retry every minute if it fails."""
    last_key = None
    while True:
        try:
            if os.path.exists(TOKEN_FILE) and online["ok"] is not False:
                from oauth2client.file import Storage
                creds = Storage(TOKEN_FILE).get()
                key = getattr(creds, "refresh_token", None) or getattr(creds, "access_token", None)
                if key and key != last_key:
                    name, handle, cid = fetch_channel()
                    account.update(name=name, handle=handle, id=cid, error=None)
                    last_key = key
            elif not os.path.exists(TOKEN_FILE):
                account.update(name=None, handle=None, id=None, error=None)
                last_key = None
        except Exception as e:
            account["error"] = str(e)[:120]
        time.sleep(60 if account["error"] else 10)


def checker_loop():
    while True:
        try:
            socket.create_connection(("www.googleapis.com", 443), timeout=4).close()
            online["ok"] = True
        except OSError:
            online["ok"] = False
        online["checked"] = time.time()
        time.sleep(15)


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Uploader Dashboard</title><style>
:root{--bg:#f4f5f7;--fg:#16181d;--card:#fff;--line:#dfe2e7;--mute:#6b7280;--ok:#15803d;--bad:#c81e1e;--warn:#b45309;--busy:#2563eb}
@media (prefers-color-scheme:dark){:root{--bg:#0e1014;--fg:#e9ebef;--card:#181b21;--line:#2a2f38;--mute:#9aa2ad;--ok:#4ade80;--bad:#f87171;--warn:#fbbf24;--busy:#93c5fd}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,Segoe UI,sans-serif}
main{max-width:1200px;margin:0 auto;padding:16px}header{display:flex;flex-wrap:wrap;gap:12px;align-items:baseline;justify-content:space-between;margin-bottom:12px}
h1{font-size:20px;margin:0}h2{margin:0 0 6px;font-size:12px;letter-spacing:.05em;text-transform:uppercase;color:var(--mute);font-weight:600}
.mute{color:var(--mute)}.small{font-size:12px}.rcw{font-size:10px;font-weight:400;margin-left:8px}.grid{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));margin-bottom:10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}.big{font-size:24px;font-weight:700;line-height:1.15}
.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}.busy{color:var(--busy)}
.alert{border:1px solid var(--bad);color:var(--bad);background:var(--card);border-radius:8px;padding:8px 12px;margin-bottom:8px;font-weight:600;display:flex;gap:12px;align-items:flex-start;justify-content:space-between}
.alert .x{background:none;border:0;color:inherit;font-size:20px;line-height:1;cursor:pointer;padding:0 4px;opacity:.7}.alert .x:hover{opacity:1}
.bar{height:10px;background:var(--line);border-radius:5px;overflow:hidden;margin-top:8px}.bar>i{display:block;height:100%;background:var(--busy);transition:width .5s}
.tbl{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px;margin-bottom:10px}table{width:100%;border-collapse:collapse}
th,td{padding:6px 9px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}th{font-size:12px;color:var(--mute);font-weight:600}
th{position:relative}.rs{table-layout:fixed}.rs th,.rs td{overflow:hidden;text-overflow:ellipsis}
.grip{position:absolute;top:0;right:0;width:8px;height:100%;cursor:col-resize;touch-action:none;user-select:none}.grip:hover{background:var(--line)}
a{color:var(--busy)}pre{margin:0;max-height:260px;overflow:auto;font:12px/1.4 Consolas,monospace;white-space:pre-wrap}
.counts{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;text-align:center}.counts b{display:block;font-size:22px}
</style></head><body><main>
<header><div><h1>DJGreen Event Uploader</h1><div class="small mute" id="sub"></div></div><div class="small mute" id="upd"></div></header>
<div id="alerts"></div>
<div class="grid">
 <div class="card" style="grid-column:span 2"><h2>Uploading now</h2><div id="cur"><div id="curtext"></div><img id="curthumb" alt="thumbnail" style="display:none;margin-top:8px;max-width:240px;max-height:135px;border:1px solid var(--line);border-radius:6px"></div></div>
 <div class="card"><h2>Totals</h2><div class="counts" id="counts"></div></div>
 <div class="card"><h2>Health</h2><div id="health"></div></div>
</div>
<h2>Queued for upload <span class="mute rcw" id="qcount"></span> <a href="#" id="rcw-queue" class="mute rcw">reset column widths</a></h2>
<div class="tbl"><table><thead><tr><th>#</th><th>Video</th><th>Thumbnail</th><th>Title</th><th>State</th></tr></thead><tbody id="queue"></tbody></table></div>
<h2>Waiting in the recordings folder <a href="#" id="rcw-wait" class="mute rcw">reset column widths</a></h2>
<div class="tbl"><table><thead><tr><th>Video</th><th>Saved</th><th>Length</th><th>Sound</th><th>Size</th><th>State</th></tr></thead><tbody id="wait"></tbody></table></div>
<h2>Uploaded this event <a href="#" id="rcw-hist" class="mute rcw">reset column widths</a></h2>
<div class="tbl"><table><thead><tr><th>Done</th><th>Video</th><th>Title</th><th>Length</th><th>Sound</th><th>Thumbnail</th><th>Result</th><th>Link</th></tr></thead><tbody id="hist"></tbody></table></div>
<div class="card"><h2>Uploader output</h2><pre id="log"></pre></div>
</main><script>
const $=id=>document.getElementById(id);
let dismissed=new Set(),shownAlerts=[];
try{dismissed=new Set(JSON.parse(localStorage.getItem('dismissedAlerts')||'[]'))}catch(e){}
const saveDismissed=()=>{try{localStorage.setItem('dismissedAlerts',JSON.stringify([...dismissed]))}catch(e){}};
const COLW={queue:[40,270,250,300,130],wait:[480,120,90,100,100,180],hist:[70,150,330,60,70,230,200,150]};  // default column widths in px
function initGrid(table,key){
 const ths=[...table.tHead.rows[0].cells];let saved=null;
 try{saved=JSON.parse(localStorage.getItem('colw2:'+key))}catch(e){}
 const w=ths.map((_,i)=>saved&&saved.length===ths.length&&saved[i]>=30?saved[i]:COLW[key][i]);
 const cg=document.createElement('colgroup'),cols=ths.map(()=>cg.appendChild(document.createElement('col')));
 table.insertBefore(cg,table.firstChild);
 const apply=()=>{cols.forEach((c,i)=>c.style.width=w[i]+'px');table.style.width=w.reduce((a,b)=>a+b,0)+'px'};
 const save=()=>{try{localStorage.setItem('colw2:'+key,JSON.stringify(w))}catch(e){}};
 ths.forEach((th,i)=>{const g=document.createElement('span');g.className='grip';g.title='Drag to resize, double-click to reset';th.appendChild(g);
  g.addEventListener('pointerdown',e=>{e.preventDefault();g.setPointerCapture(e.pointerId);const x0=e.clientX,w0=w[i];
   const mv=ev=>{w[i]=Math.max(30,Math.round(w0+ev.clientX-x0));apply()};
   const up=()=>{g.removeEventListener('pointermove',mv);g.removeEventListener('pointerup',up);save()};
   g.addEventListener('pointermove',mv);g.addEventListener('pointerup',up)});
  g.addEventListener('dblclick',()=>{w[i]=COLW[key][i];apply();save()})});
 table.classList.add('rs');apply();
 return ()=>{COLW[key].forEach((v,j)=>w[j]=v);apply();save()};
}
const resets=[initGrid($('wait').closest('table'),'wait'),initGrid($('hist').closest('table'),'hist'),initGrid($('queue').closest('table'),'queue')];
$('rcw-queue').addEventListener('click',e=>{e.preventDefault();resets[2]()});
$('rcw-wait').addEventListener('click',e=>{e.preventDefault();resets[0]()});
$('rcw-hist').addEventListener('click',e=>{e.preventDefault();resets[1]()});
// only touch a table body when its content changed (keeps hover tooltips alive), and give every cell its full text as a tooltip
function setHtml(el,html){if(el._h===html)return;el._h=html;el.innerHTML=html;el.querySelectorAll('td').forEach(td=>td.title=td.textContent)}
$('alerts').addEventListener('click',e=>{const b=e.target.closest('.x');if(!b)return;
 const a=shownAlerts[+b.dataset.i];if(a!==undefined){dismissed.add(a);saveDismissed()}
 b.closest('.alert').remove()});
const dur=s=>s==null?'<span class="mute">…</span>':Math.floor(s/60)+':'+String(Math.round(s%60)).padStart(2,'0');
const snd=db=>db==null?'<span class="mute">…</span>':db<-60?'<span class="bad">SILENT</span>':'<span class="ok">'+db.toFixed(0)+' dB</span>';
const acct=a=>!a?'':a.name?' as <b>'+esc(a.name)+'</b>'+(a.handle?' ('+esc(a.handle)+')':''):a.error?' <span class="warn">(channel unknown: '+esc(a.error)+')</span>':' <span class="mute">(checking channel…)</span>';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function tick(){
 let d;try{d=await (await fetch('/api/state')).json()}catch(e){$('upd').innerHTML='<span class="bad">dashboard not responding</span>';return}
 const c=d.current,f=d.folders||{};
 $('upd').textContent='updated '+d.now;
 $('sub').innerHTML=`${esc(f.event||'')} · privacy ${esc(f.privacy||'?')} · Google ${d.signed_in?'<span class="ok">signed in</span>'+acct(d.account):'<span class="bad">not signed in</span>'} · internet ${d.online===null?'…':d.online?'<span class="ok">ok</span>':'<span class="bad">down</span>'}`;
 const cur=d.alerts||[];
 let pruned=false;for(const a of [...dismissed])if(!cur.includes(a)){dismissed.delete(a);pruned=true}  // a cleared problem that comes back shows again
 if(pruned)saveDismissed();
 shownAlerts=cur.filter(a=>!dismissed.has(a));
 $('alerts').innerHTML=shownAlerts.map((a,i)=>`<div class="alert"><span>${esc(a)}</span><button class="x" data-i="${i}" title="Dismiss" aria-label="Dismiss">×</button></div>`).join('');
 const tf=c&&c.thumb_file;
 $('curtext').innerHTML=c?`<div class="big busy">${esc(c.file)}</div><div class="small mute">${esc(c.title||'')}</div>
   <div class="small">thumbnail: ${tf?'<b>'+esc(tf)+'</b>':'<span class="warn">none</span>'}</div>
   <div class="small">length ${dur(c.dur)} · sound ${snd(c.db)}</div>
   <div class="bar"><i style="width:${Math.round(c.progress*100)}%"></i></div><div class="small">${Math.round(c.progress*100)}% · started ${c.started} · ${esc((c.steps||[]).join(' → '))}</div>`:
   `<div class="big mute">idle</div><div class="small mute">${d.waiting.filter(v=>!v.writing).length} video(s) waiting; start an upload in the uploader.</div>`;
 // thumbnail picture: only while uploading; set once per upload so it doesn't reload every refresh
 const img=$('curthumb'),src=tf?'/thumb?t='+encodeURIComponent(c.started+'|'+tf):'';
 if(img.dataset.src!==src){img.dataset.src=src;if(src)img.src=src;else img.removeAttribute('src')}
 img.style.display=src?'block':'none';
 const ok=d.history.filter(h=>h.ok).length,bad=d.history.length-ok;
 $('counts').innerHTML=`<div><b class="ok">${ok}</b><span class="small mute">uploaded</span></div><div><b class="${bad?'bad':''}">${bad}</b><span class="small mute">failed</span></div><div><b>${d.waiting.length}</b><span class="small mute">waiting</span></div>`;
 $('health').innerHTML=`<div>moved to uploaded folder: ${d.uploaded_folder}</div>
  <div>disk free: ${d.disk_free_gb??'?'} GB</div>`;
 const qs=d.queue||[];
 $('qcount').textContent=qs.length?'('+qs.length+')':'';
 setHtml($('queue'),qs.map(q=>`<tr><td>${q.n}</td><td><b>${esc(q.video)}</b></td><td>${q.thumb?esc(q.thumb):'<span class="warn">none</span>'}</td><td>${esc(q.title)}</td><td>${q.state==='uploading'?'<span class="busy">uploading now</span>':d.uploads_enabled?'waiting':'<span class="warn">paused (uploads off)</span>'}</td></tr>`).join('')||'<tr><td colspan="5" class="mute">nothing queued</td></tr>');
 setHtml($('wait'),d.waiting.map(v=>`<tr><td><b>${esc(v.name)}</b></td><td>${v.time}</td><td>${dur(v.dur)}</td><td>${v.ignored?'<span class="mute">'+(v.db==null?'…':v.db.toFixed(0)+' dB')+'</span>':snd(v.db)}</td><td>${v.mb} MB</td><td>${v.writing?'<span class="warn">still recording</span>':v.queued?'<span class="busy">queued</span>':'ready'}</td></tr>`).join('')||'<tr><td colspan="6" class="mute">nothing waiting</td></tr>');
 setHtml($('hist'),d.history.slice().reverse().map(h=>`<tr><td>${h.ended||''}</td><td>${esc(h.file)}</td><td>${esc(h.title)}</td><td>${h.dur==null?'':dur(h.dur)}</td><td>${h.db==null?'':snd(h.db)}</td><td>${h.thumb===true?'<span class="ok">'+(h.thumb_file?esc(h.thumb_file):'yes')+'</span>':h.thumb===false?'<span class="warn">no</span>':h.thumb_file?'<span class="warn">'+esc(h.thumb_file)+' (not confirmed)</span>':''}</td>
  <td class="${h.ok?'ok':'bad'}">${h.ok?'done'+(h.moved?' · moved':''):esc(h.message||'failed')}</td><td>${h.video_id?`<a target="_blank" href="https://youtu.be/${esc(h.video_id)}">youtu.be/${esc(h.video_id)}</a>`:''}</td></tr>`).join('')||'<tr><td colspan="8" class="mute">no uploads yet</td></tr>');
 const lg=$('log'),atEnd=lg.scrollTop+lg.clientHeight>=lg.scrollHeight-20;lg.textContent=(d.console||[]).join('\n');if(atEnd)lg.scrollTop=lg.scrollHeight;
}
tick();setInterval(tick,2000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype, cache="no-store"):
        body = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            return self.send(200, PAGE, "text/html; charset=utf-8")
        if self.path.split("?")[0] == "/api/state":
            return self.send(200, json.dumps(snapshot(), default=str), "application/json")
        if self.path.split("?")[0] == "/thumb":
            # only the thumbnail of the upload in progress, and only from the recordings folder
            with lock:
                name = current.get("thumb_file") if current else None
            where = folders()["where"]
            path = os.path.join(where, os.path.basename(name)) if name and where else None
            ctype = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
                     ".bmp": "image/bmp", ".webp": "image/webp"}.get(os.path.splitext(name or "")[1].lower())
            if path and ctype and os.path.isfile(path):
                with open(path, "rb") as fh:
                    return self.send(200, fh.read(), ctype, cache="max-age=600")
        self.send(404, b"not found", "text/plain")


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows, reuse would let us bind a port another program already serves


def lan_addresses():
    """This PC's IPv4 addresses on the network (for showing the address other computers should use)."""
    import socket
    found = []
    try:  # the address the PC would use to reach the network (nothing is sent)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        found.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    out = []
    for ip in found:
        if ip and not ip.startswith(("127.", "169.254.", "0.")) and ip not in out:
            out.append(ip)
    return out


def start():
    """Start in the background on 8765, or the next free port. Returns the port, or None."""
    global PORT, history
    history = load_json(HISTORY_FILE, [])
    for port in range(8765, 8785):
        try:
            server = Server((BIND, port), Handler)
            break
        except OSError:
            continue
    else:
        return None
    PORT = port
    threading.Thread(target=checker_loop, daemon=True).start()
    threading.Thread(target=account_loop, daemon=True).start()
    if media_tools["ok"]:
        threading.Thread(target=media_loop, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return port
