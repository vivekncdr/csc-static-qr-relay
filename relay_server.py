"""
CSC / e-Mitra / MP Online Pro Suite — Permanent Static Public QR Relay Server
=============================================================================
Deploy ONCE (Free on Render.com / Koyeb / Railway / Any VPS) and EVERY installed shop PC
gets its own PERMANENT, UNIQUE, STATIC PUBLIC QR CODE forever:
    https://<your-domain>/s/<SYSTEM_ID>   (e.g. https://csc-qr.onrender.com/s/CSC-7A3F9B2C)

How it works for unlimited shop PCs:
  1. Each installed desktop app sends a lightweight authenticated heartbeat (`POST /api/heartbeat`)
     with its deterministic `system_id`, `relay_secret`, shop branding, and optional live tunnel URL.
  2. When a customer scans the shop's laminated wall QR (`GET /s/<system_id>`):
     - If the shop PC has a fresh live tunnel (< 90s old) AND `?direct=1` is not forced, it redirects
       seamlessly to the live PC tunnel (ZERO cloud bandwidth!).
     - Otherwise (or if `cloudflared` is not installed on that shop PC), it serves the shop's exact
       white-label mobile upload page right here and queues the uploaded files.
  3. The shop PC pulls queued files via authenticated `GET /api/pull/<system_id>` every 2.5s and
     immediately calls `POST /api/ack/<system_id>/<job_id>` which PERMANENTLY deletes files from cloud.
  4. Uncollected files also auto-delete after 15 minutes for complete Aadhaar/PAN privacy.
"""
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime

from flask import Flask, jsonify, redirect, render_template_string, request, send_from_directory

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024  # 80 MB max upload

DATA_DIR = os.environ.get("RELAY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay_data"))
SHOPS_FILE = os.path.join(DATA_DIR, "shops_registry.json")
UPLOADS_DIR = os.path.join(DATA_DIR, "pending_uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)

_LOCK = threading.Lock()
_SHOPS = {}  # system_id -> {secret, shop_name, shop_address, shop_phone, auto_del_mins, tunnel_url, last_seen, token_seq}
_JOBS = {}   # system_id -> {job_id -> {job_id, token, customer_name, ..., files: [...], created_ts}}

FILE_TTL_SECONDS = int(os.environ.get("RELAY_FILE_TTL", "900"))  # 15 min privacy auto-delete


def _safe_id(raw):
    return re.sub(r"[^A-Za-z0-9_-]+", "", (raw or "").strip())[:40]


def _load_registry():
    global _SHOPS
    if os.path.exists(SHOPS_FILE):
        try:
            with open(SHOPS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _SHOPS = data
        except Exception:
            pass


def _save_registry():
    try:
        tmp = SHOPS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_SHOPS, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SHOPS_FILE)
    except Exception:
        pass


_load_registry()


def _cleanup_expired_jobs():
    now = time.time()
    with _LOCK:
        for sid in list(_JOBS.keys()):
            for jid in list(_JOBS[sid].keys()):
                if now - _JOBS[sid][jid].get("created_ts", 0) > FILE_TTL_SECONDS:
                    _JOBS[sid].pop(jid, None)
                    jdir = os.path.join(UPLOADS_DIR, sid, jid)
                    shutil.rmtree(jdir, ignore_errors=True)


def _bg_cleaner():
    while True:
        time.sleep(60)
        _cleanup_expired_jobs()


threading.Thread(target=_bg_cleaner, daemon=True).start()


MOBILE_UPLOAD_HTML = """<!DOCTYPE html>
<html lang="hi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
  <title>{{ shop_name }} — Direct Print Upload</title>
  <style>
    * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    body { margin: 0; background: #f1f5f9; color: #0f172a; padding: 14px; }
    .card { max-width: 480px; margin: 0 auto; background: #fff; border-radius: 16px; box-shadow: 0 10px 25px rgba(0,0,0,0.08); overflow: hidden; }
    .hdr { background: linear-gradient(135deg, #0f172a, #1e3a8a); color: #fff; padding: 20px 16px; text-align: center; }
    .hdr h1 { margin: 0; font-size: 20px; color: #38bdf8; }
    .hdr p { margin: 6px 0 0; font-size: 13px; color: #cbd5e1; }
    .badge { display: inline-block; margin-top: 8px; padding: 3px 10px; border-radius: 99px; font-size: 11px; font-weight: 700;
             background: {{ '#065f46' if is_online else '#78350f' }}; color: {{ '#34d399' if is_online else '#fde68a' }}; }
    .body { padding: 18px; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 14px; }
    .pick { display: flex; flex-direction: column; align-items: center; padding: 16px 10px; background: #f8fafc;
            border: 2px dashed #94a3b8; border-radius: 12px; font-weight: 600; font-size: 14px; color: #334155; cursor: pointer; text-align: center; }
    input[type=file] { display: none; }
    .fld { margin-bottom: 12px; }
    .fld label { display: block; font-size: 12px; font-weight: 700; color: #475569; margin-bottom: 4px; }
    .fld input, .fld select { width: 100%; padding: 11px 12px; border: 1.5px solid #cbd5e1; border-radius: 10px; font-size: 15px; background: #f8fafc; }
    .pill { display: flex; justify-content: space-between; align-items: center; padding: 9px 12px; background: #f1f5f9; border-radius: 8px; margin-bottom: 6px; font-size: 13px; }
    .btn { width: 100%; padding: 14px; background: #16a34a; color: #fff; border: none; border-radius: 12px; font-size: 16px; font-weight: 700; cursor: pointer; }
    .btn:disabled { opacity: 0.6; }
    .prog { display: none; margin: 12px 0; }
    .pbg { width: 100%; height: 10px; background: #e2e8f0; border-radius: 6px; overflow: hidden; }
    .pfill { width: 0%; height: 100%; background: #16a34a; transition: width 0.2s; }
    .tokbox { text-align: center; padding: 20px; background: #f0fdf4; border: 2px solid #86efac; border-radius: 14px; }
    .toknum { font-size: 42px; font-weight: 800; color: #15803d; background: #fff; padding: 8px 22px; border-radius: 12px; border: 2px dashed #22c55e; display: inline-block; margin: 10px 0; }
    .ftr { text-align: center; font-size: 12px; color: #64748b; padding: 12px; border-top: 1px solid #e2e8f0; }
  </style>
</head>
<body>
  <div class="card">
    <div class="hdr">
      <h1>{{ shop_name }}</h1>
      <p>{{ shop_address }} • Direct Print Counter</p>
      <span class="badge">{{ '🟢 Counter Online (' + system_id + ')' if is_online else '🟡 Counter Syncing (' + system_id + ')' }}</span>
    </div>
    <div class="body">
      <div id="up-sec">
        <div class="grid">
          <label class="pick" for="cam">📷<br>Camera Photo</label>
          <label class="pick" for="gal">📁<br>Gallery / PDF</label>
        </div>
        <input type="file" id="cam" accept="image/*" capture="environment">
        <input type="file" id="gal" accept="image/*,application/pdf" multiple>
        <div id="flist"></div>
        <div class="fld"><label>Aapka Naam:</label><input id="cname" placeholder="Jaise: Rahul Sharma"></div>
        <div class="fld"><label>Mobile Number:</label><input id="cphone" type="tel" maxlength="10" placeholder="10 digit mobile"></div>
        <div class="fld">
          <label>Print Type:</label>
          <select id="ptype">
            <option value="a4_fit">Normal A4 Document (Fit to Page)</option>
            <option value="id_front_back_side">Aadhaar / ID Card (Front & Back)</option>
            <option value="id_front_back_top">Aadhaar / ID Card (Top & Bottom)</option>
            <option value="id_single">Single ID Card (CR80)</option>
            <option value="a4_fill">Full Page A4</option>
          </select>
        </div>
        <div class="fld"><label>Copies:</label><input id="copies" type="number" value="1" min="1" max="50"></div>
        <div class="fld"><label>Note (Optional):</label><input id="cnote" placeholder="Color / B&W / PVC Card"></div>
        <div class="prog" id="pwrap"><div class="pbg"><div class="pfill" id="pfill"></div></div><div id="ptxt" style="text-align:center;font-size:12px;margin-top:4px;font-weight:700;color:#166534;">Uploading...</div></div>
        <button class="btn" id="ubtn" onclick="sendFiles()">Print ke liye Upload Karein</button>
      </div>
      <div id="ok-sec" style="display:none;">
        <div class="tokbox">
          <h2 style="margin:0;color:#15803d;">✓ Document Counter par Bhej Diya!</h2>
          <div class="toknum" id="tok">#101</div>
          <p id="tsum" style="font-weight:600;color:#166534;"></p>
          <button class="btn" style="background:#0284c7;margin-top:12px;" onclick="location.reload()">Aur Document Bhejein</button>
        </div>
      </div>
    </div>
    <div class="ftr">{{ shop_name }} • Mob: {{ shop_phone }}<br>Privacy: Counter par download hote hi files server se turant delete ho jaati hain.</div>
  </div>
  <script>
    let filesArr = [];
    function addF(list) { for (const f of list) filesArr.push(f); renderF(); }
    document.getElementById('cam').addEventListener('change', e => { addF(e.target.files); e.target.value = ''; });
    document.getElementById('gal').addEventListener('change', e => { addF(e.target.files); e.target.value = ''; });
    function renderF() {
      const box = document.getElementById('flist');
      box.innerHTML = filesArr.map((f, i) => `<div class="pill"><span>${f.name}</span><span style="color:#dc2626;cursor:pointer;font-weight:700;" onclick="filesArr.splice(${i},1);renderF();">✕</span></div>`).join('');
    }
    function sendFiles() {
      if (!filesArr.length) { alert('Pehle kam se kam 1 photo ya PDF select karein!'); return; }
      const fd = new FormData();
      filesArr.forEach(f => fd.append('doc', f));
      fd.append('cust_name', document.getElementById('cname').value);
      fd.append('cust_phone', document.getElementById('cphone').value);
      fd.append('print_type', document.getElementById('ptype').value);
      fd.append('copies', document.getElementById('copies').value || '1');
      fd.append('cust_note', document.getElementById('cnote').value);
      const btn = document.getElementById('ubtn');
      btn.disabled = true; btn.innerText = 'Uploading...';
      document.getElementById('pwrap').style.display = 'block';
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/upload/{{ system_id }}', true);
      xhr.upload.onprogress = e => {
        if (e.lengthComputable) {
          const p = Math.round((e.loaded / e.total) * 100);
          document.getElementById('pfill').style.width = p + '%';
          document.getElementById('ptxt').innerText = 'Uploading: ' + p + '%';
        }
      };
      xhr.onload = () => {
        if (xhr.status === 200) {
          const r = JSON.parse(xhr.responseText);
          document.getElementById('up-sec').style.display = 'none';
          document.getElementById('ok-sec').style.display = 'block';
          document.getElementById('tok').innerText = '#' + r.token;
          document.getElementById('tsum').innerText = `Aapke ${r.count} document(s) counter par pahunch gaye hain. Token #${r.token} batakar apna print lein.`;
        } else {
          alert('Upload fail hua! Dobara try karein.'); btn.disabled = false; btn.innerText = 'Print ke liye Upload Karein';
        }
      };
      xhr.onerror = () => { alert('Network error! Internet connection check karein.'); btn.disabled = false; btn.innerText = 'Print ke liye Upload Karein'; };
      xhr.send(fd);
    }
  </script>
</body>
</html>
"""


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"ok": True, "shops": len(_SHOPS), "ts": int(time.time())})


@app.route("/", methods=["GET"])
def home():
    return "<h3>CSC / e-Mitra Pro Suite — Permanent Static Public QR Relay Server is Running</h3><p>Scan your shop's permanent QR code (/s/CSC-XXXXXXXX) to upload documents.</p>"


@app.route("/api/heartbeat", methods=["POST"])
def api_heartbeat():
    data = request.get_json(silent=True) or {}
    sid = _safe_id(data.get("system_id"))
    secret = (data.get("secret") or request.headers.get("X-Relay-Secret") or "").strip()
    if not sid or len(secret) < 16:
        return jsonify({"ok": False, "error": "Invalid system_id or secret"}), 400

    with _LOCK:
        existing = _SHOPS.get(sid)
        if existing and existing.get("secret") and existing["secret"] != secret:
            return jsonify({"ok": False, "error": "Secret mismatch for this system_id"}), 403
        rec = existing or {"secret": secret, "token_seq": 100}
        rec["secret"] = secret
        rec["shop_name"] = str(data.get("shop_name") or "CSC / e-Mitra Print Center")[:80]
        rec["shop_address"] = str(data.get("shop_address") or "")[:120]
        rec["shop_phone"] = str(data.get("shop_phone") or "")[:20]
        rec["auto_del_mins"] = int(data.get("auto_del_mins", 60) or 60)
        rec["tunnel_url"] = str(data.get("tunnel_url") or "").strip().rstrip("/")
        rec["last_seen"] = time.time()
        _SHOPS[sid] = rec
        _save_registry()

    return jsonify({"ok": True, "system_id": sid})


@app.route("/s/<system_id>", methods=["GET"])
def static_shop_entry(system_id):
    sid = _safe_id(system_id)
    if not sid:
        return "Invalid Shop QR ID", 404

    with _LOCK:
        shop = dict(_SHOPS.get(sid) or {})

    now = time.time()
    is_online = bool(shop and (now - float(shop.get("last_seen", 0))) <= 120)
    tunnel_url = (shop.get("tunnel_url") or "").strip()

    # Fast-path: if shop PC has an active live HTTPS tunnel & direct mode not forced, redirect seamlessly!
    if is_online and tunnel_url.startswith("https://") and request.args.get("direct") != "1":
        return redirect(tunnel_url, code=302)

    return render_template_string(
        MOBILE_UPLOAD_HTML,
        system_id=sid,
        shop_name=shop.get("shop_name") or "CSC / e-Mitra Print Center",
        shop_address=shop.get("shop_address") or "Direct Document Counter",
        shop_phone=shop.get("shop_phone") or "",
        is_online=is_online,
    )


@app.route("/upload/<system_id>", methods=["POST"])
def upload_for_shop(system_id):
    sid = _safe_id(system_id)
    files = request.files.getlist("doc")
    if not sid or not files:
        return jsonify({"success": False, "error": "No files"}), 400

    job_id = uuid.uuid4().hex[:14]
    job_dir = os.path.join(UPLOADS_DIR, sid, job_id)
    os.makedirs(job_dir, exist_ok=True)

    saved = []
    for idx, f in enumerate(files, start=1):
        if not f or not f.filename:
            continue
        safe_fn = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(f.filename))[:90] or f"file_{idx}.bin"
        out_name = f"{idx}_{safe_fn}"
        f.save(os.path.join(job_dir, out_name))
        saved.append(out_name)

    if not saved:
        shutil.rmtree(job_dir, ignore_errors=True)
        return jsonify({"success": False, "error": "Empty upload"}), 400

    with _LOCK:
        shop = _SHOPS.setdefault(sid, {"secret": "", "token_seq": 100})
        tok = int(shop.get("token_seq", 100)) + 1
        if tok > 999:
            tok = 101
        shop["token_seq"] = tok
        _JOBS.setdefault(sid, {})[job_id] = {
            "job_id": job_id,
            "token": tok,
            "customer_name": request.form.get("cust_name", "").strip()[:80],
            "customer_phone": request.form.get("cust_phone", "").strip()[:20],
            "print_type": request.form.get("print_type", "a4_fit").strip(),
            "copies": int(request.form.get("copies", "1") or "1"),
            "customer_note": request.form.get("cust_note", "").strip()[:160],
            "files": saved,
            "created_ts": time.time(),
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    return jsonify({"success": True, "token": tok, "count": len(saved)})


def _auth_shop(sid):
    secret = (request.headers.get("X-Relay-Secret") or "").strip()
    with _LOCK:
        shop = _SHOPS.get(sid)
        return bool(shop and shop.get("secret") and shop["secret"] == secret)


@app.route("/api/pull/<system_id>", methods=["GET"])
def api_pull(system_id):
    sid = _safe_id(system_id)
    if not _auth_shop(sid):
        return jsonify({"ok": False, "error": "Unauthorized"}), 403
    with _LOCK:
        jobs = list((_JOBS.get(sid) or {}).values())
    return jsonify({"ok": True, "jobs": jobs})


@app.route("/api/file/<system_id>/<job_id>/<path:filename>", methods=["GET"])
def api_download_file(system_id, job_id, filename):
    sid = _safe_id(system_id)
    jid = _safe_id(job_id)
    if not _auth_shop(sid):
        return "Unauthorized", 403
    job_dir = os.path.join(UPLOADS_DIR, sid, jid)
    safe_fn = os.path.basename(filename)
    return send_from_directory(job_dir, safe_fn, as_attachment=True)


@app.route("/api/ack/<system_id>/<job_id>", methods=["POST"])
def api_ack(system_id, job_id):
    sid = _safe_id(system_id)
    jid = _safe_id(job_id)
    if not _auth_shop(sid):
        return jsonify({"ok": False, "error": "Unauthorized"}), 403
    with _LOCK:
        if sid in _JOBS:
            _JOBS[sid].pop(jid, None)
    shutil.rmtree(os.path.join(UPLOADS_DIR, sid, jid), ignore_errors=True)
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port, threaded=True)
