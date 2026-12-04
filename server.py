#!/usr/bin/env python3
"""Server lokal: buka http://localhost:8000 di komputer, atau alamat Wi-Fi yang tercetak di HP.
Taruh file ini + index.html di folder yang sama dengan ai_clipper.py, lalu: python server.py"""
import base64, json, os, re, shutil, socket, subprocess, sys, threading, time, urllib.error, urllib.request, uuid, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import auto_queue

PORT = 8000
ROOT = Path(__file__).resolve().parent
JOBS = ROOT / "jobs"
JOBS.mkdir(exist_ok=True)
state = {}

DEFAULT_MODEL = "gemini-3.8-flash"

# ---------------------------------------------------------------------------
# Judul caption otomatis untuk tiap klip (dari isi ucapan di klip)
# ---------------------------------------------------------------------------
TITLE_PROMPT = (
    "Dengarkan audio klip video pendek ini. Tulis SATU judul caption untuk postingan "
    "TikTok/Reels/Shorts berdasarkan isi yang dibicarakan. Aturan: pakai bahasa yang sama "
    "dengan yang diucapkan; maksimal 90 karakter; pembuka yang bikin penasaran; boleh 1 emoji; "
    "jangan pakai tanda kutip; jangan menyebut kata 'klip', 'video', atau nama platform. "
    "Balas hanya dengan judulnya."
)
_key_cache = {}


def find_gemini_key():
    """Cari API key Gemini: variabel lingkungan, file .env, atau yang dipakai ai_clipper.py."""
    if "k" in _key_cache:
        return _key_cache["k"]
    key = None
    for n in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY"):
        if os.environ.get(n):
            key = os.environ[n].strip()
            break
    if not key:
        try:
            src = (ROOT / "ai_clipper.py").read_text(encoding="utf-8", errors="replace")
        except OSError:
            src = ""
        pat = r"""["']([A-Za-z0-9_]*(?:GEMINI|GOOGLE|GENAI)[A-Za-z0-9_]*)["']"""
        names = [n for n in re.findall(pat, src) if "KEY" in n.upper()]
        for n in names:
            if os.environ.get(n):
                key = os.environ[n].strip()
                break
        if not key:
            envf = ROOT / ".env"
            if envf.is_file():
                for line in envf.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = re.match(r"\s*(?:export\s+)?([A-Za-z0-9_]+)\s*=\s*['\"]?([^'\"\s#]+)", line)
                    if m and ("GEMINI" in m[1].upper() or "GOOGLE" in m[1].upper()) and "KEY" in m[1].upper():
                        key = m[2]
                        break
        if not key:
            m = re.search(r"AIza[0-9A-Za-z_\-]{35}", src)
            if m:
                key = m[0]
    _key_cache["k"] = key
    return key


def find_ffmpeg():
    for c in (ROOT / "ffmpeg.exe", ROOT / "ffmpeg"):
        if c.is_file():
            return str(c)
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def clean_title(t):
    t = (t or "").strip()
    if not t:
        return ""
    t = t.splitlines()[0].strip()
    for _ in range(2):  # kupas tanda kutip / awalan "Judul:" dalam urutan apa pun
        t = t.strip("\"'“”‘’`*# ").strip()
        t = re.sub(r"^(judul|caption)\s*:\s*", "", t, flags=re.I)
    return t[:140]


RETRY_CODES = {429, 500, 502, 503, 504}   # gangguan sementara di sisi Gemini
# Model cadangan (nama sesuai daftar resmi Gemini API). Kalau Google memensiunkan
# salah satunya, cek daftar terbaru: https://ai.google.dev/gemini-api/docs/models
FALLBACK_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite")


def _err_detail(e):
    try:
        return json.loads(e.read())["error"]["message"][:120]
    except Exception:
        return str(e.reason if hasattr(e, "reason") else e)[:120]


def make_title(clip_path, model, log):
    """Ambil audio klip -> kirim ke Gemini -> kembalikan judul caption ('' kalau gagal).
    Kalau Gemini sibuk (503/429/500), dicoba ulang lalu pindah ke model cadangan."""
    key = find_gemini_key()
    if not key:
        log("[judul] API key Gemini tidak ditemukan. Set variabel GEMINI_API_KEY lalu jalankan ulang server.")
        return ""
    ff = find_ffmpeg()
    if not ff:
        log("[judul] ffmpeg tidak ditemukan, judul dilewati.")
        return ""
    audio = clip_path.with_suffix(".title.mp3")
    try:
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(clip_path), "-vn", "-ac", "1",
                        "-ar", "16000", "-b:a", "48k", str(audio)], check=True, timeout=60)
        data = base64.b64encode(audio.read_bytes()).decode()
    except Exception as e:
        log(f"[judul] gagal mengambil audio klip: {str(e)[:160]}")
        return ""
    finally:
        try:
            audio.unlink()
        except OSError:
            pass
    parts = [{"inline_data": {"mime_type": "audio/mp3", "data": data}}, {"text": TITLE_PROMPT}]
    models = [model] + [m for m in FALLBACK_MODELS if m != model]
    t0, last = time.time(), ""
    for mdl in models:
        gen = {"temperature": 0.8, "maxOutputTokens": 500}
        if "2.5-flash" in mdl:
            gen["thinkingConfig"] = {"thinkingBudget": 0}
        elif "gemini-3" in mdl:
            gen["thinkingConfig"] = {"thinkingLevel": "low"}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={key}"
        for attempt in range(3):
            if time.time() - t0 > 45:
                break
            body = {"contents": [{"parts": parts}], "generationConfig": gen}
            req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    res = json.loads(r.read())
                txt = "".join(p.get("text", "") for p in res["candidates"][0]["content"]["parts"])
                t = clean_title(txt)
                if t:
                    return t
                last = "jawaban kosong"
            except urllib.error.HTTPError as e:
                last = f"{mdl} -> HTTP {e.code}: {_err_detail(e)}"
                if e.code in (401, 403):
                    log(f"[judul] API key ditolak Gemini ({last}). Periksa GEMINI_API_KEY.")
                    return ""
                if e.code == 400 and "thinkingConfig" in gen:
                    del gen["thinkingConfig"]      # model ini tidak mendukung thinkingConfig
                    continue
                if e.code in RETRY_CODES:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break                              # 404 dll: coba model cadangan
            except (urllib.error.URLError, TimeoutError, OSError, KeyError, IndexError, ValueError) as e:
                last = f"{mdl} -> {str(e)[:120]}"
                time.sleep(1.5)
    log(f"[judul] Gemini belum bisa membuat judul ({last}). Coba lagi beberapa saat lagi.")
    return ""


def _mmss(t):
    return f"{int(t) // 60:02d}:{int(t) % 60:02d}"


def run_kids(jid, a, s, log):
    """Mode anak-anak: gambar utuh, latar blur, tanpa kotak, tanpa subtitle (memakai kids_clip.py)."""
    try:
        import kids_clip as kc
    except Exception as e:
        log(f"kids_clip.py tidak bisa dimuat (harus satu folder dengan server.py): {e}")
        s["status"] = "error"
        return
    job = JOBS / jid
    job.mkdir(exist_ok=True)
    src = job / "source.mp4"
    try:
        # tahap 1: unduh (pakai cookies.txt kalau ada, sama seperti kebutuhan YouTube)
        s["stage"] = 1
        cmd = [sys.executable, "-m", "yt_dlp", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
               "--retries", "10", "--fragment-retries", "10", "--merge-output-format", "mp4",
               "--print-to-file", "%(title)s", str(job / "title.txt"), "-o", str(src), a["url"]]
        ck = ROOT / "cookies.txt"
        if ck.is_file():
            cmd[3:3] = ["--cookies", str(ck)]
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=ROOT, env=env)
        if p.returncode != 0 or not src.exists():
            tail = [x for x in (p.stderr or p.stdout).splitlines() if x.strip()][-1:] or ["unduhan gagal"]
            log(f"Gagal mengunduh video: {tail[0][:300]}")
            s["status"] = "error"
            return
        try:
            vt = (job / "title.txt").read_text(encoding="utf-8", errors="replace").strip().splitlines()[0]
        except Exception:
            vt = ""
        # tahap 2: cari titik potong dari pergantian adegan dan jeda suara
        s["stage"] = 2
        dur = kc.probe_duration(str(src))
        cuts = sorted(kc.detect_scene_cuts(str(src)) + kc.detect_quiet_points(str(src)))
        # tahap 3: susun segmen
        s["stage"] = 3
        L = a["clip_len"]
        segs = kc.plan_clips(dur, cuts, L, max(8, L * 0.5), L * 1.5, a["clips"])
        s["total"] = len(segs)
        # tahap 4: render satu per satu, tiap klip langsung muncul di halaman
        s["stage"] = 4
        for i, (st, en) in enumerate(segs, 1):
            name = f"kids_{i:02d}.mp4"
            kc.render_clip(str(src), st, en, job / name, a["bg"])
            clip = {"file": name, "time": f"{_mmss(st)} - {_mmss(en)}"}
            if vt:
                clip["title"] = f"{vt[:80]} ({i}/{len(segs)})"
            s["clips"].append(clip)
            auto_queue.enqueue(jid, clip)
        s["stage"] = 5
        s["status"] = "done" if s["clips"] else "error"
    except Exception as e:
        log(f"Gagal memproses mode anak-anak: {str(e)[:300]}")
        s["status"] = "error"
    finally:
        for f in (src, job / "title.txt"):
            try:
                f.unlink()
            except OSError:
                pass


def run(jid, a):
    s = state[jid]

    def log(msg):
        if msg in s["log"]:  # jangan ulang pesan yang sama tiap klip
            return
        print(msg)
        s["log"] = (s["log"] + [msg])[-30:]

    if a.get("mode") == "kids":
        return run_kids(jid, a, s, log)

    cmd = [sys.executable, "-u", str(ROOT / "ai_clipper.py"), a["url"], "--clips", str(a["clips"]),
           "--backend", a["backend"], "--model", a["model"], "--whisper", a["whisper"],
           "--out", str(JOBS / jid)]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", env=env, cwd=ROOT)
        for line in p.stdout:
            line = line.rstrip()
            if not line:
                continue
            s["log"] = (s["log"] + [line])[-30:]
            m = re.match(r"\[(\d)/5\]", line)
            if m:
                s["stage"] = int(m.group(1))
            m = re.search(r"✓ (\S+)\s+\((.+?)\)", line)
            if m:
                clip = {"file": m.group(1), "time": m.group(2)}
                # judul caption dibuat dengan Gemini; hanya kalau backend yang dipilih = gemini
                if a["backend"] == "gemini":
                    t = make_title(JOBS / jid / clip["file"], a["model"], log)
                    if t:
                        clip["title"] = t
                s["clips"].append(clip)
                auto_queue.enqueue(jid, clip)
        p.wait()
        s["status"] = "done" if p.returncode == 0 and s["clips"] else "error"
    except Exception as e:
        s["log"] = (s["log"] + [f"Server gagal menjalankan proses: {e}"])[-30:]
        s["status"] = "error"


class H(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionError, OSError):
            pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self.reply(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/queue":
            return self.reply(200, auto_queue.snapshot())
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{12})", path)
        if m and m[1] in state:
            return self.reply(200, state[m[1]])
        m = re.fullmatch(r"/files/([0-9a-f]{12})/([\w.\-]+\.mp4)", path)
        if m and (JOBS / m[1] / m[2]).is_file():
            return self.send_video(JOBS / m[1] / m[2])
        self.reply(404, {"error": "tidak ditemukan"})

    def send_video(self, f):
        size = f.stat().st_size
        start, end, code = 0, size - 1, 200
        r = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if r:
            start = int(r[1] or 0)
            end = int(r[2]) if r[2] else size - 1
            end = min(end, size - 1)
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, OSError):
            pass

    def title_api(self):
        """Buat judul caption untuk klip lama yang filenya masih ada di folder jobs."""
        try:
            a = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            m = re.fullmatch(r"/files/([0-9a-f]{12})/([\w.\-]+\.mp4)", str(a.get("src", "")))
            f = JOBS / m[1] / m[2]
            assert f.is_file()
        except Exception:
            return self.reply(400, {"error": "File klip tidak ditemukan di server (mungkin folder jobs sudah dihapus)."})
        msgs = []
        t = make_title(f, str(a.get("model") or DEFAULT_MODEL), msgs.append)
        if not t:
            return self.reply(502, {"error": msgs[-1] if msgs else "Gagal membuat judul."})
        auto_queue.set_title(m[1], m[2], t)
        self.reply(200, {"title": t})

    def do_POST(self):
        if self.path == "/api/title":
            return self.title_api()
        if self.path != "/api/jobs":
            return self.reply(404, {"error": "tidak ditemukan"})
        try:
            a = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            assert re.match(r"https?://", a["url"])
            a = {"url": a["url"], "clips": max(1, min(10, int(a.get("clips", 5)))),
                 "backend": a.get("backend") if a.get("backend") in ("gemini", "ollama", "openrouter") else "gemini",
                 "model": str(a.get("model") or DEFAULT_MODEL),
                 "whisper": a.get("whisper") if a.get("whisper") in ("tiny", "base", "small", "medium") else "base",
                 "mode": "kids" if a.get("mode") == "kids" else "podcast",
                 "clip_len": max(10, min(60, int(a.get("clip_len", 30)))),
                 "bg": "black" if a.get("bg") == "black" else "blur"}
        except Exception:
            return self.reply(400, {"error": "Link atau pengaturan tidak valid."})
        jid = uuid.uuid4().hex[:12]
        state[jid] = {"id": jid, "status": "running", "stage": 0, "total": a["clips"], "clips": [], "log": []}
        threading.Thread(target=run, args=(jid, a), daemon=True).start()
        self.reply(200, {"id": jid})

    def log_message(self, *args):
        pass


def lan_ips():
    """Kumpulkan alamat IP LAN komputer (untuk dibuka dari HP)."""
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as k:
            k.connect(("8.8.8.8", 80))
            ips.append(k.getsockname()[0])
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


if __name__ == "__main__":
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    except OSError as e:
        print(f"Port {PORT} tidak bisa dipakai ({e}). Tutup program lain yang memakainya, lalu coba lagi.")
        sys.exit(1)
    print("=" * 56)
    print(f"Di komputer ini    : http://localhost:{PORT}")
    ips = lan_ips()
    if ips:
        for ip in ips:
            print(f"Di HP (Wi-Fi sama) : http://{ip}:{PORT}")
    else:
        print(f"Di HP (Wi-Fi sama) : http://IP-KOMPUTER-KAMU:{PORT}  (cek IP lewat 'ipconfig')")
    print("Kalau HP tidak bisa buka, izinkan Python di Windows Firewall (Jaringan pribadi).")
    print("Tutup jendela ini untuk menghentikan.")
    print("=" * 56)
    auto_queue.start(ROOT, JOBS, state, make_title, DEFAULT_MODEL,
                     import_existing_clips="--import-existing" in sys.argv,
                     force="--upload-now" in sys.argv)
    threading.Timer(1, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServer dihentikan.")
