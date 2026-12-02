"""
CSC / e-Mitra / MP Online Pro Suite — Permanent Static Public QR Relay Server (v2.3)
====================================================================================
Deploy ONCE (Free on Render.com / Koyeb / Railway / Any VPS) and EVERY installed shop PC
gets its own PERMANENT, UNIQUE, STATIC PUBLIC QR CODE forever:
    https://<your-domain>/s/<SYSTEM_ID>   (e.g. https://csc-qr.onrender.com/s/CSC-7A3F9B2C)

Includes full Self-Service Mobile Print Configurator + Live Interactive Canvas Preview:
  - Customer selects Layout/Size (A4 Fit, A4 Fill, A4 Landscape, 2-per-Page, 4-per-Page,
    ID Front+Back Side/Top, Single ID, 4/8 ID Grid, PVC Card 600 DPI, Passport 4x6 10/8,
    Joint 2x3" 4 Photos, 4x6 Full Photo), Color/B&W Mode, Angle/Rotation, Front/Back Sides,
    Auto-Crop, and Copies — sees a REAL-TIME preview before uploading!
  - All chosen print preferences travel securely with the files to the shop PC and auto-format
    the document immediately upon selection (with full operator override anytime!).
"""
import html as _html
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime

from flask import Flask, jsonify, redirect, request, send_from_directory

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024  # 80 MB max upload

DATA_DIR = os.environ.get("RELAY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay_data"))
SHOPS_FILE = os.path.join(DATA_DIR, "shops_registry.json")
UPLOADS_DIR = os.path.join(DATA_DIR, "pending_uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)

_LOCK = threading.Lock()
_SHOPS = {}  # system_id -> {secret, shop_name, shop_address, shop_phone, auto_del_mins, tunnel_url, last_seen, token_seq}
_JOBS = {}   # system_id -> {job_id -> {job_id, token, ..., files: [...], created_ts}}

FILE_TTL_SECONDS = int(os.environ.get("RELAY_FILE_TTL", "900"))  # 15 min privacy auto-delete

VALID_PRINT_TYPES = {
    "a4_fit", "a4_fill", "a4_landscape", "a4_2up", "a4_4up",
    "id_front_back_side", "id_front_back_top", "id_single", "id_4_grid", "id_8_grid", "pvc_card",
    "passport_4x6_10", "passport_4x6_8", "joint_4x6_4", "photo_4x6_full",
}
PRINT_TYPE_LABEL_MAP = {
    "a4_fit": "A4 Portrait — 1/Page (Fit)",
    "a4_fill": "A4 Portrait — Full Fill",
    "a4_landscape": "A4 Landscape — 1/Page",
    "a4_2up": "A4 — 2 per Page (2-in-1)",
    "a4_4up": "A4 — 4 per Page (4-in-1)",
    "id_front_back_side": "ID Front+Back (Side by Side)",
    "id_front_back_top": "ID Front+Back (Top & Bottom)",
    "id_single": "Single ID Card (CR80)",
    "id_4_grid": "4 ID Cards on 1 A4 (2×2)",
    "id_8_grid": "8 ID Cards on 1 A4 (2×4)",
    "pvc_card": "PVC Plastic Card (CR80 600 DPI)",
    "passport_4x6_10": "Passport 4×6\" (10 Photos)",
    "passport_4x6_8": "Passport 4×6\" (8 Photos)",
    "joint_4x6_4": "Joint Photo 2×3\" (4 on 4×6\")",
    "photo_4x6_full": "4×6\" Full Photo (1 Photo)",
}
PRINT_TYPE_PAPER_MAP = {
    "a4_fit": "A4", "a4_fill": "A4", "a4_landscape": "A4_LANDSCAPE",
    "a4_2up": "A4", "a4_4up": "A4",
    "id_front_back_side": "A4", "id_front_back_top": "A4", "id_single": "A4",
    "id_4_grid": "A4", "id_8_grid": "A4", "pvc_card": "CR80_PVC",
    "passport_4x6_10": "4x6", "passport_4x6_8": "4x6", "joint_4x6_4": "4x6", "photo_4x6_full": "4x6",
}
VALID_CLEAN_MODES = {"original", "color_clean", "grayscale", "bw_scan"}
CLEAN_MODE_SHORT_MAP = {
    "original": "Original Color",
    "color_clean": "Color Clean",
    "grayscale": "Grayscale B&W",
    "bw_scan": "Pure B&W Scan",
}


def _safe_id(raw):
    return re.sub(r"[^A-Za-z0-9_-]+", "", (raw or "").strip())[:40]


def _sanitize_print_prefs(form_data):
    raw_pt = str(form_data.get("print_type", "a4_fit") or "a4_fit").strip().lower()
    if raw_pt not in VALID_PRINT_TYPES:
        raw_pt = "a4_fit"

    raw_cm = str(form_data.get("clean_mode", "original") or "original").strip().lower()
    if raw_cm not in VALID_CLEAN_MODES:
        raw_cm = "original"

    try:
        rot_deg = int(str(form_data.get("rotation_deg", "0") or "0").strip()) % 360
        rot_deg = (round(rot_deg / 90) * 90) % 360
    except Exception:
        rot_deg = 0

    file_rots = []
    raw_frots = str(form_data.get("file_rotations", "") or "").strip()
    if raw_frots:
        try:
            parsed = json.loads(raw_frots)
            if isinstance(parsed, list):
                for v in parsed[:40]:
                    try:
                        file_rots.append((round((int(v) % 360) / 90) * 90) % 360)
                    except Exception:
                        file_rots.append(0)
        except Exception:
            file_rots = []

    raw_duplex = str(form_data.get("duplex", "single") or "single").strip().lower()
    duplex = "both" if raw_duplex in ("both", "duplex", "front_back", "2", "double") else "single"

    raw_crop = str(form_data.get("auto_crop", "1") or "1").strip().lower()
    auto_crop = raw_crop not in ("0", "false", "no", "off")

    raw_swap = str(form_data.get("swap_order", "0") or "0").strip().lower()
    swap_order = raw_swap in ("1", "true", "yes", "on")

    try:
        copies = max(1, min(50, int(str(form_data.get("copies", "1") or "1").strip())))
    except Exception:
        copies = 1

    paper_size = str(form_data.get("paper_size", "") or "").strip() or PRINT_TYPE_PAPER_MAP.get(raw_pt, "A4")

    return {
        "customer_name": str(form_data.get("cust_name", "") or "").strip()[:80],
        "customer_phone": str(form_data.get("cust_phone", "") or "").strip()[:20],
        "customer_note": str(form_data.get("cust_note", "") or "").strip()[:240],
        "print_type": raw_pt,
        "clean_mode": raw_cm,
        "rotation_deg": rot_deg,
        "file_rotations": file_rots,
        "duplex": duplex,
        "auto_crop": auto_crop,
        "swap_order": swap_order,
        "copies": copies,
        "paper_size": paper_size,
        "customer_configured": True,
    }


def _format_summary(prefs):
    pt_lbl = PRINT_TYPE_LABEL_MAP.get(prefs["print_type"], prefs["print_type"])
    cm_lbl = CLEAN_MODE_SHORT_MAP.get(prefs["clean_mode"], prefs["clean_mode"])
    dup = "Both Sides (Duplex)" if prefs["duplex"] == "both" else "1-Sided"
    parts = [pt_lbl, cm_lbl, f"{prefs['copies']}x Copy", dup]
    if prefs["rotation_deg"]:
        parts.append(f"Angle {prefs['rotation_deg']}°")
    return " • ".join(parts)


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


MOBILE_UPLOAD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>__SHOP_NAME__ — Self-Service Print Upload</title>
<style>
  :root {
    --bg: #0f172a; --card: #ffffff; --ink: #0f172a; --muted: #64748b;
    --border: #e2e8f0; --accent: #2563eb; --accent-soft: #eff6ff;
    --green: #16a34a; --amber: #d97706; --danger: #dc2626;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; -webkit-tap-highlight-color: transparent; }
  body { background: linear-gradient(180deg, #0f172a 0%, #1e293b 220px, #f1f5f9 220px, #f1f5f9 100%); color: var(--ink); min-height: 100vh; padding: 10px 10px 28px; }
  .shell { max-width: 520px; margin: 0 auto; }

  .brand-hdr { text-align: center; color: #fff; padding: 8px 6px 14px; }
  .brand-hdr h1 { font-size: 1.2rem; color: #38bdf8; letter-spacing: 0.3px; }
  .brand-hdr .sub { font-size: 0.78rem; color: #cbd5e1; margin-top: 2px; }
  .brand-hdr .meta-row { display: flex; justify-content: center; flex-wrap: wrap; gap: 6px; margin-top: 7px; }
  .pill-badge { display: inline-flex; align-items: center; gap: 5px; font-size: 0.72rem; font-weight: 700; padding: 3px 10px; border-radius: 999px; background: rgba(255,255,255,0.12); color: #e2e8f0; }
  .pill-online { background: #14532d; color: #86efac; }
  .pill-offline { background: #7c2d12; color: #fed7aa; }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; display: inline-block; }

  .card { background: var(--card); border-radius: 16px; box-shadow: 0 8px 24px rgba(15,23,42,0.12); padding: 14px; margin-bottom: 12px; border: 1px solid #e2e8f0; }
  .step-hdr { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
  .step-title { display: flex; align-items: center; gap: 7px; font-size: 0.94rem; font-weight: 800; color: #0f172a; }
  .step-num { width: 22px; height: 22px; border-radius: 50%; background: var(--accent); color: #fff; font-size: 0.75rem; font-weight: 800; display: inline-flex; align-items: center; justify-content: center; }
  .step-hint { font-size: 0.72rem; color: var(--muted); font-weight: 600; }

  .pick-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 9px; }
  .pick-btn { border: 2px dashed #93c5fd; background: #eff6ff; color: #1d4ed8; border-radius: 12px; padding: 13px 8px; text-align: center; font-weight: 800; font-size: 0.88rem; cursor: pointer; display: flex; flex-direction: column; align-items: center; gap: 4px; transition: 0.15s; }
  .pick-btn:active { transform: scale(0.98); background: #dbeafe; }
  .pick-btn.cam { border-color: #86efac; background: #f0fdf4; color: #15803d; }
  .pick-btn .ico { font-size: 1.45rem; line-height: 1; }
  .pick-btn small { font-size: 0.68rem; font-weight: 600; opacity: 0.82; }

  .file-list { margin-top: 10px; display: flex; flex-direction: column; gap: 7px; }
  .file-row { display: flex; align-items: center; gap: 8px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 6px 8px; }
  .f-thumb { width: 42px; height: 42px; border-radius: 7px; object-fit: cover; background: #e2e8f0; flex-shrink: 0; display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 0.72rem; color: #dc2626; border: 1px solid #cbd5e1; }
  .f-info { flex: 1; min-width: 0; }
  .f-name { font-size: 0.8rem; font-weight: 700; color: #0f172a; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .f-meta { font-size: 0.69rem; color: var(--muted); margin-top: 1px; }
  .f-acts { display: flex; gap: 4px; flex-shrink: 0; }
  .mini-btn { border: 1px solid #cbd5e1; background: #fff; color: #1e293b; border-radius: 7px; padding: 5px 8px; font-size: 0.76rem; font-weight: 700; cursor: pointer; }
  .mini-btn.del { color: #dc2626; border-color: #fecaca; background: #fef2f2; }

  .preview-stage { background: #1e293b; border-radius: 13px; padding: 12px 10px 10px; text-align: center; }
  .spec-pill { display: inline-block; background: rgba(15,23,42,0.86); color: #f8fafc; border: 1px solid rgba(148,163,184,0.35); border-radius: 999px; padding: 4px 11px; font-size: 0.72rem; font-weight: 700; margin-bottom: 9px; max-width: 100%; line-height: 1.35; }
  .canvas-wrap { display: flex; justify-content: center; align-items: center; min-height: 210px; }
  #previewCanvas { max-width: 100%; max-height: 360px; border-radius: 4px; box-shadow: 0 10px 26px rgba(0,0,0,0.45); background: #fff; }
  .empty-preview { color: #cbd5e1; font-size: 0.82rem; padding: 36px 16px; border: 1.5px dashed #475569; border-radius: 10px; width: 100%; line-height: 1.5; }
  .empty-preview b { color: #38bdf8; display: block; font-size: 0.94rem; margin-bottom: 4px; }

  .preview-controls { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; margin-top: 10px; }
  .pctrl-btn { border: 1px solid #475569; background: #334155; color: #f8fafc; border-radius: 8px; padding: 6px 10px; font-size: 0.76rem; font-weight: 700; cursor: pointer; }
  .sheet-nav { display: none; justify-content: center; align-items: center; gap: 10px; margin-top: 8px; color: #e2e8f0; font-size: 0.76rem; font-weight: 700; }

  .cat-tabs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-bottom: 10px; }
  .cat-tab { border: 1.5px solid #cbd5e1; background: #f8fafc; color: #334155; border-radius: 10px; padding: 8px 4px; font-size: 0.77rem; font-weight: 800; cursor: pointer; text-align: center; }
  .cat-tab.active { border-color: var(--accent); background: var(--accent-soft); color: #1d4ed8; }

  .layout-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 7px; margin-bottom: 12px; }
  .opt-card { border: 1.5px solid #e2e8f0; background: #fff; border-radius: 10px; padding: 9px 8px; text-align: left; cursor: pointer; }
  .opt-card.active { border-color: var(--accent); background: #eff6ff; box-shadow: 0 0 0 2px rgba(37,99,235,0.16); }
  .opt-card .ot { font-size: 0.79rem; font-weight: 800; color: #0f172a; line-height: 1.25; }
  .opt-card .os { font-size: 0.68rem; color: var(--muted); margin-top: 2px; line-height: 1.2; }

  .field-lbl { display: block; font-size: 0.78rem; font-weight: 800; color: #334155; margin: 10px 0 6px; }
  .chip-row { display: grid; grid-template-columns: repeat(2, 1fr); gap: 6px; }
  .chip { border: 1.5px solid #cbd5e1; background: #fff; color: #1e293b; border-radius: 9px; padding: 8px 6px; font-size: 0.76rem; font-weight: 700; cursor: pointer; text-align: center; }
  .chip.active { border-color: var(--accent); background: #2563eb; color: #fff; }
  .chip.amber.active { border-color: #d97706; background: #d97706; color: #fff; }

  .inline-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 10px; padding: 9px 10px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; }
  .inline-row .lbl { font-size: 0.8rem; font-weight: 800; color: #0f172a; }
  .inline-row .sublbl { font-size: 0.69rem; color: var(--muted); }
  .stepper { display: inline-flex; align-items: center; gap: 4px; }
  .step-b { width: 34px; height: 34px; border-radius: 8px; border: 1.5px solid #cbd5e1; background: #fff; font-size: 1.15rem; font-weight: 800; color: #0f172a; cursor: pointer; }
  .step-val { width: 42px; text-align: center; font-size: 0.96rem; font-weight: 800; color: #0f172a; border: none; background: transparent; }

  .switch { position: relative; display: inline-block; width: 46px; height: 26px; flex-shrink: 0; }
  .switch input { opacity: 0; width: 0; height: 0; }
  .slider { position: absolute; cursor: pointer; top: 0; left: 0; right: 0; bottom: 0; background-color: #cbd5e1; transition: .2s; border-radius: 999px; }
  .slider:before { position: absolute; content: ""; height: 20px; width: 20px; left: 3px; bottom: 3px; background-color: white; transition: .2s; border-radius: 50%; box-shadow: 0 1px 3px rgba(0,0,0,0.25); }
  input:checked + .slider { background-color: #16a34a; }
  input:checked + .slider:before { transform: translateX(20px); }

  .inp-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .inp { width: 100%; padding: 9px 10px; border: 1.5px solid #cbd5e1; border-radius: 9px; font-size: 0.85rem; background: #f8fafc; color: #0f172a; }
  .inp:focus { outline: none; border-color: var(--accent); background: #fff; }
  .inp.full { margin-top: 8px; }

  .order-box { background: #eff6ff; border: 1.5px solid #93c5fd; border-radius: 12px; padding: 10px 12px; margin-bottom: 10px; font-size: 0.78rem; color: #1e3a8a; line-height: 1.45; }
  .order-box b { color: #0f172a; }
  .submit-btn { width: 100%; border: none; border-radius: 12px; padding: 14px; font-size: 1rem; font-weight: 800; color: #fff; background: linear-gradient(135deg, #16a34a, #15803d); cursor: pointer; box-shadow: 0 6px 16px rgba(22,163,74,0.32); }
  .submit-btn:disabled { background: #94a3b8; box-shadow: none; cursor: not-allowed; }
  .progress-wrap { display: none; margin-top: 10px; background: #e2e8f0; border-radius: 999px; height: 10px; overflow: hidden; }
  .progress-bar { height: 100%; width: 0%; background: linear-gradient(90deg, #2563eb, #16a34a); transition: width 0.2s; }
  .status-msg { margin-top: 10px; text-align: center; font-size: 0.85rem; font-weight: 700; min-height: 18px; }

  .token-card { display: none; margin-top: 12px; background: #f0fdf4; border: 2px solid #16a34a; border-radius: 14px; padding: 14px; text-align: center; }
  .token-card .tk-num { font-size: 2rem; font-weight: 900; color: #15803d; letter-spacing: 1px; margin: 4px 0; }
  .token-card .tk-sum { font-size: 0.78rem; color: #166534; background: #dcfce7; border-radius: 9px; padding: 8px; margin: 8px 0; line-height: 1.4; }
  .token-card .new-btn { margin-top: 6px; border: 1.5px solid #16a34a; background: #fff; color: #15803d; font-weight: 800; font-size: 0.84rem; padding: 8px 16px; border-radius: 9px; cursor: pointer; }
  .footer { text-align: center; font-size: 0.71rem; color: #64748b; margin-top: 6px; line-height: 1.45; }
</style>
</head>
<body>
<div class="shell">
  <div class="brand-hdr">
    <h1>🖨️ __SHOP_NAME__</h1>
    <div class="sub">__SHOP_TAGLINE__</div>
    <div class="meta-row">
      <span class="pill-badge __STATUS_CLASS__"><span class="dot"></span> __STATUS_TEXT__</span>
      __PHONE_BADGE__
    </div>
  </div>

  <div class="card">
    <div class="step-hdr">
      <div class="step-title"><span class="step-num">1</span> Photo / PDF Select Karein</div>
      <span class="step-hint" id="fileCountHint">0 files</span>
    </div>
    <div class="pick-grid">
      <label class="pick-btn cam" for="camInput">
        <span class="ico">📷</span><span>Camera Photo</span><small>Seedha photo khichein</small>
      </label>
      <label class="pick-btn" for="galInput">
        <span class="ico">📁</span><span>Gallery / PDF</span><small>1 ya zyada files chunein</small>
      </label>
    </div>
    <input type="file" id="camInput" accept="image/*" capture="environment" style="display:none">
    <input type="file" id="galInput" accept="image/*,.pdf" multiple style="display:none">
    <div class="file-list" id="fileList"></div>
  </div>

  <div class="card">
    <div class="step-hdr">
      <div class="step-title"><span class="step-num">2</span> Live Print Preview</div>
      <span class="step-hint" id="paperHint">A4 Portrait</span>
    </div>
    <div class="preview-stage">
      <div class="spec-pill" id="liveSpecPill">📄 A4 Fit • 🎨 Original Color • 1 Copy • 1-Sided</div>
      <div class="canvas-wrap" id="canvasWrap">
        <div class="empty-preview" id="emptyPreview">
          <b>👆 Upar Photo ya PDF select karein</b>
          Yahan aapko live print sheet preview dikhega — size, angle, color/B&amp;W aur per-page layout sab pehle hi check kar sakte hain!
        </div>
        <canvas id="previewCanvas" style="display:none"></canvas>
      </div>
      <div class="sheet-nav" id="sheetNav">
        <button type="button" class="pctrl-btn" onclick="changePreviewSheet(-1)">◀ Prev</button>
        <span id="sheetCounter">Sheet 1 / 1</span>
        <button type="button" class="pctrl-btn" onclick="changePreviewSheet(1)">Next ▶</button>
      </div>
      <div class="preview-controls">
        <button type="button" class="pctrl-btn" onclick="rotateAll(-90)">↶ Rotate L</button>
        <button type="button" class="pctrl-btn" onclick="rotateAll(90)">↷ Rotate R</button>
        <button type="button" class="pctrl-btn" id="angleBadgeBtn" onclick="rotateAll(90)">Angle: 0°</button>
        <button type="button" class="pctrl-btn" id="swapBtn" onclick="swapFirstTwo()" style="display:none">⇄ Swap 1↔2</button>
      </div>
    </div>
  </div>

  <div class="card">
    <div class="step-hdr">
      <div class="step-title"><span class="step-num">3</span> Print Size, Layout &amp; Quality</div>
      <span class="step-hint">Operator baad mein bhi edit kar sakta hai</span>
    </div>
    <div class="cat-tabs">
      <button type="button" class="cat-tab active" data-cat="doc" onclick="selectCat('doc')">📄 A4 Docs</button>
      <button type="button" class="cat-tab" data-cat="id" onclick="selectCat('id')">🪪 ID &amp; PVC</button>
      <button type="button" class="cat-tab" data-cat="photo" onclick="selectCat('photo')">📸 Photos 4×6</button>
    </div>
    <div class="layout-grid" id="layoutGrid"></div>

    <span class="field-lbl">🎨 Color / B&amp;W Mode</span>
    <div class="chip-row">
      <button type="button" class="chip active" data-cm="original" onclick="setCleanMode('original')">🎨 Original Color</button>
      <button type="button" class="chip" data-cm="color_clean" onclick="setCleanMode('color_clean')">✨ Color Clean</button>
      <button type="button" class="chip" data-cm="grayscale" onclick="setCleanMode('grayscale')">🖨 Grayscale B&amp;W</button>
      <button type="button" class="chip" data-cm="bw_scan" onclick="setCleanMode('bw_scan')">⬛ Pure B&amp;W Scan</button>
    </div>

    <span class="field-lbl">📑 Print Sides (Front / Back)</span>
    <div class="chip-row">
      <button type="button" class="chip active" data-dup="single" onclick="setDuplex('single')">📄 Single Side (1-Sided)</button>
      <button type="button" class="chip amber" data-dup="both" onclick="setDuplex('both')">📑 Front &amp; Back (Both Sides)</button>
    </div>

    <div class="inline-row">
      <div><div class="lbl">🔢 Copies (Kitni Copy Chahiye)</div><div class="sublbl">1 se 50 tak set karein</div></div>
      <div class="stepper">
        <button type="button" class="step-b" onclick="stepCopies(-1)">−</button>
        <input type="number" id="copiesVal" class="step-val" value="1" min="1" max="50" readonly>
        <button type="button" class="step-b" onclick="stepCopies(1)">+</button>
      </div>
    </div>

    <div class="inline-row">
      <div><div class="lbl">✂️ Auto-Crop Camera Photo</div><div class="sublbl">Extra table / background apne aap hatayega</div></div>
      <label class="switch"><input type="checkbox" id="autoCropChk" checked onchange="renderPreview()"><span class="slider"></span></label>
    </div>
  </div>

  <div class="card">
    <div class="step-hdr">
      <div class="step-title"><span class="step-num">4</span> Details &amp; Send to Counter</div>
      <span class="step-hint">Optional</span>
    </div>
    <div class="inp-grid">
      <input type="text" id="custName" class="inp" placeholder="Aapka Naam (Optional)" maxlength="60">
      <input type="tel" id="custPhone" class="inp" placeholder="Mobile No. (Bill ke liye)" maxlength="15">
    </div>
    <input type="text" id="custNote" class="inp full" placeholder="Koi special note? (jaise: Page 2-3 only / Lamination)" maxlength="200">
    <div class="order-box" id="orderSummaryBox" style="margin-top:10px"></div>
    <button type="button" id="submitBtn" class="submit-btn" onclick="uploadFiles()">🚀 Counter par Print Bhejein</button>
    <div class="progress-wrap" id="progWrap"><div class="progress-bar" id="progBar"></div></div>
    <div class="status-msg" id="statusMsg"></div>
    <div class="token-card" id="tokenCard">
      <div style="font-size:0.86rem;font-weight:800;color:#166534;">✅ Print Order Counter par Pahunch Gaya!</div>
      <div class="tk-num" id="tokenNum">TOKEN #---</div>
      <div class="tk-sum" id="tokenSummary"></div>
      <div style="font-size:0.76rem;color:#334155;">Counter par apna <b>Token Number</b> batayein — aapki file auto-format ho chuki hai!</div>
      <button type="button" class="new-btn" onclick="resetForNewOrder()">➕ Naya Document Upload Karein</button>
    </div>
  </div>

  <div class="footer">
    🔒 100% Private 4G/5G Direct Relay • Counter download hote hi cloud se auto-delete.<br>
    __SHOP_ADDRESS__
  </div>
</div>

<script>
const UPLOAD_ENDPOINT = "__UPLOAD_ENDPOINT__";
const LAYOUTS = {
  doc: [
    { id: "a4_fit",       title: "📄 A4 Fit (1 / Page)",      sub: "Standard A4 Portrait",      paper: "A4" },
    { id: "a4_fill",      title: "📄 A4 Full Fill",           sub: "Edge-to-edge full A4",      paper: "A4" },
    { id: "a4_landscape", title: "🖼 A4 Landscape",           sub: "Horizontal wide A4",        paper: "A4_LANDSCAPE" },
    { id: "a4_2up",       title: "📑 2 per Page (A4)",        sub: "Ek A4 par 2 pages/photos",  paper: "A4" },
    { id: "a4_4up",       title: "🔲 4 per Page (A4)",        sub: "Ek A4 par 4 mini pages",    paper: "A4" }
  ],
  id: [
    { id: "id_front_back_side", title: "🪪 ID Side-by-Side",  sub: "Front & Back ek line mein", paper: "A4" },
    { id: "id_front_back_top",  title: "🪪 ID Top & Bottom",  sub: "Upar Front, neeche Back",   paper: "A4" },
    { id: "pvc_card",           title: "💳 PVC Plastic Card", sub: "CR80 600 DPI PVC Print",    paper: "CR80_PVC" },
    { id: "id_single",          title: "🪪 Single ID Card",   sub: "1 CR80 Card A4 par",        paper: "A4" },
    { id: "id_4_grid",          title: "🪪 4 IDs / Page",     sub: "2×2 grid ek A4 par",        paper: "A4" },
    { id: "id_8_grid",          title: "🪪 8 IDs / Page",     sub: "2×4 grid ek A4 par",        paper: "A4" }
  ],
  photo: [
    { id: "passport_4x6_10", title: "📸 Passport (10 Pics)",  sub: "4×6\" glossy sheet (5×2)",  paper: "4x6" },
    { id: "passport_4x6_8",  title: "📸 Passport (8 Large)",  sub: "4×6\" glossy sheet (4×2)",  paper: "4x6" },
    { id: "joint_4x6_4",     title: "💑 Joint 2×3\" (4 Pics)",sub: "4×6\" par 4 joint photos",  paper: "4x6" },
    { id: "photo_4x6_full",  title: "🖼 4×6\" Full Photo",    sub: "1 bada 4×6\" photo print",  paper: "4x6" }
  ]
};
const CLEAN_LABELS = { original: "🎨 Original Color", color_clean: "✨ Color Clean", grayscale: "🖨 Grayscale B&W", bw_scan: "⬛ Pure B&W Scan" };
let state = { cat: "doc", printType: "a4_fit", cleanMode: "original", duplex: "single", globalRot: 0, copies: 1, sheetIdx: 0, items: [] };

function findLayoutObj(id) { for (const k of Object.keys(LAYOUTS)) { const f = LAYOUTS[k].find(x => x.id === id); if (f) return f; } return LAYOUTS.doc[0]; }
function selectCat(cat) {
  state.cat = cat;
  document.querySelectorAll('.cat-tab').forEach(b => b.classList.toggle('active', b.dataset.cat === cat));
  const curList = LAYOUTS[cat] || LAYOUTS.doc;
  if (!curList.some(x => x.id === state.printType)) state.printType = curList[0].id;
  renderLayoutCards(); state.sheetIdx = 0; renderPreview();
}
function renderLayoutCards() {
  const list = LAYOUTS[state.cat] || LAYOUTS.doc;
  document.getElementById('layoutGrid').innerHTML = list.map(o =>
    `<button type="button" class="opt-card ${o.id === state.printType ? 'active' : ''}" onclick="setPrintType('${o.id}')"><div class="ot">${o.title}</div><div class="os">${o.sub}</div></button>`
  ).join('');
}
function setPrintType(id) { state.printType = id; state.sheetIdx = 0; renderLayoutCards(); renderPreview(); }
function setCleanMode(cm) { state.cleanMode = cm; document.querySelectorAll('[data-cm]').forEach(b => b.classList.toggle('active', b.dataset.cm === cm)); renderPreview(); }
function setDuplex(d) { state.duplex = d; document.querySelectorAll('[data-dup]').forEach(b => b.classList.toggle('active', b.dataset.dup === d)); renderPreview(); }
function stepCopies(delta) { state.copies = Math.max(1, Math.min(50, state.copies + delta)); document.getElementById('copiesVal').value = state.copies; updateSummaryUI(); }
function rotateAll(delta) { state.globalRot = (state.globalRot + delta + 360) % 360; document.getElementById('angleBadgeBtn').textContent = `Angle: ${state.globalRot}°`; renderPreview(); }
function rotateItem(idx) { if (!state.items[idx]) return; state.items[idx].rot = (state.items[idx].rot + 90) % 360; renderFileList(); renderPreview(); }
function swapFirstTwo() { if (state.items.length < 2) return; const t = state.items[0]; state.items[0] = state.items[1]; state.items[1] = t; renderFileList(); renderPreview(); }
function removeItem(idx) { const it = state.items[idx]; if (it && it.thumbUrl) { try { URL.revokeObjectURL(it.thumbUrl); } catch(e) {} } state.items.splice(idx, 1); state.sheetIdx = 0; renderFileList(); renderPreview(); }
function addPickedFiles(fileList) {
  for (const f of Array.from(fileList || [])) {
    if (state.items.length >= 25) break;
    const isPdf = (f.type === 'application/pdf') || f.name.toLowerCase().endsWith('.pdf');
    const item = { file: f, name: f.name || 'photo.jpg', size: f.size, isPdf, img: null, thumbUrl: '', rot: 0 };
    if (!isPdf) {
      const url = URL.createObjectURL(f); item.thumbUrl = url;
      const im = new Image(); im.onload = () => { item.img = im; renderPreview(); }; im.src = url;
    }
    state.items.push(item);
  }
  renderFileList(); renderPreview();
}
document.getElementById('camInput').addEventListener('change', e => { addPickedFiles(e.target.files); e.target.value = ''; });
document.getElementById('galInput').addEventListener('change', e => { addPickedFiles(e.target.files); e.target.value = ''; });
function escHtml(s) { return String(s || '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }
function renderFileList() {
  const box = document.getElementById('fileList');
  document.getElementById('fileCountHint').textContent = `${state.items.length} file${state.items.length === 1 ? '' : 's'}`;
  document.getElementById('swapBtn').style.display = state.items.length >= 2 ? 'inline-block' : 'none';
  if (!state.items.length) { box.innerHTML = ''; return; }
  box.innerHTML = state.items.map((it, i) => {
    const kb = Math.max(1, Math.round(it.size / 1024));
    const szTxt = kb >= 1024 ? (kb/1024).toFixed(1) + ' MB' : kb + ' KB';
    const roleTag = (state.items.length === 2 && (state.printType.startsWith('id_') || state.printType === 'pvc_card')) ? (i === 0 ? ' • FRONT' : ' • BACK') : ` • #${i+1}`;
    const rotTxt = it.rot ? ` • ↻${it.rot}°` : '';
    const thumb = it.isPdf ? `<div class="f-thumb">PDF</div>` : `<img class="f-thumb" src="${it.thumbUrl}" style="transform:rotate(${it.rot}deg)">`;
    return `<div class="file-row">${thumb}<div class="f-info"><div class="f-name">${escHtml(it.name)}</div><div class="f-meta">${szTxt}${roleTag}${rotTxt}</div></div><div class="f-acts"><button type="button" class="mini-btn" onclick="rotateItem(${i})">↻90°</button><button type="button" class="mini-btn del" onclick="removeItem(${i})">✕</button></div></div>`;
  }).join('');
}
function changePreviewSheet(delta) { const s = buildSheetGroups(); if (!s.length) return; state.sheetIdx = (state.sheetIdx + delta + s.length) % s.length; renderPreview(); }
function buildSheetGroups() {
  const items = state.items; if (!items.length) return [];
  const pt = state.printType;
  if (pt === 'a4_2up') { if (items.length === 1) return [[items[0], items[0]]]; const g = []; for (let i = 0; i < items.length; i += 2) g.push(items.slice(i, i + 2)); return g; }
  if (pt === 'a4_4up') { if (items.length === 1) return [[items[0], items[0], items[0], items[0]]]; if (items.length === 2) return [[items[0], items[1], items[0], items[1]]]; const g = []; for (let i = 0; i < items.length; i += 4) g.push(items.slice(i, i + 4)); return g; }
  if (pt === 'id_front_back_side' || pt === 'id_front_back_top' || pt === 'pvc_card') { const g = []; for (let i = 0; i < items.length; i += 2) g.push(items.slice(i, i + 2)); return g; }
  if (pt === 'id_4_grid' || pt === 'id_8_grid') return [items];
  return items.map(it => [it]);
}
function drawItemInRect(ctx, item, x, y, w, h, mode) {
  const totalRot = ((item.rot || 0) + state.globalRot) % 360;
  ctx.save(); ctx.beginPath(); ctx.rect(x, y, w, h); ctx.clip();
  if (item.isPdf || !item.img) {
    ctx.translate(x + w/2, y + h/2); ctx.rotate(totalRot * Math.PI / 180);
    const rw = (totalRot % 180 === 90) ? h : w, rh = (totalRot % 180 === 90) ? w : h;
    ctx.fillStyle = (state.cleanMode === 'bw_scan' || state.cleanMode === 'grayscale') ? '#f1f5f9' : '#fef2f2';
    ctx.fillRect(-rw/2 + 2, -rh/2 + 2, rw - 4, rh - 4);
    ctx.strokeStyle = '#94a3b8'; ctx.lineWidth = 1.5; ctx.strokeRect(-rw/2 + 2, -rh/2 + 2, rw - 4, rh - 4);
    ctx.fillStyle = (state.cleanMode === 'bw_scan' || state.cleanMode === 'grayscale') ? '#1e293b' : '#dc2626';
    ctx.font = `bold ${Math.max(11, Math.min(20, rw * 0.14))}px system-ui`; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(item.isPdf ? '📄 PDF' : '⏳', 0, -rh * 0.12);
    ctx.fillStyle = '#334155'; ctx.font = `600 ${Math.max(9, Math.min(13, rw * 0.075))}px system-ui`;
    ctx.fillText(item.name.length > 20 ? item.name.slice(0, 18) + '…' : item.name, 0, rh * 0.08);
    ctx.fillStyle = '#cbd5e1'; for (let li = 0; li < 3; li++) ctx.fillRect(-rw * 0.3, rh * (0.2 + li * 0.07), rw * (0.6 - li * 0.08), 3);
    ctx.restore(); return;
  }
  const im = item.img, rot90 = (totalRot % 180 === 90);
  const effW = rot90 ? im.naturalHeight : im.naturalWidth, effH = rot90 ? im.naturalWidth : im.naturalHeight;
  let drawW, drawH;
  if (mode === 'fill') { drawW = w; drawH = h; }
  else if (mode === 'cover') { const sc = Math.max(w / effW, h / effH); drawW = effW * sc; drawH = effH * sc; }
  else { const sc = Math.min(w / effW, h / effH); drawW = effW * sc; drawH = effH * sc; }
  ctx.translate(x + w/2, y + h/2); ctx.rotate(totalRot * Math.PI / 180);
  const iw = rot90 ? drawH : drawW, ih = rot90 ? drawW : drawH;
  ctx.drawImage(im, -iw/2, -ih/2, iw, ih); ctx.restore();
}
function applyCanvasColorFilter(canvas, ctx, cleanMode) {
  if (cleanMode === 'original') return;
  try {
    const imgData = ctx.getImageData(0, 0, canvas.width, canvas.height), d = imgData.data;
    for (let i = 0; i < d.length; i += 4) {
      const r = d[i], g = d[i+1], b = d[i+2];
      if (cleanMode === 'grayscale') { let v = 0.299*r + 0.587*g + 0.114*b; v = Math.min(255, Math.max(0, (v-128)*1.15 + 134)); d[i]=d[i+1]=d[i+2]=v; }
      else if (cleanMode === 'bw_scan') { let v = 0.299*r + 0.587*g + 0.114*b; v = v > 158 ? 255 : (v < 92 ? 12 : Math.min(255, Math.max(0, (v-125)*3.1 + 128))); d[i]=d[i+1]=d[i+2]=v; }
      else if (cleanMode === 'color_clean') { d[i]=Math.min(255,Math.max(0,(r-122)*1.10+132)); d[i+1]=Math.min(255,Math.max(0,(g-122)*1.10+132)); d[i+2]=Math.min(255,Math.max(0,(b-122)*1.10+132)); }
    }
    ctx.putImageData(imgData, 0, 0);
  } catch (e) {}
}
function drawCutRect(ctx, x, y, w, h, dashed) { ctx.save(); ctx.strokeStyle = '#94a3b8'; ctx.lineWidth = 1.2; if (dashed) ctx.setLineDash([4, 3]); ctx.strokeRect(x, y, w, h); ctx.restore(); }
function updateSummaryUI() {
  const lo = findLayoutObj(state.printType), cmLbl = CLEAN_LABELS[state.cleanMode] || state.cleanMode;
  const dupLbl = state.duplex === 'both' ? '📑 Both Sides (Duplex)' : '📄 1-Sided';
  const angTxt = state.globalRot ? ` • ↻${state.globalRot}°` : '';
  const sheets = buildSheetGroups(), sheetCount = Math.max(1, sheets.length);
  document.getElementById('paperHint').textContent = lo.paper.replace('_', ' ');
  document.getElementById('liveSpecPill').textContent = `${lo.title} • ${cmLbl}${angTxt} • ${state.copies}x • ${state.duplex === 'both' ? 'Both Sides' : '1-Sided'}`;
  const cropTxt = document.getElementById('autoCropChk').checked ? 'ON' : 'OFF';
  document.getElementById('orderSummaryBox').innerHTML =
    `<b>📋 Print Order Summary:</b><br>• Files: <b>${state.items.length}</b> (${state.items.length ? sheetCount + ' sheet' + (sheetCount>1?'s':'') : 'no file yet'}) &nbsp;|&nbsp; Copies: <b>${state.copies}</b><br>• Layout: <b>${lo.title}</b> (${lo.paper.replace('_',' ')})<br>• Quality: <b>${cmLbl}</b> &nbsp;|&nbsp; Sides: <b>${dupLbl}</b><br>• Angle: <b>${state.globalRot}°</b> &nbsp;|&nbsp; Auto-Crop: <b>${cropTxt}</b>`;
}
function renderPreview() {
  updateSummaryUI();
  const canvas = document.getElementById('previewCanvas'), empty = document.getElementById('emptyPreview'), nav = document.getElementById('sheetNav');
  const sheets = buildSheetGroups();
  if (!sheets.length) { canvas.style.display = 'none'; empty.style.display = 'block'; nav.style.display = 'none'; return; }
  empty.style.display = 'none'; canvas.style.display = 'block';
  if (state.sheetIdx >= sheets.length) state.sheetIdx = 0;
  nav.style.display = sheets.length > 1 ? 'flex' : 'none';
  document.getElementById('sheetCounter').textContent = `Sheet ${state.sheetIdx + 1} / ${sheets.length}`;
  const group = sheets[state.sheetIdx], pt = state.printType;
  let W = 360, H = 509;
  if (pt === 'a4_landscape') { W = 480; H = 340; }
  else if (pt === 'passport_4x6_10' || pt === 'passport_4x6_8' || pt === 'joint_4x6_4' || pt === 'photo_4x6_full') { W = 450; H = 300; }
  else if (pt === 'pvc_card') { W = 440; H = 300; }
  canvas.width = W; canvas.height = H;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = pt === 'pvc_card' ? '#e2e8f0' : '#ffffff'; ctx.fillRect(0, 0, W, H);
  if (pt === 'a4_fit' || pt === 'a4_landscape') { const m = 20; drawItemInRect(ctx, group[0], m, m, W - m*2, H - m*2, 'fit'); }
  else if (pt === 'a4_fill') { drawItemInRect(ctx, group[0], 0, 0, W, H, 'fill'); }
  else if (pt === 'a4_2up') {
    const m = 18, gap = 14, ch = (H - m*2 - gap) / 2, cw = W - m*2;
    group.slice(0, 2).forEach((it, idx) => { const cy = m + idx * (ch + gap); drawItemInRect(ctx, it, m, cy, cw, ch, 'fit'); drawCutRect(ctx, m, cy, cw, ch, true); });
    ctx.strokeStyle = '#cbd5e1'; ctx.setLineDash([5, 4]); ctx.beginPath(); ctx.moveTo(10, H/2); ctx.lineTo(W-10, H/2); ctx.stroke(); ctx.setLineDash([]);
  } else if (pt === 'a4_4up') {
    const m = 16, gap = 12, cw = (W - m*2 - gap) / 2, ch = (H - m*2 - gap) / 2;
    group.slice(0, 4).forEach((it, idx) => { const r = Math.floor(idx/2), c = idx%2, cx = m + c*(cw+gap), cy = m + r*(ch+gap); drawItemInRect(ctx, it, cx, cy, cw, ch, 'fit'); drawCutRect(ctx, cx, cy, cw, ch, true); });
  } else if (pt === 'id_front_back_side') {
    const cw = 147, ch = 93, gap = 18, sx = (W - (cw*2 + gap)) / 2, sy = 62;
    group.slice(0, 2).forEach((it, idx) => { const cx = sx + idx*(cw+gap); drawItemInRect(ctx, it, cx, sy, cw, ch, 'fit'); drawCutRect(ctx, cx, sy, cw, ch, false); });
  } else if (pt === 'id_front_back_top') {
    const cw = 154, ch = 97, gap = 18, cx = (W - cw) / 2, sy = 42;
    group.slice(0, 2).forEach((it, idx) => { const cy = sy + idx*(ch+gap); drawItemInRect(ctx, it, cx, cy, cw, ch, 'fit'); drawCutRect(ctx, cx, cy, cw, ch, false); });
  } else if (pt === 'id_single') {
    const cw = 154, ch = 97, cx = (W - cw) / 2, cy = 66; drawItemInRect(ctx, group[0], cx, cy, cw, ch, 'fit'); drawCutRect(ctx, cx, cy, cw, ch, false);
  } else if (pt === 'id_4_grid' || pt === 'id_8_grid') {
    const cols = 2, rows = pt === 'id_4_grid' ? 2 : 4, cw = 146, ch = 92;
    const mx = (W - cols*cw)/(cols+1), my = (H - rows*ch)/(rows+1), total = cols*rows;
    let expanded = [...group];
    if (expanded.length === 1) expanded = Array(total).fill(expanded[0]);
    else if (expanded.length === 2) { expanded = []; for (let i = 0; i < total; i++) expanded.push(group[i % 2]); }
    expanded.slice(0, total).forEach((it, idx) => { const r = Math.floor(idx/cols), c = idx%cols, cx = mx + c*(cw+mx), cy = my + r*(ch+my); drawItemInRect(ctx, it, cx, cy, cw, ch, 'fit'); drawCutRect(ctx, cx, cy, cw, ch, false); });
  } else if (pt === 'pvc_card') {
    const cw = 196, ch = 124, gap = 16, sx = (W - (cw*2 + gap))/2, sy = (H - ch)/2 + 8;
    for (let idx = 0; idx < 2; idx++) {
      const cx = sx + idx*(cw+gap); ctx.fillStyle = '#fff'; ctx.fillRect(cx, sy, cw, ch);
      if (group[idx]) drawItemInRect(ctx, group[idx], cx, sy, cw, ch, 'fit');
      else { ctx.fillStyle = '#64748b'; ctx.font = '700 11px system-ui'; ctx.textAlign = 'center'; ctx.fillText(idx===0?'FRONT PVC':'Auto Back / 2nd Photo', cx+cw/2, sy+ch/2); }
      ctx.strokeStyle = '#1e293b'; ctx.lineWidth = 2; ctx.strokeRect(cx, sy, cw, ch);
      ctx.fillStyle = '#0f172a'; ctx.font = 'bold 11px system-ui'; ctx.textAlign = 'center';
      ctx.fillText(idx===0?'💳 PVC FRONT (CR80 600 DPI)':'💳 PVC BACK (CR80 600 DPI)', cx+cw/2, sy-10);
    }
  } else if (pt === 'passport_4x6_10' || pt === 'passport_4x6_8' || pt === 'joint_4x6_4') {
    let cols = 5, rows = 2, pw = 80, ph = 104, gx = 6, gy = 14;
    if (pt === 'passport_4x6_8') { cols = 4; rows = 2; pw = 98; ph = 126; gx = 10; gy = 14; }
    if (pt === 'joint_4x6_4')    { cols = 2; rows = 2; pw = 204; ph = 136; gx = 12; gy = 10; }
    const gw = cols*pw + (cols-1)*gx, gh = rows*ph + (rows-1)*gy, sx = (W-gw)/2, sy = (H-gh)/2;
    for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) { const px = sx + c*(pw+gx), py = sy + r*(ph+gy); drawItemInRect(ctx, group[0], px, py, pw, ph, 'cover'); drawCutRect(ctx, px, py, pw, ph, false); }
  } else if (pt === 'photo_4x6_full') {
    const m = 8; drawItemInRect(ctx, group[0], m, m, W - m*2, H - m*2, 'fit'); drawCutRect(ctx, m, m, W - m*2, H - m*2, false);
  }
  applyCanvasColorFilter(canvas, ctx, state.cleanMode);
  ctx.fillStyle = 'rgba(15,23,42,0.72)'; ctx.fillRect(W - 86, H - 20, 82, 16);
  ctx.fillStyle = '#fff'; ctx.font = 'bold 9px system-ui'; ctx.textAlign = 'center';
  ctx.fillText(findLayoutObj(pt).paper.replace('_', ' '), W - 45, H - 9);
}
function uploadFiles() {
  const statusEl = document.getElementById('statusMsg'), btn = document.getElementById('submitBtn');
  if (!state.items.length) { statusEl.style.color = '#dc2626'; statusEl.textContent = 'Pehle kam se kam 1 Photo ya PDF select karein!'; return; }
  const lo = findLayoutObj(state.printType), fd = new FormData(), perFileRots = [];
  for (const it of state.items) { fd.append('files', it.file, it.name); perFileRots.push(it.rot || 0); }
  fd.append('cust_name', document.getElementById('custName').value.trim());
  fd.append('cust_phone', document.getElementById('custPhone').value.trim());
  fd.append('cust_note', document.getElementById('custNote').value.trim());
  fd.append('print_type', state.printType);
  fd.append('clean_mode', state.cleanMode);
  fd.append('rotation_deg', String(state.globalRot));
  fd.append('file_rotations', JSON.stringify(perFileRots));
  fd.append('duplex', state.duplex);
  fd.append('auto_crop', document.getElementById('autoCropChk').checked ? '1' : '0');
  fd.append('swap_order', '0');
  fd.append('copies', String(state.copies));
  fd.append('paper_size', lo.paper);
  btn.disabled = true; btn.textContent = '⏳ Uploading...';
  const pw = document.getElementById('progWrap'), pb = document.getElementById('progBar');
  pw.style.display = 'block'; pb.style.width = '10%';
  statusEl.style.color = '#2563eb'; statusEl.textContent = 'Files aur print settings counter par bheji ja rahi hain...';
  const xhr = new XMLHttpRequest();
  xhr.open('POST', UPLOAD_ENDPOINT, true);
  xhr.upload.onprogress = e => { if (e.lengthComputable) pb.style.width = Math.min(95, Math.round((e.loaded / e.total) * 100)) + '%'; };
  xhr.onload = () => {
    btn.disabled = false; btn.textContent = '🚀 Counter par Print Bhejein'; pb.style.width = '100%';
    try {
      const data = JSON.parse(xhr.responseText || '{}');
      if (xhr.status >= 200 && xhr.status < 300 && data.success) {
        statusEl.textContent = ''; pw.style.display = 'none';
        const tc = document.getElementById('tokenCard'); tc.style.display = 'block';
        document.getElementById('tokenNum').textContent = `TOKEN #${data.token}`;
        document.getElementById('tokenSummary').innerHTML = `<b>${data.count || state.items.length} file(s)</b> uploaded!<br>` + escHtml(data.summary || `${lo.title} • ${CLEAN_LABELS[state.cleanMode]} • ${state.copies}x Copy`);
        tc.scrollIntoView({ behavior: 'smooth', block: 'center' });
      } else { statusEl.style.color = '#dc2626'; statusEl.textContent = '❌ Error: ' + (data.error || 'Upload fail ho gaya.'); }
    } catch (err) { statusEl.style.color = '#dc2626'; statusEl.textContent = '❌ Server response error.'; }
  };
  xhr.onerror = () => { btn.disabled = false; btn.textContent = '🚀 Counter par Print Bhejein'; pw.style.display = 'none'; statusEl.style.color = '#dc2626'; statusEl.textContent = '❌ Network error!'; };
  xhr.send(fd);
}
function resetForNewOrder() {
  for (const it of state.items) { if (it.thumbUrl) { try { URL.revokeObjectURL(it.thumbUrl); } catch(e) {} } }
  state.items = []; state.globalRot = 0; state.copies = 1; state.sheetIdx = 0;
  document.getElementById('copiesVal').value = 1; document.getElementById('angleBadgeBtn').textContent = 'Angle: 0°';
  document.getElementById('custNote').value = ''; document.getElementById('tokenCard').style.display = 'none';
  document.getElementById('statusMsg').textContent = ''; renderFileList(); renderPreview(); window.scrollTo({ top: 0, behavior: 'smooth' });
}
renderLayoutCards(); renderPreview();
</script>
</body>
</html>
"""


def _render_relay_portal(system_id, shop_name, shop_address, shop_phone, is_online):
    phone_badge = ""
    if str(shop_phone or "").strip():
        phone_badge = f'<span class="pill-badge">📞 {_html.escape(str(shop_phone).strip())}</span>'
    status_txt = (
        f"Counter Online ({system_id}) • Instant 4G/5G Print"
        if is_online
        else f"Counter Queued ({system_id}) — PC khulte hi print aa jayega"
    )
    page = MOBILE_UPLOAD_HTML
    page = page.replace("__SHOP_NAME__", _html.escape(str(shop_name or "CSC / e-Mitra Print Center")))
    page = page.replace("__SHOP_TAGLINE__", _html.escape(str(shop_address or "Direct Self-Service Print Counter")))
    page = page.replace("__SHOP_ADDRESS__", _html.escape(str(shop_address or "")))
    page = page.replace("__STATUS_CLASS__", "pill-online" if is_online else "pill-offline")
    page = page.replace("__STATUS_TEXT__", _html.escape(status_txt))
    page = page.replace("__PHONE_BADGE__", phone_badge)
    page = page.replace("__UPLOAD_ENDPOINT__", f"/upload/{_html.escape(system_id)}")
    return page


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"ok": True, "shops": len(_SHOPS), "version": "2.3", "ts": int(time.time())})


@app.route("/", methods=["GET"])
def home():
    return "<h3>CSC / e-Mitra Pro Suite — Permanent Static Public QR Relay Server (v2.3)</h3><p>Scan your shop's permanent QR code (/s/CSC-XXXXXXXX) to upload and configure your print live.</p>"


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

    return _render_relay_portal(
        system_id=sid,
        shop_name=shop.get("shop_name") or "CSC / e-Mitra Print Center",
        shop_address=shop.get("shop_address") or "Direct Document Counter",
        shop_phone=shop.get("shop_phone") or "",
        is_online=is_online,
    )


@app.route("/upload/<system_id>", methods=["POST"])
def upload_for_shop(system_id):
    sid = _safe_id(system_id)
    files = request.files.getlist("files") or request.files.getlist("doc")
    if not sid or not files:
        return jsonify({"success": False, "error": "No files"}), 400

    prefs = _sanitize_print_prefs(request.form)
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
        job_rec = {
            "job_id": job_id,
            "token": tok,
            "files": saved,
            "created_ts": time.time(),
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        job_rec.update(prefs)
        _JOBS.setdefault(sid, {})[job_id] = job_rec

    return jsonify({
        "success": True,
        "token": tok,
        "count": len(saved),
        "summary": _format_summary(prefs),
    })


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
