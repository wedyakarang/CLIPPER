#!/usr/bin/env python3
"""auto_queue.py: antrean upload harian untuk Clip Genius (dipakai oleh server.py).

Alur:
  1. Tiap klip yang selesai dibuat di web masuk antrean (file queue.json).
  2. Pada tiap jam kirim harian (UPLOAD_TIMES, default 2x sehari), SATU klip tertua dikirim ke YouTube + TikTok lewat
     Buffer (memakai fungsi dari auto_upload.py: Cloudinary + Buffer API).
  3. 5 menit setelah KEDUA platform menerima klip itu, klip tersebut dihapus dari server
     (file videonya + daftar klipnya). Klip lain tidak disentuh.

Judul: memakai judul yang tampil di My Clips. Kalau belum ada, dibuatkan dulu (Gemini, sama
seperti tombol "Buat judul semua") sebelum dikirim.
"""
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

# ============================ PENGATURAN ============================
UPLOAD_TIMES_DEFAULT = ["12:00", "19:00"]   # jam kirim harian (jam komputer), satu klip per jam. Ganti lewat .env, mis. UPLOAD_TIMES=08:00,12:00,19:00
MIN_GAP_SEC = 60 * 60           # jarak minimal antar kiriman (supaya dua klip tidak menumpuk saat server baru menyala)
DELETE_AFTER_SEC = 5 * 60       # klip dihapus 5 menit setelah berhasil terkirim
LEAD_MIN = 10                   # klip tayang sekitar 10 menit setelah dikirim ke Buffer
RETRY_SEC = 15 * 60             # jeda coba ulang kalau ada kegagalan
LIMIT_RETRY_SEC = 6 * 3600      # jeda kalau Buffer bilang antrean/batas paket penuh
CHECK_EVERY_SEC = 30            # seberapa sering penjadwal memeriksa
MAX_TITLE_TRIES = 3             # setelah gagal membuat judul sebanyak ini, pakai judul bawaan klip
YT_CATEGORY = "22"              # kategori YouTube (22 = People & Blogs, 27 = Education)
AI_LABEL = False

HASHTAGS = ["fyp", "motivasi", "shortviral", "shortvideo"]

DESCRIPTION = """Capek nonton video 1 jam? Di sini intinya cuma 30 detik. ⚡

Setiap hari aku bagikan potongan terbaik tentang podcast, dikemas singkat dan langsung ke inti, supaya waktumu tidak terbuang.

✅ Insight yang bisa langsung dipraktikkan
✅ Klip baru setiap hari
✅ Tanpa basa-basi, tanpa intro panjang

🔔 Subscribe dan aktifkan lonceng supaya tidak ketinggalan.
💬 Mau topik apa berikutnya? Tulis di komentar!

📩 Kerja sama: wedyakarang@gmail.com
@timothy ronald"""
# ====================================================================

_lock = threading.RLock()
_ctx = {}


def _log(msg):
    line = f"[antrean] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode(), flush=True)


def get_upload_times():
    raw = os.environ.get("UPLOAD_TIMES") or os.environ.get("UPLOAD_TIME") or ""
    out = set()
    for v in raw.split(","):
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", v)
        if m and int(m[1]) < 24 and int(m[2]) < 60:
            out.add(f"{int(m[1]):02d}:{m[2]}")
    return sorted(out) or list(UPLOAD_TIMES_DEFAULT)


def _done_today(d, today, times):
    sd = d.get("slots_done") or {}
    if sd.get("date") == today:
        return list(sd.get("slots", []))
    if d.get("last_upload_date") == today and times:   # kompatibel dengan versi lama (1 kiriman/hari)
        return [times[0]]
    return []


# ---------------------------------------------------------------- penyimpanan
def _qfile():
    return _ctx["root"] / "queue.json"


def _load():
    try:
        d = json.loads(_qfile().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("items", [])
    d.setdefault("removed", [])
    d.setdefault("last_upload_date", "")
    d.setdefault("slots_done", {"date": "", "slots": []})
    d.setdefault("last_sent_at", 0)
    return d


def _save(d):
    p = _qfile()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _update(item_id, **fields):
    with _lock:
        d = _load()
        for it in d["items"]:
            if it["id"] == item_id:
                it.update(fields)
                break
        _save(d)


def _forget_in_state(item):
    """Hapus klip dari daftar klip job di memori server (yang dibaca halaman web)."""
    s = _ctx["state"].get(item["jid"])
    if not s:
        return
    for c in list(s["clips"]):
        if c.get("file") == item["file"]:
            try:
                s["clips"].remove(c)
            except ValueError:
                pass


def _sync_state_title(item, title):
    s = _ctx["state"].get(item["jid"])
    if not s:
        return
    for c in s["clips"]:
        if c.get("file") == item["file"] and not c.get("title"):
            c["title"] = title


# ---------------------------------------------------------------- API untuk server.py
def enqueue(jid, clip):
    """Dipanggil server.py tiap klip selesai dibuat. Tidak pernah melempar error."""
    try:
        if not _ctx.get("enabled", True):
            return
        with _lock:
            d = _load()
            iid = f"{jid}/{clip['file']}"
            if iid in d["removed"] or any(i["id"] == iid for i in d["items"]):
                return
            d["items"].append({"id": iid, "jid": jid, "file": clip["file"],
                               "title": (clip.get("title") or "").strip(), "time": clip.get("time", ""),
                               "status": "queued", "added": time.time()})
            _save(d)
        _log(f"masuk antrean: {clip['file']}")
    except Exception as e:  # noqa: BLE001
        _log(f"gagal memasukkan ke antrean: {e!r}")


def set_title(jid, file, title):
    """Dipanggil saat judul dibuat lewat tombol di web, supaya upload memakai judul yang sama."""
    try:
        _update(f"{jid}/{file}", title=title)
    except Exception as e:  # noqa: BLE001
        _log(f"gagal menyimpan judul: {e!r}")


def snapshot():
    """Data untuk GET /api/queue (dipakai halaman web untuk membersihkan history)."""
    with _lock:
        d = _load()
    return {
        "upload_times": get_upload_times(),
        "slots_done": d["slots_done"],
        "queued": [i["id"] for i in d["items"] if i["status"] == "queued"],
        "sent": [{"id": i["id"], "sent_at": i.get("sent_at"),
                  "delete_at": (i.get("sent_at") or 0) + DELETE_AFTER_SEC}
                 for i in d["items"] if i["status"] == "sent"],
        "removed": d["removed"],
    }


def import_existing():
    """Masukkan klip lama di folder jobs ke antrean (sekali jalan, lewat --import-existing)."""
    jobs = _ctx["jobs"]
    added = 0
    with _lock:
        d = _load()
        known = {i["id"] for i in d["items"]} | set(d["removed"])
        dirs = sorted([p for p in jobs.iterdir() if p.is_dir()], key=lambda p: p.stat().st_mtime)
        for jd in dirs:
            files = []
            try:
                for c in json.loads((jd / "clips.json").read_text(encoding="utf-8")):
                    files.append((c["file"], str(c.get("title") or "")))
            except (OSError, ValueError, KeyError, TypeError):
                files = [(f.name, "") for f in sorted(jd.glob("kids_*.mp4"))]
            for name, _title in files:
                iid = f"{jd.name}/{name}"
                if iid in known or not (jd / name).is_file():
                    continue
                d["items"].append({"id": iid, "jid": jd.name, "file": name, "title": "", "time": "",
                                   "status": "queued", "added": time.time()})
                known.add(iid)
                added += 1
        _save(d)
    _log(f"{added} klip lama dimasukkan ke antrean.")


# ---------------------------------------------------------------- pengiriman
def _orig_title(jid, file):
    try:
        for c in json.loads((_ctx["jobs"] / jid / "clips.json").read_text(encoding="utf-8")):
            if c.get("file") == file:
                return str(c.get("title") or "").strip()
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return ""


def _ensure_title(item):
    """Judul dari My Clips; kalau belum ada, dibuatkan dulu. Mengembalikan '' kalau belum bisa."""
    if item.get("title"):
        return item["title"]
    f = _ctx["jobs"] / item["jid"] / item["file"]
    msgs = []
    t = _ctx["make_title"](f, _ctx["model"], msgs.append)
    if t:
        _update(item["id"], title=t)
        _sync_state_title(item, t)
        _log(f"judul dibuat: {t}")
        return t
    tries = item.get("title_tries", 0) + 1
    item["title_tries"] = tries
    _update(item["id"], title_tries=tries)
    _log(f"judul belum bisa dibuat ({msgs[-1] if msgs else '-'}). Percobaan {tries}/{MAX_TITLE_TRIES}.")
    if tries >= MAX_TITLE_TRIES:
        t = _orig_title(item["jid"], item["file"])
        if t:
            _update(item["id"], title=t)
            _log(f"memakai judul bawaan klip: {t}")
            return t
    return ""


def _channels():
    if "channels" not in _ctx:
        au = _ctx["au"]
        chans = au.list_channels()
        _ctx["channels"] = {
            "youtube": au.pick_channel(chans, "youtube", os.environ.get("BUFFER_YT_CHANNEL", "")),
            "tiktok": au.pick_channel(chans, "tiktok", os.environ.get("BUFFER_TT_CHANNEL", "")),
        }
    return _ctx["channels"]


def _texts(title):
    tags = " ".join("#" + t for t in HASHTAGS)
    return f"{DESCRIPTION}\n\n{tags}", f"{title} {tags}"[:300]


def _drop(item_id):
    with _lock:
        d = _load()
        d["items"] = [i for i in d["items"] if i["id"] != item_id]
        d["removed"].append(item_id)
        _save(d)


def _send_one(item):
    """-> 'ok' (kedua platform berhasil) | 'fail' (coba lagi nanti) | 'skip' (klip hilang, lanjut yang berikut)"""
    au = _ctx["au"]
    f = _ctx["jobs"] / item["jid"] / item["file"]
    if not f.is_file():
        _log(f"file {item['id']} tidak ada, dikeluarkan dari antrean.")
        _drop(item["id"])
        return "skip"
    title = _ensure_title(item)
    if not title:
        return "fail"
    if not item.get("url"):
        _log(f"mengunggah ke Cloudinary: {item['file']}")
        item["url"] = au.cloudinary_upload(f)
        _update(item["id"], url=item["url"])
    ok, info = au.check_url(item["url"])
    if not ok:
        _log(f"URL video belum bisa diakses publik ({info}), coba lagi nanti.")
        return "fail"
    ch = _channels()
    due = au.iso(datetime.now(timezone.utc) + timedelta(minutes=LEAD_MIN))
    yt_text, tt_text = _texts(title)
    for p in ("youtube", "tiktok"):
        if item.get(p):
            continue
        if p == "youtube":
            mut = au.build_mutation(yt_text, ch[p], item["url"],
                                    au.yt_metadata(title, YT_CATEGORY, AI_LABEL), due)
        else:
            mut = au.build_mutation(tt_text, ch[p], item["url"], au.tt_metadata(AI_LABEL), due, thumb_ms=1000)
        pid, err = au.create_post(mut)
        if not pid:
            _log(f"{p} ditolak Buffer: {err}")
            if re.search(r"limit|queue|full|maximum", err or "", re.I):
                _ctx["retry_at"] = time.time() + LIMIT_RETRY_SEC
            return "fail"
        item[p] = pid
        _update(item["id"], **{p: pid})
        _log(f"{p} terjadwal di Buffer (post {pid}): {title}")
    _update(item["id"], status="sent", sent_at=time.time())
    _log(f"selesai terkirim. Klip dihapus {DELETE_AFTER_SEC // 60} menit lagi: {item['file']}")
    return "ok"


# ---------------------------------------------------------------- penghapusan
def _cleanup():
    now = time.time()
    with _lock:
        d = _load()
        changed = False
        for it in list(d["items"]):
            if it["status"] != "sent" or now - (it.get("sent_at") or now) < DELETE_AFTER_SEC:
                continue
            f = _ctx["jobs"] / it["jid"] / it["file"]
            try:
                f.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                _log(f"belum bisa menghapus {it['file']} ({e}), dicoba lagi nanti.")
                continue
            _forget_in_state(it)
            d["items"].remove(it)
            d["removed"].append(it["id"])
            changed = True
            _log(f"dihapus dari My Clips: {it.get('title') or it['file']}")
        d["removed"] = d["removed"][-300:]
        if changed:
            _save(d)


# ---------------------------------------------------------------- penjadwal
def _tick():
    _cleanup()
    if time.time() < _ctx.get("retry_at", 0):
        return
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")
    times = get_upload_times()
    force = _ctx.get("force", False)
    with _lock:
        d = _load()
    done = _done_today(d, today, times)
    due = [t for t in times if t <= hhmm and t not in done]
    if not force:
        if not due:
            return
        if time.time() - d.get("last_sent_at", 0) < MIN_GAP_SEC:
            return
    slot = due[0] if due else next((t for t in times if t not in done), None)
    while True:
        with _lock:
            item = next((i for i in _load()["items"] if i["status"] == "queued"), None)
        if not item:
            _ctx["force"] = False
            return
        try:
            r = _send_one(item)
        except (Exception, SystemExit) as e:  # noqa: BLE001 (au memakai sys.exit untuk beberapa error)
            _log(f"gagal mengirim {item['file']}: {str(e)[:300]}. Coba lagi {RETRY_SEC // 60} menit lagi.")
            _ctx["retry_at"] = time.time() + RETRY_SEC
            return
        if r == "skip":
            continue
        if r == "ok":
            with _lock:
                d = _load()
                slots = list(done)
                if slot and slot not in slots:
                    slots.append(slot)
                d["slots_done"] = {"date": today, "slots": slots}
                d["last_sent_at"] = time.time()
                _save(d)
            _ctx["force"] = False
        else:
            _ctx["retry_at"] = max(_ctx.get("retry_at", 0), time.time() + RETRY_SEC)
        return


def _loop():
    while True:
        try:
            _tick()
        except Exception as e:  # noqa: BLE001
            _log(f"error penjadwal: {e!r}")
        time.sleep(CHECK_EVERY_SEC)


def start(root, jobs, state, make_title, model, import_existing_clips=False, force=False):
    """Dipanggil sekali oleh server.py saat dijalankan."""
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass
    _ctx.update(root=root, jobs=jobs, state=state, make_title=make_title, model=model, force=force)
    try:
        import auto_upload as au
    except Exception as e:  # noqa: BLE001
        _ctx["enabled"] = False
        _log(f"auto_upload.py tidak bisa dimuat ({e}). Antrean upload TIDAK aktif.")
        return
    au.load_dotenv()
    _ctx["au"] = au
    if os.environ.get("AUTO_UPLOAD", "1").strip() == "0":
        _ctx["enabled"] = False
        _log("AUTO_UPLOAD=0 di .env: antrean upload dimatikan.")
        return
    if import_existing_clips:
        import_existing()
    n = len(snapshot()["queued"])
    _log(f"aktif: 1 klip tiap jam {', '.join(get_upload_times())} ({len(get_upload_times())}x sehari), {n} klip menunggu.")
    threading.Thread(target=_loop, daemon=True).start()
