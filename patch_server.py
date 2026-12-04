"""
patch_server.py
Menyambungkan mode ANAK-ANAK dari dashboard ke kids_clip.py di server.py.
Bagian podcast (ai_clipper.py), judul Gemini, dan semua lainnya TIDAK diubah.

Pemakaian (di folder yang sama dengan server.py dan kids_clip.py):
  python patch_server.py server.py
Backup otomatis: server.py.bak. Kalau ada bagian yang tidak cocok, file TIDAK diubah.
"""
import shutil
import sys
from pathlib import Path

RUN_KIDS = '''def _mmss(t):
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


'''

# (teks lama, teks baru). Tiap teks lama harus muncul tepat satu kali.
EDITS = [
    ("def run(jid, a):", RUN_KIDS + "def run(jid, a):"),
    (
        '    cmd = [sys.executable, "-u", str(ROOT / "ai_clipper.py"), a["url"], "--clips", str(a["clips"]),',
        '    if a.get("mode") == "kids":\n        return run_kids(jid, a, s, log)\n\n'
        '    cmd = [sys.executable, "-u", str(ROOT / "ai_clipper.py"), a["url"], "--clips", str(a["clips"]),',
    ),
    (
        '"whisper": a.get("whisper") if a.get("whisper") in ("tiny", "base", "small", "medium") else "base"}',
        '"whisper": a.get("whisper") if a.get("whisper") in ("tiny", "base", "small", "medium") else "base",\n'
        '                 "mode": "kids" if a.get("mode") == "kids" else "podcast",\n'
        '                 "clip_len": max(10, min(60, int(a.get("clip_len", 30)))),\n'
        '                 "bg": "black" if a.get("bg") == "black" else "blur"}',
    ),
]


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Pemakaian: python patch_server.py server.py")
    path = Path(sys.argv[1])
    if not path.is_file():
        sys.exit(f"File tidak ditemukan: {path}")
    src = path.read_text(encoding="utf-8")
    if "run_kids" in src:
        sys.exit("server.py ini sudah pernah ditambal. Tidak ada yang diubah.")
    out, bad = src, []
    for i, (old, new) in enumerate(EDITS, 1):
        n = out.count(old)
        if n != 1:
            bad.append(f"  #{i}: ditemukan {n}x -> {old[:70]!r}")
            continue
        out = out.replace(old, new, 1)
    if bad:
        sys.exit("Dibatalkan, file TIDAK diubah. Bagian ini tidak cocok:\n" + "\n".join(bad))
    shutil.copy(path, path.with_name(path.name + ".bak"))
    path.write_text(out, encoding="utf-8")
    print(f"Berhasil. Backup: {path.name}.bak  |  {len(EDITS)} penyisipan diterapkan.")


if __name__ == "__main__":
    main()
