"""Local web dashboard (http://127.0.0.1:<port>, reachable only from this computer)."""
from __future__ import annotations

import collections
import csv
import logging
import os
import re
from datetime import datetime
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from . import __version__, autostart, config, engine as cs
from .runtime import LOG_LINES, Engine, reveal

log = logging.getLogger("casorter")
ENGINE: Engine = None  # set by create_app()

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def read_register() -> list[dict]:
    if not cs.REGISTER_CSV.exists():
        return []
    with cs._csv_lock, cs.REGISTER_CSV.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_register(rows: list[dict]) -> None:
    tmp = cs.REGISTER_CSV.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cs.CSV_HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in cs.CSV_HEADER})
    os.replace(tmp, cs.REGISTER_CSV)


def safe_path(p: str) -> Path:
    """Resolve a path and refuse anything outside the firm drive."""
    path = Path(p).expanduser().resolve()
    root = cs.FIRM_ROOT.resolve()
    if path != root and root not in path.parents:
        abort(403)
    return path


def clients() -> list[str]:
    names = set()
    for base in (cs.INTAKE_DIR, cs.RECORDS_DIR):
        if base.exists():
            names |= {d.name for d in base.iterdir() if d.is_dir() and not d.name.startswith(".")}
    return sorted(names)


def pending_intake() -> list[dict]:
    out = []
    if cs.INTAKE_DIR.exists():
        for p in sorted(cs.INTAKE_DIR.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                c = cs.client_for(p)
                out.append({
                    "client": c or "(no client folder - ignored)",
                    "name": p.name, "path": str(p),
                    "supported": p.suffix.lower() in cs.SUPPORTED_EXT and bool(c),
                })
    return out


def review_items() -> list[dict]:
    by_path = {r["saved_path"]: r for r in read_register()}
    items = []
    for d in sorted(cs.RECORDS_DIR.glob(f"*/{cs.FINANCIAL_YEAR}/{cs.REVIEW_FOLDER}")):
        for p in sorted(d.iterdir()):
            if p.is_file() and not p.name.startswith("."):
                r = by_path.get(str(p), {})
                guess = re.search(r"guess: (.+)\)$", r.get("category", ""))
                items.append({
                    "client": d.parent.parent.name, "name": p.name, "path": str(p),
                    "guess": guess.group(1) if guess else "",
                    "confidence": r.get("confidence", ""), "timestamp": r.get("timestamp", ""),
                    "validation": r.get("validation", ""),
                })
    return items


def file_document(src: Path, category: str) -> dict:
    """Manually file a document into a category (from Needs_Review or anywhere in records)."""
    if category not in cs.CATEGORIES:
        raise ValueError("unknown category")
    rel = src.relative_to(cs.RECORDS_DIR.resolve())
    client = rel.parts[0]
    gstins, inv_date, total = [], "", ""
    if category in cs.INVOICE_CATEGORIES and ENGINE.sorter:
        try:
            text, _ = cs.extract_text(src, ENGINE.sorter.ocr)
            gstins = cs.extract_gstins(text)
            inv_date = cs.extract_invoice_date(text)
            total = cs.extract_total_amount(text)
        except Exception as exc:
            log.warning("Could not re-read %s for invoice fields: %s", src.name, exc)
    dest = cs.safe_move(src, cs.RECORDS_DIR / client / cs.FINANCIAL_YEAR / cs.CATEGORIES[category][0])
    new = {
        "category": f"{category} (manual)", "confidence": "manual",
        "gstins_found": ";".join(gstins), "invoice_date": inv_date, "total_amount": total,
        "saved_path": str(dest), "validation": "info: filed manually from the dashboard",
    }
    with cs._csv_lock:
        rows = read_register_unlocked()
        hit = False
        for r in rows:
            if r.get("saved_path") == str(src):
                r.update(new)
                hit = True
        if not hit:
            rows.append({"timestamp": datetime.now().isoformat(timespec="seconds"),
                         "client": client, "filename": src.name, **new})
        write_register(rows)
    log.info("%s | %s | filed manually as %s -> %s", client, src.name, category, dest)
    return {"saved_path": str(dest), **new}


def read_register_unlocked() -> list[dict]:
    if not cs.REGISTER_CSV.exists():
        return []
    with cs.REGISTER_CSV.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# --------------------------------------------------------------------------- #
# Web app
# --------------------------------------------------------------------------- #
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024


def create_app(engine: Engine) -> Flask:
    global ENGINE
    ENGINE = engine
    return app


@app.get("/")
def index():
    return send_file(config.resource_path("casorter/static/dashboard.html"))


@app.get("/api/status")
def status():
    rows = read_register()
    today = datetime.now().strftime("%Y-%m-%d")
    by_cat = collections.Counter()
    by_client = collections.defaultdict(lambda: collections.Counter())
    for r in rows:
        cat = r["category"]
        key = "Needs_Review" if cat.startswith("Needs_Review") else cat.replace(" (manual)", "")
        by_cat[key] += 1
        by_client[r["client"]][key] += 1
    review = review_items()
    return jsonify({
        "engine": {"state": ENGINE.state, "error": ENGINE.error, "ocr": ENGINE.ocr_name,
                   "watching": ENGINE.watching, "busy": ENGINE.busy, "version": __version__,
                   "model": ENGINE.laya_name or "loading", "threshold": cs.CONFIDENCE_THRESHOLD,
                   "fy": cs.FY_LABEL, "setup_done": bool(ENGINE.settings.get("setup_done"))},
        "paths": {"firm": str(cs.FIRM_ROOT), "intake": str(cs.INTAKE_DIR), "records": str(cs.RECORDS_DIR),
                  "register": str(cs.REGISTER_CSV)},
        "totals": {"processed": len(rows), "today": sum(r["timestamp"].startswith(today) for r in rows),
                   "review": len(review), "pending": len(pending_intake()),
                   "warnings": sum(1 for r in rows if "warn:" in (r.get("validation") or "")
                                   and not r["category"].startswith("Needs_Review")),
                   "auto_filed": sum(1 for r in rows if not r["category"].startswith("Needs_Review")
                                     and "(manual)" not in r["category"])},
        "by_category": [{"category": c, "count": by_cat.get(c, 0)} for c in list(cs.CATEGORIES) + ["Needs_Review"]],
        "by_client": [{"client": c, "total": sum(v.values()), "review": v.get("Needs_Review", 0)}
                      for c, v in sorted(by_client.items())],
        "categories": list(cs.CATEGORIES),
        "gstin_check": cs.GSTIN_CHECK_MODE,
        "clients": clients(),
        "recent": rows[-8:][::-1],
    })


@app.get("/api/logs")
def logs():
    after = int(request.args.get("after", 0))
    return jsonify([l for l in LOG_LINES if l["id"] > after])


@app.post("/api/watch/<action>")
def watch(action):
    if action == "start":
        ENGINE.start_watch()
        ENGINE.process_now()
    elif action == "stop":
        ENGINE.stop_watch()
    else:
        abort(404)
    return jsonify({"watching": ENGINE.watching})


@app.post("/api/process")
def process():
    return jsonify({"queued": ENGINE.process_now()})


@app.get("/api/register")
def register():
    q = (request.args.get("q") or "").lower()
    client = request.args.get("client") or ""
    cat = request.args.get("category") or ""
    rows = read_register()[::-1]
    out = []
    for r in rows:
        if client and r["client"] != client:
            continue
        if cat == "Needs_Review" and not r["category"].startswith("Needs_Review"):
            continue
        if cat and cat != "Needs_Review" and r["category"].replace(" (manual)", "") != cat:
            continue
        if q and q not in " ".join(r.values()).lower():
            continue
        out.append(r)
    return jsonify(out)


@app.get("/api/register.csv")
def register_csv():
    if not cs.REGISTER_CSV.exists():
        abort(404)
    return send_file(cs.REGISTER_CSV, as_attachment=True,
                     download_name=f"invoice_register_{datetime.now():%Y%m%d}.csv")


@app.get("/api/review")
def review():
    return jsonify(review_items())


@app.post("/api/review/file")
def review_file():
    data = request.get_json(force=True)
    src = safe_path(data["path"])
    if not src.exists():
        return jsonify({"error": "File no longer exists"}), 404
    try:
        return jsonify(file_document(src, data["category"]))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


def requeue(src: Path) -> Path:
    """Send a filed document back through the sorter (from the client folder it was dropped in)."""
    client = src.relative_to(cs.RECORDS_DIR.resolve()).parts[0]
    dest = cs.safe_move(src, cs.INTAKE_DIR / client)
    with cs._csv_lock:
        rows = [r for r in read_register_unlocked() if r.get("saved_path") != str(src)]
        write_register(rows)
    if not ENGINE.watching:
        ENGINE.submit(dest)
    return dest


@app.post("/api/review/retry")
def review_retry():
    """Send a Needs_Review file back through the sorter (e.g. after adding a client GSTIN)."""
    src = safe_path(request.get_json(force=True)["path"])
    return jsonify({"requeued": str(requeue(src))})


@app.post("/api/review/retry_all")
def review_retry_all():
    done = []
    for item in review_items():
        try:
            done.append(str(requeue(safe_path(item["path"]))))
        except Exception as exc:
            log.warning("Could not re-sort %s: %s", item["name"], exc)
    log.info("Re-sorting %d document(s) from Needs review", len(done))
    return jsonify({"requeued": len(done)})


@app.get("/api/pending")
def pending():
    return jsonify(pending_intake())


@app.get("/api/file")
def file():
    p = safe_path(request.args["path"])
    if not p.is_file():
        abort(404)
    return send_file(p)


@app.post("/api/open")
def open_in_finder():
    p = safe_path(request.get_json(force=True)["path"])
    reveal(p)
    return jsonify({"ok": True})


@app.post("/api/upload")
def upload():
    client = request.form.get("client", "")
    if client not in clients():
        return jsonify({"error": "Choose an existing client"}), 400
    dest_dir = cs.INTAKE_DIR / client
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for f in request.files.getlist("files"):
        name = Path(f.filename or "upload").name
        if Path(name).suffix.lower() not in cs.SUPPORTED_EXT:
            continue
        tmp = dest_dir / f".uploading_{name}"
        f.save(tmp)
        final = dest_dir / name
        if final.exists():
            final = dest_dir / f"{datetime.now():%Y%m%d_%H%M%S}_{name}"
        os.replace(tmp, final)  # rename = one clean event for the watcher
        saved.append(final.name)  # if the watcher is paused it waits for "Process intake now"
    log.info("Uploaded %d file(s) to %s", len(saved), client)
    return jsonify({"saved": saved, "watching": ENGINE.watching})


CLIENT_RE = re.compile(r"^CL\d{3,}_[A-Za-z0-9_]+$")


@app.get("/api/clients")
def list_clients():
    master = {}
    if cs.CLIENT_MASTER.exists():
        with cs.CLIENT_MASTER.open(newline="", encoding="utf-8") as f:
            master = {r["client_folder"]: r for r in csv.DictReader(f)}
    out = []
    for c in clients():
        rec = cs.RECORDS_DIR / c / cs.FINANCIAL_YEAR
        out.append({
            "client": c,
            "gstins": master.get(c, {}).get("gstins", ""),
            "aliases": master.get(c, {}).get("aliases", ""),
            "intake": str(cs.INTAKE_DIR / c),
            "records": str(rec),
            "filed": sum(1 for p in rec.rglob("*") if p.is_file()) if rec.exists() else 0,
        })
    return jsonify(out)


@app.post("/api/clients")
def save_client():
    d = request.get_json(force=True)
    folder = (d.get("client") or "").strip()
    if not CLIENT_RE.match(folder):
        return jsonify({"error": "Use the format CL003_Patel_Textiles (letters, digits, underscores)"}), 400
    gstins = ";".join(g for g in re.split(r"[;,\s]+", (d.get("gstins") or "").upper()) if g)
    bad = [g for g in gstins.split(";") if g and not cs.GSTIN_RE.fullmatch(g)]
    if bad:
        return jsonify({"error": f"Not a valid GSTIN: {', '.join(bad)}"}), 400
    aliases = ";".join(a.strip() for a in re.split(r"[;\n]+", d.get("aliases") or "") if a.strip())
    (cs.INTAKE_DIR / folder).mkdir(parents=True, exist_ok=True)
    rows = []
    if cs.CLIENT_MASTER.exists():
        with cs.CLIENT_MASTER.open(newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["client_folder"] != folder]
    rows.append({"client_folder": folder, "gstins": gstins, "aliases": aliases})
    with cs.CLIENT_MASTER.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["client_folder", "gstins", "aliases"])
        w.writeheader()
        w.writerows(rows)
    log.info("Saved client %s (GSTINs: %s)", folder, gstins or "-")
    return jsonify({"ok": True})


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@app.get("/api/settings")
def get_settings():
    s = dict(ENGINE.settings)
    s["autostart"] = autostart.is_enabled()
    s["autostart_supported"] = autostart.supported()
    s["settings_file"] = str(config.settings_path())
    return jsonify(s)


@app.post("/api/settings")
def save_settings():
    d = request.get_json(force=True)
    s = dict(ENGINE.settings)
    firm = str(d.get("firm_root", s["firm_root"])).strip()
    if not firm:
        return jsonify({"error": "Choose a folder for the firm drive"}), 400
    firm_path = Path(firm).expanduser()
    try:
        firm_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return jsonify({"error": f"Can't use that folder: {exc}"}), 400
    fy = str(d.get("financial_year", s["financial_year"])).strip()
    if not re.fullmatch(r"\d{4}-\d{2}", fy) or int(fy[5:]) != (int(fy[:4]) + 1) % 100:
        return jsonify({"error": "Financial year must look like 2026-27"}), 400
    try:
        thr = float(d.get("confidence_threshold", s["confidence_threshold"]))
    except (TypeError, ValueError):
        return jsonify({"error": "Threshold must be a number"}), 400
    if not 0.5 <= thr <= 0.99:
        return jsonify({"error": "Threshold must be between 0.50 and 0.99"}), 400
    gst = d.get("gstin_check", s["gstin_check"])
    laya = d.get("laya", s["laya"])
    if gst not in ("warn", "strict") or laya not in ("auto", "mlx", "mnn", "off"):
        return jsonify({"error": "Invalid option"}), 400
    root_changed = str(firm_path) != str(Path(s["firm_root"]).expanduser()) or fy != s["financial_year"]
    laya_changed = laya != s["laya"]
    s.update(firm_root=str(firm_path), financial_year=fy, confidence_threshold=thr, gstin_check=gst,
             laya=laya, setup_done=True)
    config.save(s)
    ENGINE.settings = s
    if root_changed:
        ENGINE.change_firm_root()
    else:
        ENGINE.apply_settings()
    if "autostart" in d and autostart.supported():
        try:
            autostart.set_enabled(bool(d["autostart"]))
        except Exception as exc:
            log.warning("Could not change start-at-login: %s", exc)
    log.info("Settings saved (firm drive %s, FY %s)", firm_path, fy)
    return jsonify({"ok": True, "restart_needed": laya_changed})
