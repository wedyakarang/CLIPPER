"""
kids_clip.py
Tool klip video ANAK-ANAK (terpisah dari tool podcast).

Aturan tool ini:
  - Gambar asli tampil UTUH: tidak di-crop, tidak ada sudut membulat.
  - Diletakkan di tengah kanvas 1080x1920 (9:16) dengan latar blur dari video itu sendiri.
  - TANPA subtitle, tanpa transkrip. Suara asli dipertahankan.
  - Titik potong dipilih dari pergantian adegan dan jeda suara, bukan dari ucapan,
    supaya klip tidak berhenti di tengah gerakan atau tengah lagu.

Butuh: ffmpeg + ffprobe di PATH. Untuk --url butuh yt-dlp (python -m yt_dlp).

CLI:
  python kids_clip.py video.mp4
  python kids_clip.py video.mp4 --clip-len 30 --max-clips 5 --bg black
  python kids_clip.py --url https://youtu.be/XXXX
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

W, H = 1080, 1920


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def probe_duration(path: str) -> float:
    p = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path])
    try:
        return float(p.stdout.strip())
    except ValueError:
        raise RuntimeError(f"Tidak bisa membaca durasi video: {p.stderr[-300:]}")


def has_audio(path: str) -> bool:
    p = _run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type",
              "-of", "csv=p=0", path])
    return "audio" in p.stdout


def download(url: str, out_dir: Path) -> str:
    """Unduh video sumber (maks 1080p) dengan yt-dlp."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "source.mp4"
    p = subprocess.run(
        [sys.executable, "-m", "yt_dlp", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
         "--retries", "10", "--fragment-retries", "10", "--merge-output-format", "mp4",
         "-o", str(target), url],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0 or not target.exists():
        raise RuntimeError(f"yt-dlp gagal:\n{p.stderr[-600:]}")
    return str(target)


# ------------------------------------------------------------------ deteksi titik potong

def detect_scene_cuts(path: str, threshold: float = 0.3) -> list[float]:
    """Waktu (detik) saat gambar berganti adegan. Dianalisis pada fps rendah supaya cepat."""
    p = _run(["ffmpeg", "-hide_banner", "-i", path, "-an", "-vf",
              f"fps=5,scale=320:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"])
    return [float(m) for m in re.findall(r"pts_time:([0-9.]+)", p.stderr)]


def detect_quiet_points(path: str, noise_db: int = -35, min_silence: float = 0.4) -> list[float]:
    """Titik tengah jeda suara (napas antar bagian lagu atau antar adegan)."""
    p = _run(["ffmpeg", "-hide_banner", "-i", path, "-vn", "-af",
              f"silencedetect=noise={noise_db}dB:d={min_silence}", "-f", "null", "-"])
    starts = [float(x) for x in re.findall(r"silence_start: ([0-9.]+)", p.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", p.stderr)]
    return [(s + e) / 2 for s, e in zip(starts, ends)]


def plan_clips(duration: float, cuts: list[float], clip_len: float = 30, min_len: float = 15,
               max_len: float = 45, max_clips: int = 5) -> list[tuple[float, float]]:
    """Bagi video jadi segmen, tiap batas dipilih dari titik potong terdekat dengan durasi target."""
    if duration <= max_len:
        return [(0.0, duration)]
    pts = sorted({0.0, duration, *[c for c in cuts if 0 < c < duration]})
    segs, start = [], 0.0
    while duration - start >= min_len:
        lo, hi = start + min_len, min(start + max_len, duration)
        cands = [p for p in pts if lo <= p <= hi]
        end = min(cands, key=lambda p: abs((p - start) - clip_len)) if cands else min(start + clip_len, duration)
        segs.append((round(start, 2), round(end, 2)))
        start = end
    if len(segs) > max_clips:  # ambil merata dari awal sampai akhir
        if max_clips == 1:
            segs = [segs[len(segs) // 2]]
        else:
            idx = sorted({round(i * (len(segs) - 1) / (max_clips - 1)) for i in range(max_clips)})
            segs = [segs[i] for i in idx]
    return segs


# ------------------------------------------------------------------ render

def build_filter(bg: str = "blur") -> str:
    """Gambar utuh (di-fit, tidak crop) di tengah kanvas 1080x1920."""
    fg = f"[fg]scale={W}:{H}:force_original_aspect_ratio=decrease,setsar=1[fgs]"
    if bg == "black":
        return (f"color=c=black:s={W}x{H}:r=30,format=yuv420p[base];[0:v]fps=30,{fg[4:]};"
                "[base][fgs]overlay=(W-w)/2:(H-h)/2:shortest=1,format=yuv420p[v]")
    return (
        "[0:v]fps=30,split=2[bg][fg];"
        # latar: perbesar sampai menutup kanvas, crop, blur di resolusi kecil lalu naikkan (cepat dan halus)
        "[bg]scale=216:384:force_original_aspect_ratio=increase,crop=216:384,gblur=sigma=6,"
        f"scale={W}:{H},setsar=1,eq=brightness=-0.06:saturation=1.1[bgb];"
        f"{fg};"
        "[bgb][fgs]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]"
    )


def render_clip(src: str, start: float, end: float, out_path: Path, bg: str = "blur") -> None:
    dur = round(end - start, 3)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-ss", str(start), "-t", str(dur), "-i", src,
           "-filter_complex", build_filter(bg), "-map", "[v]"]
    if has_audio(src):
        fade_out = max(dur - 0.3, 0)
        cmd += ["-map", "0:a:0", "-af", f"afade=t=in:st=0:d=0.15,afade=t=out:st={fade_out}:d=0.3",
                "-c:a", "aac", "-b:a", "160k"]
    cmd += ["-c:v", "libx264", "-crf", "20", "-preset", "medium", "-movflags", "+faststart", str(out_path)]
    p = _run(cmd)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg gagal merender klip:\n{p.stderr[-800:]}")


# ------------------------------------------------------------------ orkestrasi

def make_kids_clips(src: str, out_dir: str = "output_kids", clip_len: float = 30, min_len: float = 15,
                    max_len: float = 45, max_clips: int = 5, bg: str = "blur", log=print) -> list[dict]:
    """
    Return list dict: {"path", "start", "end"}.
    Dari server.py: panggil dengan log=fungsi_progress milikmu.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    duration = probe_duration(src)
    log(f"Durasi sumber: {duration:.1f} detik. Mencari titik potong...")
    cuts = sorted(detect_scene_cuts(src) + detect_quiet_points(src))
    segs = plan_clips(duration, cuts, clip_len, min_len, max_len, max_clips)
    log(f"Ditemukan {len(cuts)} titik potong, membuat {len(segs)} klip.")

    results = []
    for i, (s, e) in enumerate(segs, 1):
        path = out / f"kids_clip_{i:02d}.mp4"
        log(f"Render klip {i}/{len(segs)} ({s:.1f}s - {e:.1f}s)...")
        render_clip(src, s, e, path, bg)
        results.append({"path": str(path), "start": s, "end": e})
    log("Selesai.")
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Klip video anak-anak (gambar utuh, tanpa subtitle)")
    ap.add_argument("video", nargs="?")
    ap.add_argument("--url")
    ap.add_argument("--out", default="output_kids")
    ap.add_argument("--clip-len", type=float, default=30)
    ap.add_argument("--min-len", type=float, default=15)
    ap.add_argument("--max-len", type=float, default=45)
    ap.add_argument("--max-clips", type=int, default=5)
    ap.add_argument("--bg", choices=["blur", "black"], default="blur")
    a = ap.parse_args()

    src = a.video
    if a.url:
        src = download(a.url, Path(a.out))
    if not src:
        ap.error("isi path video atau --url")
    make_kids_clips(src, a.out, a.clip_len, a.min_len, a.max_len, a.max_clips, a.bg)
