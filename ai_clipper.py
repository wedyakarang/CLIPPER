#!/usr/bin/env python3
"""
AI Clipper "AFTER-style":
1 link video panjang -> beberapa klip vertikal 9:16 dengan editan ala editor profesional:

  - kamera crop 9:16 mengikuti wajah / pembicara, zoom berganti-ganti mengikuti ritme bicara
  - subtitle kecil di tengah layar, kata kunci menyala kuning
  - TEKS BESAR (kata kunci kuning + putih) di bagian bawah saat ada poin penting
  - CALLOUT: ikon + teks bertingkat di sisi kiri, pembicara bergeser ke kanan
  - BUBBLE: kotak teks dengan efek ketik + panah putus-putus
  - B-ROLL: gambar ilustrasi AI layar penuh + panah merah (otomatis aktif bila OPENAI_API_KEY / GEMINI_API_KEY ada)
  - SILUET: orang di-cutout, latar jadi abu-abu, outline kuning menyala (biasanya di kalimat penutup)
  - kilatan putih saat transisi, vignette, color grade, fade audio
  - MUSIK LATAR: lagu acak dari folder music/ dicampur di bawah suara asli (atur dengan MUSIC_DB, default -14)

Semua elemen DIPILIH OTOMATIS oleh AI berdasarkan isi transkrip tiap klip,
jadi editan menyesuaikan video apa pun.

Pemakaian:
  set OPENAI_API_KEY=sk-...                           (Windows; Linux/Mac: export ...)
  python ai_clipper.py "https://youtube.com/watch?v=XXXX"     (default: OpenAI + B-roll AI otomatis)
  python ai_clipper.py "LINK" --clips 5 --model gpt-5.4-mini
  python ai_clipper.py "LINK" --backend gemini --model gemini-2.5-flash
  python ai_clipper.py "LINK" --backend ollama --model hermes3
  python ai_clipper.py "LINK" --broll none            (matikan gambar B-roll AI)
  python ai_clipper.py "LINK" --silhouette always     (paksa efek siluet kuning di akhir klip)
  python ai_clipper.py video_lokal.mp4                (file lokal juga bisa)

Pasang pustaka:
  python -m pip install yt-dlp faster-whisper requests opencv-python numpy pillow
  python -m pip install mediapipe        (untuk efek siluet; alternatif: rembg onnxruntime)
  (ffmpeg harus ada di PATH)

Offline / unduhan gagal: taruh file manual di
  fonts/Poppins-ExtraBold.ttf, Poppins-Bold.ttf, Poppins-SemiBold.ttf
  models/face_detection_yunet_2023mar.onnx

Kalau YouTube minta login ("Sign in to confirm you're not a bot"):
  set YTDLP_COOKIES_BROWSER=firefox   |  atau taruh cookies.txt di folder script
"""
import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent


# =====================================================================
# 1. DOWNLOAD
# =====================================================================
def _ytdlp_extra_args() -> list:
    args = ["--remote-components", "ejs:github"]
    cookie_env = os.environ.get("YTDLP_COOKIES")
    cookie_local = HERE / "cookies.txt"
    browser = os.environ.get("YTDLP_COOKIES_BROWSER")
    if cookie_env and Path(cookie_env).exists():
        args += ["--cookies", cookie_env]
    elif cookie_local.exists():
        args += ["--cookies", str(cookie_local)]
    elif browser:
        args += ["--cookies-from-browser", browser]
    return args


def download_video(url: str, workdir: Path, height: int = 1080) -> Path:
    local = Path(url)
    if local.exists():                      # file lokal -> tidak perlu download
        print("[1/5] Memakai file lokal.")
        return local.resolve()
    out = workdir / "source.mp4"
    if out.exists():
        print("[1/5] Video sudah ada, skip download.")
        return out
    print("[1/5] Mengunduh video...")
    cmd = [sys.executable, "-m", "yt_dlp", *_ytdlp_extra_args(),
           "-f", f"bv*[height<={height}]+ba/b[height<={height}]/b",
           "--retries", "10", "--fragment-retries", "10", "--newline",
           "--merge-output-format", "mp4", "-o", str(out), url]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    tail, last_pct = [], -1
    for line in proc.stdout:
        line = line.rstrip()
        tail = (tail + [line])[-60:]
        m = re.match(r"\[download\]\s+(\d+)\.\d+%", line)
        if m:
            pct = int(m.group(1)) // 10 * 10
            if pct != last_pct:
                last_pct = pct
                print(f"      Mengunduh... {pct}%")
            continue
        if line.startswith(("ERROR", "WARNING", "[Merger]")):
            print("      " + line)
    proc.wait()
    if proc.returncode != 0 or not out.exists():
        text = "\n".join(tail)
        errs = "\n".join(l for l in tail if l.startswith("ERROR")) or "\n".join(tail[-15:])
        hint = ""
        if "Sign in to confirm" in text:
            hint = ("\nYouTube meminta login. Login ke YouTube di Firefox lalu set "
                    "YTDLP_COOKIES_BROWSER=firefox, atau simpan cookies.txt di folder script.")
        raise RuntimeError(f"yt-dlp gagal:\n{errs}{hint}")
    return out


# =====================================================================
# 2. TRANSKRIPSI
# =====================================================================
def load_audio(video: Path):
    import numpy as np
    cmd = ["ffmpeg", "-v", "error", "-i", str(video), "-f", "f32le", "-ac", "1", "-ar", "16000", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def transcribe(video: Path, model_size: str, workdir: Path):
    cache = workdir / "transcript.json"
    if cache.exists():
        print("[2/5] Transkrip sudah ada, skip.")
        return json.loads(cache.read_text(encoding="utf-8"))
    from faster_whisper import WhisperModel
    print(f"[2/5] Transkripsi dengan Whisper ({model_size})... bisa agak lama.")
    model = WhisperModel(model_size, device="auto", compute_type="auto")
    segments, info = model.transcribe(load_audio(video), word_timestamps=True, vad_filter=True)
    data = [{"start": s.start, "end": s.end, "text": s.text.strip(),
             "words": [{"w": w.word.strip(), "start": w.start, "end": w.end} for w in (s.words or [])]}
            for s in segments]
    cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"      Bahasa terdeteksi: {info.language}")
    return data


def fmt(t: float) -> str:
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


# =====================================================================
# 3. AI: PILIH KLIP + RANCANGAN EDIT (EDIT PLAN)
# =====================================================================
PROMPT = """Kamu adalah editor video short-form (TikTok/Reels/Shorts).
Dari transkrip berikut, pilih {n} segmen terbaik untuk dijadikan klip.

Aturan:
- Durasi tiap klip 30-60 detik.
- Mulai dengan hook yang kuat, berakhir di akhir kalimat/ide yang utuh.
- Klip tidak boleh saling tumpang tindih.
- Gunakan timestamp dalam DETIK (angka), sesuai transkrip.

Balas HANYA JSON valid dengan format:
{{"clips": [{{"start": 12.5, "end": 55.0, "title": "judul singkat", "reason": "alasan singkat"}}]}}

TRANSKRIP (format [menit:detik|detik] teks):
{transcript}
"""

PLAN_PROMPT = """Kamu adalah editor video short-form kelas atas (gaya TikTok/Reels viral).
Rancang elemen EDITAN untuk satu klip berdurasi {dur:.0f} detik. Klip ini berjalan dari detik {start:.1f} sampai {end:.1f}
(semua timestamp memakai DETIK ABSOLUT seperti di transkrip).

Elemen yang tersedia (pilih HANYA yang cocok dengan isi ucapan, jangan dipaksakan):
1. "big_text": teks besar 1-3 baris (maks 2 kata per baris) untuk poin/hook paling penting. Muncul 1.5-3 detik tepat saat kata itu diucapkan.
   {{"type":"big_text","start":20.1,"end":22.5,"lines":["TAKUT","DULUAN"]}}
2. "callout": ikon + beberapa baris teks bertingkat di kiri layar, untuk daftar/penjelasan konsep/kontras ("A tapi B").
   Tiap baris: "text" (pendek), "big" (true = tampil besar tebal), "hl" (true = kuning), "t" (detik absolut kapan baris muncul = saat diucapkan).
   icon salah satu dari: people, idea, money, warning, heart, star, clock, target, check, cross.
   {{"type":"callout","start":3.0,"end":8.0,"icon":"people","lines":[{{"text":"orang super","big":false,"t":3.0}},{{"text":"PINTER","big":true,"t":3.6}},{{"text":"tapi gak pernah","big":false,"t":4.4}},{{"text":"SUKSES","big":true,"hl":true,"t":5.2}}]}}
3. "bubble": kotak teks berefek ketik untuk kutipan/ide pendek (maks 70 karakter), 2-5 detik.
   {{"type":"bubble","start":31.0,"end":35.0,"text":"udah mulai sesuatu, dan dia gagal."}}
4. "broll": visual ilustrasi layar penuh (1.5-4 detik) untuk momen yang bisa digambarkan (emosi, cerita, metafora).
   "prompt" = deskripsi gambar dalam BAHASA INGGRIS (tanpa teks di gambar), "look" = "color" atau "mono", "arrows" = true bila perlu menekankan objek.
   {{"type":"broll","start":9.0,"end":11.0,"prompt":"a sad young man in an orange hoodie sitting alone, dark moody lighting","look":"color","arrows":true}}
5. "silhouette": efek siluet (orang di-cutout, latar abu-abu, outline kuning menyala) 2-3.5 detik. Pakai MAKSIMAL SEKALI per klip,
   paling cocok untuk kalimat penutup / punchline di bagian akhir klip. Tanpa teks tambahan.
   {{"type":"silhouette","start":50.0,"end":53.0}}

Aturan:
- Maksimal {maxo} elemen total; elemen TIDAK boleh tumpang tindih waktu; mulai paling cepat 1 detik setelah klip dimulai.
- Variasikan jenis elemen. Jangan semua big_text.
- Teks di elemen memakai bahasa yang sama dengan transkrip, singkat dan punchy.
- "keywords": 3-8 kata kunci (satu kata) yang akan diwarnai kuning di subtitle.

Balas HANYA JSON valid:
{{"keywords":["sukses","gagal"],"overlays":[...]}}

TRANSKRIP KLIP (format [detik] teks):
{transcript}
"""

# Model cadangan Gemini dicoba berurutan bila model utama 404 / kuota habis.
GEMINI_FALLBACKS = ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-pro")
DEFAULT_MODELS = {"openai": "gpt-5.4-mini", "gemini": "gemini-3.8-flash", "ollama": "hermes3", "openrouter": ""}
# Model gambar B-roll, dicoba berurutan (yang terbaru dulu).
OPENAI_IMAGE_MODELS = ("gpt-image-2", "gpt-image-1.5", "gpt-image-1")


def build_transcript_text(segments) -> str:
    return "\n".join(f"[{fmt(s['start'])}|{s['start']:.1f}] {s['text']}" for s in segments)


def ask_llm(prompt: str, backend: str, model: str) -> str:
    if backend == "ollama":
        r = requests.post("http://localhost:11434/api/chat", json={
            "model": model, "messages": [{"role": "user", "content": prompt}],
            "stream": False, "format": "json", "options": {"num_ctx": 16384, "temperature": 0.3}},
            timeout=1200)
        r.raise_for_status()
        return r.json()["message"]["content"]

    if backend == "openrouter":
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            sys.exit("Set dulu environment variable OPENROUTER_API_KEY.")
        r = requests.post("https://openrouter.ai/api/v1/chat/completions",
                          headers={"Authorization": f"Bearer {key}"},
                          json={"model": model, "messages": [{"role": "user", "content": prompt}],
                                "temperature": 0.3}, timeout=600)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    if backend == "gemini":
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            sys.exit("Set dulu environment variable GEMINI_API_KEY.")
        last = ""
        for mdl in [model] + [m for m in GEMINI_FALLBACKS if m != model]:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent",
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                json={"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                      "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"}},
                timeout=600)
            if r.status_code in (404, 429):
                last = f"{mdl} ({r.status_code}): {r.text[:300]}"
                print(f"      Model {mdl} tidak tersedia / kuota habis, mencoba model cadangan...")
                continue
            if r.status_code != 200:
                raise RuntimeError(f"Gemini error {r.status_code}: {r.text[:600]}")
            parts = r.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        raise RuntimeError(f"Semua model Gemini gagal. Terakhir: {last}")

    if backend == "openai":
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            sys.exit("Set dulu environment variable OPENAI_API_KEY.")
        body = {"model": model, "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"}, "temperature": 0.3}
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        url = "https://api.openai.com/v1/chat/completions"
        r = requests.post(url, headers=headers, json=body, timeout=600)
        if r.status_code == 400 and "temperature" in r.text:
            body.pop("temperature")
            r = requests.post(url, headers=headers, json=body, timeout=600)
        if r.status_code != 200:
            raise RuntimeError(f"OpenAI error {r.status_code}: {r.text[:600]}")
        return r.json()["choices"][0]["message"]["content"]

    sys.exit("Backend harus 'ollama', 'openrouter', 'gemini', atau 'openai'.")


def extract_json(text: str) -> dict:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if not m:
            raise
        return json.loads(m.group(0))


def ask_json(prompt, backend, model, tries=4):
    for attempt in range(tries):
        try:
            return extract_json(ask_llm(prompt, backend, model))
        except Exception as e:  # noqa: BLE001
            print(f"      Percobaan {attempt + 1}/{tries} gagal: {e}")
            if attempt < tries - 1:
                time.sleep(8 * (attempt + 1))
    return None


def even_clips(n, duration, length):
    length = min(length, duration)
    n = max(1, min(n, int(duration // max(length, 1))))
    gap = (duration - length) / (n - 1) if n > 1 else 0.0
    return [{"start": i * gap, "end": i * gap + length, "title": f"Bagian {i + 1}"} for i in range(n)]


def pick_clips(segments, n, backend, model, duration):
    if not segments:
        print("      Tidak ada ucapan terdeteksi. Memilih klip dengan jarak merata.")
        return even_clips(n, duration, 30.0)
    print(f"[3/5] AI ({model}) memilih {n} klip terbaik...")
    transcript = build_transcript_text(segments)[:60000]
    data = ask_json(PROMPT.format(n=n, transcript=transcript), backend, model, tries=5) or {}
    valid = []
    for c in data.get("clips", []):
        try:
            s, e = float(c["start"]), float(c["end"])
        except (KeyError, ValueError, TypeError):
            continue
        s, e = max(0.0, s), min(duration, e)
        if e - s > 90:
            e = s + 90
        if e - s < 10:
            continue
        valid.append({"start": s, "end": e, "title": str(c.get("title", "klip"))})
    if not valid:
        sys.exit("AI tidak menghasilkan klip valid. Lihat pesan 'Percobaan ... gagal' di atas.")
    return valid[:n]


def plan_clip(segments, clip, backend, model):
    """Minta AI merancang elemen editan untuk satu klip, lalu validasi hasilnya."""
    s0, e0 = clip["start"], clip["end"]
    dur = e0 - s0
    lines = [f"[{s['start']:.1f}] {s['text']}" for s in segments if s["end"] > s0 and s["start"] < e0]
    maxo = max(2, min(7, int(dur / 6) + 1))
    prompt = PLAN_PROMPT.format(dur=dur, start=s0, end=e0, maxo=maxo, transcript="\n".join(lines))
    data = ask_json(prompt, backend, model, tries=3)
    if not data:
        print("      Rencana edit gagal dibuat, klip hanya dapat zoom + subtitle.")
        return {"keywords": [], "overlays": []}
    return normalize_plan(data, s0, e0, maxo)


def normalize_plan(data, s0, e0, maxo):
    dur = e0 - s0
    lim = {"big_text": (1.3, 3.2), "callout": (2.0, 7.0), "bubble": (2.0, 5.5), "broll": (1.5, 4.0),
           "silhouette": (1.5, 4.0)}
    ovs = []
    for o in data.get("overlays", []) or []:
        typ = o.get("type")
        if typ not in lim:
            continue
        try:
            a, b = float(o["start"]) - s0, float(o["end"]) - s0
        except (KeyError, TypeError, ValueError):
            continue
        a = max(1.0, a)
        lo, hi = lim[typ]
        b = min(max(b, a + lo), a + hi, dur - 0.5)
        if b - a < min(lo, 1.2) - 1e-6:
            continue
        item = {"type": typ, "t0": a, "t1": b}
        if typ == "big_text":
            ls = [str(x).strip().upper() for x in (o.get("lines") or []) if str(x).strip()][:3]
            if not ls:
                continue
            item["lines"] = ls
        elif typ == "callout":
            ls = []
            for x in (o.get("lines") or [])[:6]:
                if isinstance(x, str):
                    x = {"text": x, "big": x.isupper()}
                txt = str(x.get("text", "")).strip()
                if not txt:
                    continue
                t = x.get("t")
                ls.append({"text": txt, "big": bool(x.get("big")), "hl": bool(x.get("hl")),
                           "t": (float(t) - s0) if isinstance(t, (int, float)) else None})
            if not ls:
                continue
            if not any(l["hl"] for l in ls):
                bigs = [l for l in ls if l["big"]]
                if bigs:
                    bigs[-1]["hl"] = True
            item["lines"], item["icon"] = ls, str(o.get("icon", "star"))
        elif typ == "bubble":
            txt = str(o.get("text", "")).strip()[:90]
            if not txt:
                continue
            item["text"] = txt
        elif typ == "broll":
            item.update(prompt=str(o.get("prompt", "")).strip(), look=o.get("look", "color"),
                        arrows=bool(o.get("arrows")))
        ovs.append(item)
    ovs.sort(key=lambda o: o["t0"])
    keep, last_end = [], 0.0
    for o in ovs:                                  # buang yang tumpang tindih
        if o["t0"] >= last_end + 0.35:
            keep.append(o)
            last_end = o["t1"]
    first_sil = next((o for o in keep if o["type"] == "silhouette"), None)   # siluet maksimal sekali per klip
    keep = [o for o in keep if o["type"] != "silhouette" or o is first_sil]
    kws = [str(k) for k in (data.get("keywords") or [])][:10]
    return {"keywords": kws, "overlays": keep[:maxo]}


def finalize_silhouette(plan, dur, mode):
    """mode: auto (AI yang memutuskan) | always (paksa satu siluet penutup) | off (hapus)."""
    ovs = plan.get("overlays", [])
    if mode == "off":
        plan["overlays"] = [o for o in ovs if o["type"] != "silhouette"]
    elif mode == "always" and not any(o["type"] == "silhouette" for o in ovs):
        t1 = dur - 0.6
        t0 = t1 - 2.8
        if t0 >= 1.0:
            ovs = [o for o in ovs if o["t1"] <= t0 - 0.35]      # beri ruang di akhir klip
            ovs.append({"type": "silhouette", "t0": t0, "t1": t1})
            plan["overlays"] = ovs
    return plan


# =====================================================================
# 4. FONT, TEKS, IKON (Pillow)
# =====================================================================
OUT_W, OUT_H = 1080, 1920
YELLOW = (255, 229, 0)          # RGB
WHITE = (255, 255, 255)
RED_BGR = (40, 40, 235)

FONT_URLS = {
    "xb": "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-ExtraBold.ttf",
    "b": "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Bold.ttf",
    "sb": "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-SemiBold.ttf",
}
SYSTEM_FONTS = {
    "xb": ["seguibl.ttf", "impact.ttf", "arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf"],
    "b": ["segoeuib.ttf", "arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf"],
    "sb": ["segoeuisb.ttf", "segoeuib.ttf", "arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf"],
}


@lru_cache(maxsize=None)
def font_path(weight: str):
    from PIL import ImageFont
    d = HERE / "fonts"
    p = d / Path(FONT_URLS[weight]).name
    if p.exists() and p.stat().st_size > 10000:
        return str(p)
    try:
        d.mkdir(exist_ok=True)
        r = requests.get(FONT_URLS[weight], timeout=30)
        if r.status_code == 200 and len(r.content) > 10000:
            p.write_bytes(r.content)
            return str(p)
    except Exception:  # noqa: BLE001
        pass
    for name in SYSTEM_FONTS[weight]:
        try:
            ImageFont.truetype(name, 20)
            return name
        except Exception:  # noqa: BLE001
            continue
    return None


@lru_cache(maxsize=None)
def get_font(weight: str, size: int):
    from PIL import ImageFont
    fp = font_path(weight)
    if fp:
        return ImageFont.truetype(fp, size)
    print("      Peringatan: font tidak ditemukan, memakai font bawaan (kecil).")
    return ImageFont.load_default()


def text_block(lines, align="center", pad=30, blur=9, shadow=0.9, spacing=1.05):
    """lines = [{"parts": [(teks, (r,g,b)), ...], "font": font}, ...] -> gambar BGRA dengan bayangan lembut."""
    import cv2
    import numpy as np
    from PIL import Image, ImageChops, ImageDraw, ImageFilter

    meas = ImageDraw.Draw(Image.new("L", (1, 1)))
    rows = []
    for ln in lines:
        f = ln["font"]
        sp = meas.textlength(" ", font=f)
        ws = [meas.textlength(t, font=f) for t, _ in ln["parts"]]
        asc, desc = f.getmetrics()
        rows.append((ln, ws, sp, sum(ws) + sp * (len(ws) - 1), int((asc + desc) * spacing)))
    W = int(max(r[3] for r in rows) + 2 * pad)
    H = int(sum(r[4] for r in rows) + 2 * pad)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    y = pad
    for ln, ws, sp, tw, lh in rows:
        x = pad if align == "left" else (W - tw) / 2
        for (t, c), w in zip(ln["parts"], ws):
            d.text((x, y), t, font=ln["font"], fill=tuple(c) + (255,))
            x += w + sp
        y += lh
    a = layer.split()[3].filter(ImageFilter.GaussianBlur(blur))
    a = ImageChops.offset(a, 0, 4).point(lambda v: min(255, int(v * 1.7 * shadow)))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh.putalpha(a)
    out = Image.alpha_composite(sh, layer)
    return cv2.cvtColor(np.array(out), cv2.COLOR_RGBA2BGRA)


def icon_img(name: str, s=150):
    """Kotak ikon membulat (hitam transparan, garis putih) dengan simbol putih."""
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw

    S = s * 2
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((6, 6, S - 7, S - 7), radius=int(S * 0.2), fill=(28, 28, 28, 235), outline=(255, 255, 255, 255), width=8)
    c, w = S / 2, (255, 255, 255, 255)
    if name == "people":
        for dx, k in ((-0.24, 0.78), (0.24, 0.78), (0, 1.0)):
            cx = c + dx * S
            d.ellipse((cx - 0.09 * S * k, c - 0.26 * S - 0.0 * k, cx + 0.09 * S * k, c - 0.26 * S + 0.18 * S * k), fill=w)
            d.rounded_rectangle((cx - 0.16 * S * k, c - 0.04 * S, cx + 0.16 * S * k, c + 0.24 * S), radius=int(0.1 * S), fill=w)
    elif name == "idea":
        d.ellipse((c - 0.2 * S, c - 0.3 * S, c + 0.2 * S, c + 0.1 * S), fill=w)
        d.polygon([(c - 0.12 * S, c + 0.05 * S), (c + 0.12 * S, c + 0.05 * S), (c + 0.08 * S, c + 0.2 * S), (c - 0.08 * S, c + 0.2 * S)], fill=w)
        d.rounded_rectangle((c - 0.09 * S, c + 0.23 * S, c + 0.09 * S, c + 0.29 * S), radius=8, fill=w)
    elif name == "money":
        f = get_font("xb", int(S * 0.6))
        d.text((c, c), "$", font=f, fill=w, anchor="mm")
    elif name == "warning":
        d.polygon([(c, c - 0.3 * S), (c + 0.32 * S, c + 0.25 * S), (c - 0.32 * S, c + 0.25 * S)], fill=w)
        d.rounded_rectangle((c - 0.03 * S, c - 0.12 * S, c + 0.03 * S, c + 0.07 * S), radius=4, fill=(28, 28, 28, 255))
        d.ellipse((c - 0.035 * S, c + 0.11 * S, c + 0.035 * S, c + 0.18 * S), fill=(28, 28, 28, 255))
    elif name == "heart":
        r = 0.15 * S
        d.ellipse((c - 0.28 * S, c - 0.25 * S, c - 0.28 * S + 2 * r + 0.04 * S, c - 0.25 * S + 2 * r + 0.04 * S), fill=w)
        d.ellipse((c + 0.28 * S - 2 * r - 0.04 * S, c - 0.25 * S, c + 0.28 * S, c - 0.25 * S + 2 * r + 0.04 * S), fill=w)
        d.polygon([(c - 0.285 * S, c - 0.07 * S), (c + 0.285 * S, c - 0.07 * S), (c, c + 0.3 * S)], fill=w)
    elif name == "clock":
        d.ellipse((c - 0.3 * S, c - 0.3 * S, c + 0.3 * S, c + 0.3 * S), outline=w, width=14)
        d.line((c, c, c, c - 0.2 * S), fill=w, width=14)
        d.line((c, c, c + 0.14 * S, c + 0.08 * S), fill=w, width=14)
    elif name == "target":
        for r, wd in ((0.3, 12), (0.18, 12)):
            d.ellipse((c - r * S, c - r * S, c + r * S, c + r * S), outline=w, width=wd)
        d.ellipse((c - 0.06 * S, c - 0.06 * S, c + 0.06 * S, c + 0.06 * S), fill=w)
    elif name == "check":
        d.line([(c - 0.25 * S, c), (c - 0.07 * S, c + 0.2 * S), (c + 0.28 * S, c - 0.2 * S)], fill=w, width=26, joint="curve")
    elif name == "cross":
        d.line((c - 0.22 * S, c - 0.22 * S, c + 0.22 * S, c + 0.22 * S), fill=w, width=26)
        d.line((c - 0.22 * S, c + 0.22 * S, c + 0.22 * S, c - 0.22 * S), fill=w, width=26)
    else:  # star
        pts = []
        for i in range(10):
            r = 0.3 * S if i % 2 == 0 else 0.13 * S
            a = -math.pi / 2 + i * math.pi / 5
            pts.append((c + r * math.cos(a), c + r * math.sin(a) + 0.02 * S))
        d.polygon(pts, fill=w)
    im = im.resize((s, s), Image.LANCZOS)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGBA2BGRA)


def wrap_text(text, font, max_w):
    from PIL import Image, ImageDraw
    meas = ImageDraw.Draw(Image.new("L", (1, 1)))
    out, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if meas.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    return out


class Bubble:
    """Kotak teks putih-hitam dengan efek ketik + panah putus-putus melengkung."""
    FS, MAXW, PAD = 40, 560, 34

    def __init__(self, text):
        self.font = get_font("sb", self.FS)
        self.lines = wrap_text(text, self.font, self.MAXW)
        from PIL import Image, ImageDraw
        meas = ImageDraw.Draw(Image.new("L", (1, 1)))
        self.tw = int(max(meas.textlength(l, font=self.font) for l in self.lines))
        self.lh = int(self.FS * 1.35)
        self.total = sum(len(l) for l in self.lines)
        self.cache = {}

    def render(self, n):
        n = max(1, min(self.total, n))
        if n in self.cache:
            return self.cache[n]
        import cv2
        import numpy as np
        from PIL import Image, ImageDraw
        P = self.PAD
        bw, bh = self.tw + 2 * P, self.lh * len(self.lines) + 2 * P - 10
        W, H = bw + 40, bh + 170
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((8, 8, 8 + bw, 8 + bh), radius=26, fill=(22, 22, 22, 225), outline=(255, 255, 255, 255), width=5)
        left, y = n, 8 + P - 8
        for l in self.lines:
            if left <= 0:
                break
            d.text((8 + P, y), l[:left], font=self.font, fill=(255, 255, 255, 255))
            left -= len(l)
            y += self.lh
        # panah putus-putus (bezier) dari bawah kotak ke kiri-bawah
        p0, p1, p2 = (8 + bw * 0.28, 8 + bh + 18), (8 + bw * 0.28 + 70, 8 + bh + 70), (8 + bw * 0.28 - 10, 8 + bh + 140)
        pts = []
        for i in range(0, 15):
            u = i / 14
            pts.append(((1 - u) ** 2 * p0[0] + 2 * (1 - u) * u * p1[0] + u * u * p2[0],
                        (1 - u) ** 2 * p0[1] + 2 * (1 - u) * u * p1[1] + u * u * p2[1]))
        for i, (px, py) in enumerate(pts[:-2]):
            if i % 2 == 0:
                d.ellipse((px - 3.5, py - 3.5, px + 3.5, py + 3.5), fill=(255, 255, 255, 255))
        ax, ay = pts[-1]
        bx, by = pts[-3]
        ang = math.atan2(ay - by, ax - bx)
        tip = (ax + 8 * math.cos(ang), ay + 8 * math.sin(ang))
        d.polygon([tip,
                   (tip[0] - 20 * math.cos(ang - 0.45), tip[1] - 20 * math.sin(ang - 0.45)),
                   (tip[0] - 20 * math.cos(ang + 0.45), tip[1] - 20 * math.sin(ang + 0.45))], fill=(255, 255, 255, 255))
        arr = cv2.cvtColor(np.array(im), cv2.COLOR_RGBA2BGRA)
        self.cache[n] = arr
        return arr


# =====================================================================
# 5. KOMPOSISI GAMBAR (alpha blend, animasi)
# =====================================================================
def ease_io(u):
    u = min(1.0, max(0.0, u))
    return u * u * (3 - 2 * u)


def ease_back(u):
    u = min(1.0, max(0.0, u))
    c1 = 1.70158
    return 1 + (c1 + 1) * (u - 1) ** 3 + c1 * (u - 1) ** 2


def blit(dst, src, x, y, ax=0.5, ay=0.5, alpha=1.0, scale=1.0):
    """Tempel gambar BGRA `src` ke `dst` (BGR). (x,y)=titik jangkar, (ax,ay)=posisi jangkar di src (0..1)."""
    import cv2
    import numpy as np
    if alpha <= 0.003:
        return
    if abs(scale - 1.0) > 0.003:
        src = cv2.resize(src, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    h, w = src.shape[:2]
    X, Y = int(round(x - ax * w)), int(round(y - ay * h))
    H, W = dst.shape[:2]
    x1, y1, x2, y2 = max(0, X), max(0, Y), min(W, X + w), min(H, Y + h)
    if x2 <= x1 or y2 <= y1:
        return
    s = src[y1 - Y:y2 - Y, x1 - X:x2 - X]
    a = s[..., 3:4].astype(np.float32) * (alpha / 255.0)
    roi = dst[y1:y2, x1:x2]
    roi[:] = (s[..., :3].astype(np.float32) * a + roi.astype(np.float32) * (1 - a)).astype(np.uint8)


def pop_anim(t, t0, t1, tin=0.22, tout=0.18):
    """-> (alpha, scale) untuk elemen yang tampil di [t0,t1] dengan animasi pop masuk & fade keluar."""
    if t < t0 or t > t1:
        return 0.0, 1.0
    u = (t - t0) / tin
    a = min(1.0, (t - t0) / 0.12)
    sc = 0.82 + 0.18 * ease_back(u)
    if t > t1 - tout:
        a *= max(0.0, (t1 - t) / tout)
    return a, sc


def key_val(keys, t, tr=0.2):
    """keys = [(waktu, nilai)] terurut; nilai berpindah halus (ease) dalam `tr` detik. -> (nilai, waktu_key_terakhir)"""
    prev = cur = keys[0][1]
    kt0 = keys[0][0]
    for i, (kt, kv) in enumerate(keys):
        if kt <= t:
            prev = keys[i - 1][1] if i else kv
            cur, kt0 = kv, kt
        else:
            break
    return prev + (cur - prev) * ease_io((t - kt0) / tr), kt0


# =====================================================================
# 6. DETEKSI WAJAH + PEMBICARA (YuNet)
# =====================================================================
FACE_FRAC = 0.20          # tinggi wajah ~20% tinggi layar pada zoom dasar
YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/"
             "face_detection_yunet/face_detection_yunet_2023mar.onnx")
YUNET_PATH = HERE / "models" / "face_detection_yunet_2023mar.onnx"
PAN_TIME = 0.38


def ensure_yunet():
    if YUNET_PATH.exists() and YUNET_PATH.stat().st_size > 100_000:
        return YUNET_PATH
    try:
        import urllib.request
        YUNET_PATH.parent.mkdir(parents=True, exist_ok=True)
        print("      Mengunduh model deteksi wajah (sekali saja)...")
        urllib.request.urlretrieve(YUNET_URL, YUNET_PATH)
        if YUNET_PATH.stat().st_size > 100_000:
            return YUNET_PATH
    except Exception as e:  # noqa: BLE001
        print(f"      Gagal mengunduh model wajah: {e}")
    return None


class FaceFinder:
    def __init__(self, sw, sh):
        import cv2
        self.cv2 = cv2
        self.yunet = None
        self.haars = []
        model = ensure_yunet()
        self.scale = min(1.0, 960.0 / max(sw, sh))
        self.dw, self.dh = int(sw * self.scale), int(sh * self.scale)
        if model is not None:
            try:
                self.yunet = cv2.FaceDetectorYN.create(str(model), "", (self.dw, self.dh), 0.6, 0.3, 50)
            except Exception as e:  # noqa: BLE001
                print(f"      YuNet gagal dimuat ({e}).")
        if self.yunet is None:
            print("      Peringatan: memakai detektor wajah cadangan (lebih lambat, kurang akurat).")
            self.scale = min(1.0, 640.0 / max(sw, sh))
            self.dw, self.dh = int(sw * self.scale), int(sh * self.scale)
            for name in ("haarcascade_frontalface_alt2.xml", "haarcascade_profileface.xml"):
                self.haars.append(cv2.CascadeClassifier(cv2.data.haarcascades + name))

    def detect(self, frame):
        cv2 = self.cv2
        small = cv2.resize(frame, (self.dw, self.dh)) if self.scale < 1.0 else frame
        sc = self.scale
        out = []
        if self.yunet is not None:
            self.yunet.setInputSize((self.dw, self.dh))
            _, faces = self.yunet.detect(small)
            if faces is not None:
                for f in faces:
                    x, y, w, h = [float(v) / sc for v in f[:4]]
                    if w < 8 or h < 8:
                        continue
                    mx = (f[10] + f[12]) / 2 / sc
                    my = (f[11] + f[13]) / 2 / sc
                    mw = max(abs(f[10] - f[12]) / sc, 0.3 * w)
                    out.append({"box": (x, y, w, h), "mouth": (float(mx), float(my), float(mw))})
            return out
        gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
        minsz = max(30, int(0.06 * self.dh))
        found = []
        frontal, profile = self.haars
        for (x, y, w, h) in frontal.detectMultiScale(gray, 1.15, 5, minSize=(minsz, minsz)):
            found.append((x, y, w, h))
        if not found:
            for flip, img in ((False, gray), (True, cv2.flip(gray, 1))):
                for (x, y, w, h) in profile.detectMultiScale(img, 1.15, 5, minSize=(minsz, minsz)):
                    if flip:
                        x = self.dw - x - w
                    found.append((x, y, w, h))
        keep = []
        for b in sorted(found, key=lambda b: -b[2] * b[3]):
            cx, cy = b[0] + b[2] / 2, b[1] + b[3] / 2
            if all(abs(cx - (k[0] + k[2] / 2)) > 0.5 * k[2] or abs(cy - (k[1] + k[3] / 2)) > 0.5 * k[3] for k in keep):
                keep.append(b)
        for (x, y, w, h) in keep:
            x, y, w, h = x / sc, y / sc, w / sc, h / sc
            out.append({"box": (float(x), float(y), float(w), float(h)),
                        "mouth": (float(x + w / 2), float(y + 0.78 * h), float(0.5 * w))})
        return out


class Track:
    def __init__(self, tid):
        self.id = tid
        self.t, self.box, self.act = [], [], {}
        self.rect = None
        self.patch = None
        self.acc = []
        self.last_t = -99.0


def _mouth_patch(frame, rect):
    import cv2
    import numpy as np
    mx, my, pw, ph = rect
    p = cv2.getRectSubPix(frame, (pw, ph), (mx, my))
    p = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
    return cv2.resize(p, (32, 20), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0


def analyze_faces(video: Path, start: float, end: float):
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    sw, sh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finder = FaceFinder(sw, sh)
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0)
    step = max(1, int(round(fps / (8 if finder.yunet is not None else 4))))
    nframes = int((end - start) * fps)
    tracks, sample_t = [], []
    for i in range(nframes):
        ok, frame = cap.read()
        if not ok:
            break
        t = i / fps
        for tr in tracks:
            if tr.rect is not None and t - tr.last_t < 1.5:
                p = _mouth_patch(frame, tr.rect)
                if tr.patch is not None:
                    tr.acc.append(float(np.mean(np.abs(p - tr.patch))))
                tr.patch = p
        if i % step:
            continue
        sample_t.append(t)
        matched = set()
        for f in sorted(finder.detect(frame), key=lambda f: -f["box"][2]):
            x, y, w, h = f["box"]
            c = (x + w / 2, y + h / 2)
            best, bd = None, 1e18
            for tr in tracks:
                if tr.id in matched or tr.last_t < t - 1.5:
                    continue
                bx, by, bw, bh = tr.box[-1]
                d = ((c[0] - (bx + bw / 2)) ** 2 + (c[1] - (by + bh / 2)) ** 2) ** 0.5
                if d < bd and d < 0.9 * max(w, bw):
                    best, bd = tr, d
            if best is None:
                best = Track(len(tracks))
                tracks.append(best)
            matched.add(best.id)
            mx, my, mw = f["mouth"]
            pw, ph = min(max(12, int(mw * 1.8)), sw), min(max(8, int(mw * 1.1)), sh)
            if best.acc:
                best.act[t] = float(np.mean(best.acc))
            best.acc = []
            best.rect = (mx, my, pw, ph)
            best.patch = _mouth_patch(frame, best.rect)
            best.last_t = t
            best.t.append(t)
            best.box.append((x, y, w, h))
        for tr in tracks:
            if tr.id not in matched:
                tr.acc = []
    cap.release()
    return {"fps": fps, "sw": sw, "sh": sh, "sample_t": np.array(sample_t, dtype=float), "tracks": tracks}


def pick_speakers(tracks, sample_t, speak_fn):
    import numpy as np
    n = len(sample_t)
    tracks = [tr for tr in tracks if len(tr.t) >= max(3, int(0.12 * n))]
    for tr in tracks:
        tr.by_t = dict(zip(tr.t, tr.box))
    ema = {tr.id: 0.0 for tr in tracks}
    all_acts = [a for tr in tracks for a in tr.act.values()]
    floor = 0.25 * float(np.percentile(all_acts, 90)) if all_acts else 0.0
    cur, last_switch, speak_n, miss = None, -99.0, 0, 0
    timeline = []
    for t in sample_t:
        for tr in tracks:
            a = tr.act.get(t)
            ema[tr.id] = ema[tr.id] * 0.92 if a is None else 0.5 * ema[tr.id] + 0.5 * a
        speaking = speak_fn(t)
        speak_n += 1 if speaking else 0
        present = [tr for tr in tracks if t in tr.by_t]
        if not present:
            timeline.append(cur)
            continue
        best = max(present, key=lambda tr: (ema[tr.id], tr.by_t[t][2]))
        pids = {tr.id for tr in present}
        if cur is None:
            if speak_n >= 3 or t > 1.2:
                cur, last_switch = best.id, t
        else:
            miss = 0 if cur in pids else miss + 1
            if miss >= 3:
                cur, last_switch, miss = best.id, t, 0
            elif (speaking and best.id != cur and ema[best.id] > 1.4 * ema[cur] + floor
                  and t - last_switch >= 1.6):
                new_start = max(last_switch + 0.8, t - 0.7)
                for j in range(len(timeline) - 1, -1, -1):
                    if sample_t[j] < new_start:
                        break
                    timeline[j] = best.id
                cur, last_switch = best.id, new_start
        timeline.append(cur)
    first = next((c for c in timeline if c is not None), None)
    timeline = [first if c is None else c for c in timeline]
    for tr in tracks:
        ts, arr = np.array(tr.t), np.array(tr.box)
        full = np.stack([np.interp(sample_t, ts, arr[:, j]) for j in range(4)], 1)
        pad = np.pad(full, ((2, 2), (0, 0)), mode="edge")
        tr.sm = np.stack([np.convolve(pad[:, j], np.ones(5) / 5, mode="valid") for j in range(4)], 1)
        pres = np.array([t in tr.by_t for t in sample_t], dtype=float)
        tr.pres = np.convolve(np.pad(pres, (2, 2), mode="edge"), np.ones(5) / 5, mode="valid") > 0
    return tracks, timeline


def box_at(tr, sample_t, t):
    import numpy as np
    if len(sample_t) == 0:
        return None
    i = min(len(sample_t) - 1, max(0, int(np.searchsorted(sample_t, t))))
    if not tr.pres[i]:
        return None
    return tuple(float(np.interp(t, sample_t, tr.sm[:, j])) for j in range(4))


# =====================================================================
# 7. B-ROLL (gambar AI, opsional)
# =====================================================================
def resolve_broll(choice: str) -> str:
    """'auto' -> openai bila OPENAI_API_KEY ada, lalu gemini bila GEMINI/GOOGLE_API_KEY ada, selain itu none."""
    if choice != "auto":
        return choice
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    return "none"


def make_broll(prompt: str, backend: str, path: Path, image_model: str = "", quality: str = "medium"):
    """Buat gambar vertikal dengan AI. Mengembalikan path atau None bila gagal / tidak diaktifkan."""
    if backend == "none" or not prompt:
        return None
    if path.exists():
        return path
    full = (f"{prompt}. Vertical 9:16 cinematic illustration, dramatic lighting, high detail, "
            "no text, no letters, no watermark.")
    try:
        import base64
        if backend == "openai":
            key = os.environ.get("OPENAI_API_KEY")
            if not key:
                return None
            models = [image_model] if image_model else list(OPENAI_IMAGE_MODELS)
            for mdl in models:
                r = requests.post("https://api.openai.com/v1/images/generations",
                                  headers={"Authorization": f"Bearer {key}"},
                                  json={"model": mdl, "prompt": full, "size": "1024x1536",
                                        "quality": quality, "n": 1}, timeout=300)
                if r.status_code == 200:
                    item = r.json()["data"][0]
                    if item.get("b64_json"):
                        path.write_bytes(base64.b64decode(item["b64_json"]))
                        return path
                    if item.get("url"):
                        path.write_bytes(requests.get(item["url"], timeout=120).content)
                        return path
                if r.status_code in (400, 403, 404) and mdl != models[-1]:
                    print(f"      Model gambar {mdl} tidak bisa dipakai ({r.status_code}), mencoba model berikutnya...")
                    continue
                print(f"      B-roll gagal ({r.status_code}): {r.text[:200]}")
                return None
            return None
        if backend == "gemini":
            key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            if not key:
                return None
            mdl = image_model or "gemini-2.5-flash-image"
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent",
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                json={"contents": [{"parts": [{"text": full}]}],
                      "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}}, timeout=300)
            if r.status_code != 200:
                print(f"      B-roll gagal ({r.status_code}): {r.text[:200]}")
                return None
            for p in r.json()["candidates"][0]["content"]["parts"]:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline:
                    path.write_bytes(base64.b64decode(inline["data"]))
                    return path
    except Exception as e:  # noqa: BLE001
        print(f"      B-roll gagal: {e}")
    return None


# =====================================================================
# 7b. SILUET: orang di-cutout, latar abu-abu, outline kuning menyala
# =====================================================================
SELFIE_URL = ("https://storage.googleapis.com/mediapipe-models/image_segmenter/"
              "selfie_segmenter/float16/latest/selfie_segmenter.tflite")
SELFIE_PATH = HERE / "models" / "selfie_segmenter.tflite"


def ensure_selfie_model():
    if SELFIE_PATH.exists() and SELFIE_PATH.stat().st_size > 50_000:
        return SELFIE_PATH
    try:
        import urllib.request
        SELFIE_PATH.parent.mkdir(parents=True, exist_ok=True)
        print("      Mengunduh model segmentasi orang (sekali saja)...")
        urllib.request.urlretrieve(SELFIE_URL, SELFIE_PATH)
        if SELFIE_PATH.stat().st_size > 50_000:
            return SELFIE_PATH
    except Exception as e:  # noqa: BLE001
        print(f"      Gagal mengunduh model segmentasi: {e}")
    return None


class PersonSegmenter:
    """Segmentasi orang. Urutan: mediapipe Tasks -> mediapipe lama -> rembg -> GrabCut (cadangan, kurang rapi)."""
    W, H = 360, 640            # resolusi kerja (cepat); mask di-resize ke 1080x1920

    def __init__(self, force=None):
        import cv2
        self.cv2 = cv2
        self.kind, self.prev = None, None
        order = [force] if force else ["mp_tasks", "mp_legacy", "rembg", "grabcut"]
        for kind in order:
            try:
                if kind == "mp_tasks":
                    import mediapipe as mp
                    from mediapipe.tasks import python as mpp
                    from mediapipe.tasks.python import vision
                    model = ensure_selfie_model()
                    if model is None:
                        raise RuntimeError("model tidak tersedia")
                    self.mp = mp
                    self.seg = vision.ImageSegmenter.create_from_options(vision.ImageSegmenterOptions(
                        base_options=mpp.BaseOptions(model_asset_path=str(model)),
                        running_mode=vision.RunningMode.IMAGE,
                        output_category_mask=True, output_confidence_masks=False))
                elif kind == "mp_legacy":
                    import mediapipe as mp
                    self.legacy = mp.solutions.selfie_segmentation.SelfieSegmentation(model_selection=0)
                elif kind == "rembg":
                    from rembg import new_session
                    self.session = new_session("u2netp")
                self.kind = kind
                break
            except Exception:  # noqa: BLE001
                continue
        if self.kind in (None, "grabcut"):
            self.kind = "grabcut"
            print("      Peringatan: mediapipe/rembg tidak bisa dipakai, siluet memakai GrabCut (kurang rapi). "
                  "Pasang: python -m pip install mediapipe  (atau rembg onnxruntime)")

    def reset(self):
        self.prev = None

    @staticmethod
    def _sane(m):
        """Jaga-jaga mask terbalik (latar terdeteksi sebagai orang): bila tepi bingkai lebih 'penuh' daripada tengah, balik."""
        edge = float((m[:6].mean() + m[-6:].mean() + m[:, :6].mean() + m[:, -6:].mean()) / 4)
        h, w = m.shape
        center = float(m[h // 4:3 * h // 4, w // 4:3 * w // 4].mean())
        return 1.0 - m if edge > 0.6 and center < edge else m

    def _raw(self, small, face_rect):
        cv2 = self.cv2
        import numpy as np
        if self.kind == "mp_tasks":
            rgb = np.ascontiguousarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
            res = self.seg.segment(self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb))
            return self._sane((res.category_mask.numpy_view() > 0).astype(np.float32))
        if self.kind == "mp_legacy":
            res = self.legacy.process(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
            return self._sane(res.segmentation_mask.astype(np.float32))
        if self.kind == "rembg":
            from PIL import Image
            from rembg import remove
            m = remove(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)), session=self.session, only_mask=True)
            return self._sane(np.array(m, dtype=np.float32) / 255.0)
        h, w = small.shape[:2]                       # GrabCut diinisialisasi dari kotak wajah
        if face_rect is None:
            rect = (int(w * 0.15), int(h * 0.12), int(w * 0.7), int(h * 0.86))
        else:
            fx, fy, fw, fh = [v * self.W / OUT_W for v in face_rect]
            x0, y0 = max(0, int(fx - 1.3 * fw)), max(0, int(fy - 0.5 * fh))
            rect = (x0, y0, max(8, min(w - x0 - 1, int(fw * 3.6))), max(8, h - y0 - 1))
        m = np.zeros((h, w), np.uint8)
        bg, fg = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
        try:
            cv2.grabCut(small, m, rect, bg, fg, 3, cv2.GC_INIT_WITH_RECT)
        except Exception:  # noqa: BLE001
            return np.zeros((h, w), np.float32)
        return np.where((m == 1) | (m == 3), 1.0, 0.0).astype(np.float32)

    def mask(self, img, face_rect=None):
        """img BGR 1080x1920 -> mask float32 0..1 ukuran sama (sudah dihaluskan antar-frame)."""
        cv2 = self.cv2
        import numpy as np
        small = cv2.resize(img, (self.W, self.H), interpolation=cv2.INTER_AREA)
        m = self._raw(small, face_rect)
        if self.prev is not None:
            m = 0.55 * m + 0.45 * self.prev          # redam kedipan antar-frame
        self.prev = m
        b = (m > 0.5).astype(np.uint8)
        n, lab, stats, _ = cv2.connectedComponentsWithStats(b, connectivity=8)
        if n > 2:                                    # buang gumpalan kecil yang salah deteksi
            big = stats[1:, cv2.CC_STAT_AREA].max()
            keep = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= 0.15 * big]
            b = np.isin(lab, keep).astype(np.uint8)
        b = cv2.morphologyEx(b, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        up = cv2.resize(b.astype(np.float32), (OUT_W, OUT_H), interpolation=cv2.INTER_LINEAR)
        return cv2.GaussianBlur(up, (0, 0), 2.0)


def apply_silhouette(img, mask, a):
    """Latar jadi abu-abu gelap, orang tetap berwarna, outline kuning menyala. a = intensitas 0..1."""
    import cv2
    import numpy as np
    if a <= 0.003:
        return img
    f = img.astype(np.float32)
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    bg = np.repeat((g * 0.30 + 62)[..., None], 3, 2)
    person = np.clip(f * 1.06 + 6, 0, 255)
    m3 = mask[..., None]
    comp = person * m3 + bg * (1 - m3)
    mb = (mask > 0.5).astype(np.uint8)
    ring = (cv2.dilate(mb, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19))) - mb).astype(np.float32)
    core = np.clip(cv2.GaussianBlur(ring, (0, 0), 1.6) * 1.6, 0, 1)[..., None]
    glow = cv2.GaussianBlur(ring, (0, 0), 16)[..., None]
    yellow = np.array([0, 229, 255], np.float32)     # BGR
    comp = comp * (1 - core) + yellow * core
    comp = np.clip(comp + yellow * glow * 0.75, 0, 255)
    return (f * (1 - a) + comp * a).astype(np.uint8)


# =====================================================================
# 8. RENDER KLIP
# =====================================================================
def norm_word(s: str) -> str:
    return re.sub(r"[^\w]", "", s.lower())


def build_chunks(words, keywords):
    """Kelompokkan kata jadi potongan subtitle 1-3 kata. words: [{w,s,e}] (waktu relatif klip)."""
    kw = {norm_word(x) for k in keywords for x in k.split()}
    chunks, cur = [], []

    def flush():
        if cur:
            chunks.append({"words": list(cur), "t0": cur[0]["s"], "t1": cur[-1]["e"]})
            cur.clear()

    for i, w in enumerate(words):
        if cur and sum(len(x["w"]) + 1 for x in cur) + len(w["w"]) > 20:
            flush()
        cur.append(w)
        gap = words[i + 1]["s"] - w["e"] if i + 1 < len(words) else 9.0
        if len(cur) >= 3 or re.search(r"[.,!?;:]$", w["w"]) or gap > 0.35:
            flush()
    flush()
    for i, c in enumerate(chunks):
        nxt = chunks[i + 1]["t0"] if i + 1 < len(chunks) else 1e9
        c["t1"] = max(c["t0"] + 0.15, min(c["t1"] + 0.2, nxt))
        c["parts"] = [(w["w"].upper(), YELLOW if norm_word(w["w"]) in kw else WHITE) for w in c["words"]]
    return chunks


def zoom_keys(words, overlays):
    """Zoom berganti mengikuti ritme bicara (jeda / akhir kalimat) + dorongan khusus saat overlay."""
    cycle = [1.0, 1.28, 1.08, 1.5]
    bounds = [0.0]
    for i, w in enumerate(words[1:], 1):
        gap = w["s"] - words[i - 1]["e"]
        sent_end = bool(re.search(r"[.?!]$", words[i - 1]["w"]))
        el = w["s"] - bounds[-1]
        if (el >= 2.4 and (gap >= 0.4 or sent_end)) or el >= 5.0:
            bounds.append(w["s"])
    base = [(b, cycle[i % len(cycle)]) for i, b in enumerate(bounds)]

    def base_at(t):
        v = base[0][1]
        for bt, bv in base:
            if bt <= t:
                v = bv
        return v

    keys = list(base)
    for o in overlays:
        keys = [k for k in keys if not (o["t0"] - 0.05 <= k[0] < o["t1"])]
        z = {"big_text": 1.45, "callout": 1.0, "bubble": 1.0, "broll": 1.0, "silhouette": 1.12}[o["type"]]
        keys.append((o["t0"], z))
        keys.append((o["t1"], base_at(o["t1"])))
    keys.sort()
    return keys


def side_keys(overlays):
    """Posisi horizontal wajah di layar: 0.5 normal, 0.74 saat callout/bubble (teks di kiri)."""
    keys = [(0.0, 0.5)]
    for o in overlays:
        if o["type"] in ("callout", "bubble"):
            keys.append((o["t0"], 0.74))
            keys.append((o["t1"], 0.5))
    keys.sort()
    return keys


def load_cover(path: Path):
    import cv2
    img = cv2.imread(str(path))
    if img is None:
        return None
    h, w = img.shape[:2]
    s = max(OUT_W * 1.15 / w, OUT_H * 1.15 / h)
    return cv2.resize(img, (int(w * s) + 1, int(h * s) + 1), interpolation=cv2.INTER_CUBIC)


def draw_arrows(img, u, cy_frac=0.42):
    import cv2
    import numpy as np
    cx, cy = OUT_W // 2, int(OUT_H * cy_frac)
    n = 8
    e = ease_back(u)
    for i in range(n):
        ang = -math.pi / 2 + (i + 0.5) * 2 * math.pi / n
        ux, uy = math.cos(ang), math.sin(ang)
        far, near = 1050, 470 + 60 * (i % 2)
        r1 = far - (far - near) * e
        r0 = r1 + 330
        p0 = (int(cx + ux * r0), int(cy + uy * r0))
        p1 = (int(cx + ux * r1), int(cy + uy * r1))
        cv2.line(img, p0, p1, RED_BGR, 24, cv2.LINE_AA)
        px, py = -uy, ux
        head = np.array([[cx + ux * (r1 - 60), cy + uy * (r1 - 60)],
                         [cx + ux * r1 + px * 46, cy + uy * r1 + py * 46],
                         [cx + ux * r1 - px * 46, cy + uy * r1 - py * 46]], np.int32)
        cv2.fillConvexPoly(img, head, RED_BGR, cv2.LINE_AA)


_SEGMENTER = None


def get_segmenter():
    global _SEGMENTER
    if _SEGMENTER is None:
        _SEGMENTER = PersonSegmenter()
        print(f"      Segmentasi orang untuk siluet: {_SEGMENTER.kind}")
    return _SEGMENTER


# =====================================================================
# 8b. MUSIK LATAR
# =====================================================================
MUSIC_DIR = HERE / "music"
MUSIC_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")


def music_db() -> float:
    """Seberapa pelan musik dibanding suara (dalam dB), dari env MUSIC_DB. Default -14 (musik 14 dB di bawah suara).
    Contoh: -10 = musik lebih keras, -18 = musik makin pelan. Harus nol atau negatif."""
    try:
        return max(-40.0, min(0.0, float(os.environ.get("MUSIC_DB", "-14"))))
    except ValueError:
        return -14.0


def pick_music():
    """Pilih lagu bergiliran acak: semua lagu dipakai dulu sebelum ada yang diulang.
    Daftar lagu yang sudah terpakai disimpan di music_used.json supaya berlaku antar-klip dan antar-video."""
    if not MUSIC_DIR.exists():
        return None
    tracks = sorted(p for p in MUSIC_DIR.iterdir() if p.is_file() and p.suffix.lower() in MUSIC_EXTS)
    if not tracks:
        return None
    state = HERE / "music_used.json"
    try:
        used = json.loads(state.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        used = []
    names = {p.name for p in tracks}
    used = [u for u in used if u in names]           # buang lagu yang sudah dihapus dari folder
    fresh = [p for p in tracks if p.name not in used]
    if not fresh:                                    # semua sudah terpakai -> putaran baru
        last = used[-1] if used else None
        used = []
        fresh = [p for p in tracks if p.name != last] or tracks   # hindari lagu sama berurutan di awal putaran
    choice = random.choice(fresh)
    used.append(choice.name)
    try:
        state.write_text(json.dumps(used, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return choice


def has_audio_stream(video: Path) -> bool:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                            "stream=index", "-of", "csv=p=0", str(video)],
                           capture_output=True, text=True)
        return r.stdout.strip() != ""
    except Exception:  # noqa: BLE001
        return True


def render_clip(video: Path, segments, clip, plan, idx, outdir: Path, broll_backend="none",
                image_model="", effects=True, image_quality="medium"):
    import cv2
    import numpy as np

    start, end = clip["start"], clip["end"]
    dur = end - start
    overlays = plan.get("overlays", [])
    keywords = plan.get("keywords", [])

    words = [{"w": w["w"], "s": w["start"] - start, "e": w["end"] - start}
             for s in segments for w in s["words"] if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]
    words = [w for w in words if w["w"]]
    chunks = build_chunks(words, keywords)

    # ---------- siapkan aset teks ----------
    f_sub = get_font("b", 58)
    for c in chunks:
        c["img"] = text_block([{"parts": c["parts"], "font": f_sub}], blur=7, shadow=0.95)

    for o in overlays:
        if o["type"] == "big_text":
            size = 170
            while size > 70:
                f = get_font("xb", size)
                from PIL import Image, ImageDraw
                m = ImageDraw.Draw(Image.new("L", (1, 1)))
                if max(m.textlength(l, font=f) for l in o["lines"]) <= 900:
                    break
                size -= 6
            f = get_font("xb", size)
            o["img"] = text_block([{"parts": [(l, YELLOW if i == 0 else WHITE)], "font": f}
                                   for i, l in enumerate(o["lines"])], spacing=0.95, blur=10)
        elif o["type"] == "callout":
            o["icon_img"] = icon_img(o["icon"])
            n = len(o["lines"])
            t0, t1 = o["t0"], o["t1"]
            for i, l in enumerate(o["lines"]):
                if l["t"] is None or not (t0 - 0.3 <= l["t"] <= t1):
                    l["t"] = t0 + (t1 - t0 - 0.8) * 0.8 * i / max(1, n - 1) if n > 1 else t0
                l["t"] = max(t0, l["t"])
                if l["big"]:
                    l["img"] = text_block([{"parts": [(l["text"].upper(), YELLOW if l["hl"] else WHITE)],
                                            "font": get_font("xb", 92)}], align="left", blur=8)
                    l["step"] = 118
                else:
                    l["img"] = text_block([{"parts": [(l["text"], WHITE)], "font": get_font("sb", 54)}],
                                          align="left", blur=7)
                    l["step"] = 84
        elif o["type"] == "bubble":
            o["bubble"] = Bubble(o["text"])
        elif o["type"] == "broll":
            o["cover"] = None
            if broll_backend != "none":
                p = make_broll(o["prompt"], broll_backend, outdir / f"broll_{idx}_{int(o['t0'] * 10)}.png",
                               image_model, image_quality)
                if p:
                    o["cover"] = load_cover(p)

    # ---------- analisis wajah ----------
    def speak_fn(t):
        return any(w["s"] - 0.15 <= t <= w["e"] + 0.25 for w in words)

    print("      Menganalisis wajah dan siapa yang berbicara...")
    info = analyze_faces(video, start, end)
    fps, sw, sh, sample_t = info["fps"], info["sw"], info["sh"], info["sample_t"]
    tracks, timeline = pick_speakers(info["tracks"], sample_t, speak_fn)
    by_id = {tr.id: tr for tr in tracks}
    switches = sum(1 for a, b in zip(timeline, timeline[1:]) if a != b)
    print(f"      Terdeteksi {len(tracks)} orang, {switches} kali pindah pembicara.")

    # jendela crop 9:16 terbesar yang muat di video sumber
    if sw / sh >= 9 / 16:
        hmax = float(sh)
    else:
        hmax = sw * 16 / 9
    heights = [by_id[c].sm[i, 3] for i, c in enumerate(timeline) if c is not None]
    fh = float(np.median(heights)) if heights else 0.0
    wh_base = hmax if fh <= 0 else min(hmax, max(0.55 * hmax, fh / FACE_FRAC))

    ofps = fps if fps <= 31 else fps / 2
    ostep = max(1, int(round(fps / ofps)))
    nf = int(dur * ofps)

    def sid_at(t):
        if len(sample_t) == 0:
            return None
        i = min(len(sample_t) - 1, max(0, int(np.searchsorted(sample_t, t, side="right")) - 1))
        return timeline[i]

    cam = np.zeros((nf, 2))
    last_sid, ts, cam_from = "init", None, None
    fallback = np.array([sw / 2, sh * 0.42])
    for k in range(nf):
        t = k / ofps
        sid = sid_at(t)
        b = box_at(by_id[sid], sample_t, t) if sid is not None else None
        tgt = np.array([b[0] + b[2] / 2, b[1] + b[3] / 2]) if b else (cam[k - 1] if k else fallback)
        if sid != last_sid:
            if last_sid != "init":
                ts, cam_from = t, cam[k - 1].copy()
            last_sid = sid
        cam[k] = (cam_from * (1 - ease_io((t - ts) / PAN_TIME)) + tgt * ease_io((t - ts) / PAN_TIME)
                  if (ts is not None and t - ts < PAN_TIME) else tgt)

    zkeys = zoom_keys(words, overlays)
    xkeys = side_keys(overlays)
    flashes = [0.0]
    for o in overlays:
        if o["type"] == "broll":
            flashes += [o["t0"], o["t1"]]
        elif o["type"] == "silhouette":
            flashes.append(o["t0"])

    # ---------- aset statis ----------
    x = np.arange(256, dtype=np.float32) / 255
    lut = np.clip(255 * (0.5 + (x - 0.5) * 1.08) + 2, 0, 255).astype(np.uint8)
    gy, gx = np.mgrid[0:OUT_H, 0:OUT_W].astype(np.float32)
    nx, ny = (gx / OUT_W - 0.5) * 2, (gy / OUT_H - 0.5) * 2
    shade = np.clip(1 - 0.22 * (nx ** 2 + ny ** 2), 0.62, 1)
    shade *= np.interp(gy[:, 0], [0, 0.10 * OUT_H, 0.5 * OUT_H, OUT_H], [0.82, 1, 1, 0.5])[:, None]
    shade = np.repeat((255 * shade)[..., None], 3, 2).astype(np.uint8)

    out_name = f"clip_{idx}_{re.sub(r'[^a-zA-Z0-9]+', '_', clip['title']).strip('_')[:40] or 'klip'}.mp4"

    # ---------- audio: suara asli + musik latar (opsional) ----------
    fade = ""
    if effects:
        fade = f"afade=t=in:st=0:d=0.25,afade=t=out:st={max(0, dur - 0.4):.2f}:d=0.4"

    music = pick_music()
    if music is not None:
        db = music_db()
        print(f"      Musik latar: {music.name} (musik {abs(db):.0f} dB di bawah suara)")
        tail = f",{fade}" if fade else ""
        # Suara dan musik sama-sama diratakan ke -16 LUFS dulu, baru musik diturunkan `db` dB.
        # Jadi volume asli file lagu tidak berpengaruh, dan suara selalu lebih dominan dari musik.
        voice_f = "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100,aformat=channel_layouts=stereo"
        music_f = f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100,aformat=channel_layouts=stereo,volume={db}dB"
        if has_audio_stream(video):
            # amix membagi tiap input jadi setengah, jadi volume=2 mengembalikannya; alimiter mencegah pecah/clipping
            fc = (f"[1:a:0]{voice_f}[v];[2:a]{music_f}[bg];"
                  f"[v][bg]amix=inputs=2:duration=first:dropout_transition=0,volume=2,alimiter=limit=0.89{tail}[a]")
        else:
            fc = f"[2:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100,volume=-6dB,alimiter=limit=0.89{tail}[a]"
        # input: 0 = frame rawvideo, 1 = video sumber, 2 = musik (di-loop)
        audio_in = ["-stream_loop", "-1", "-i", str(music)]
        audio_map = ["-filter_complex", fc, "-map", "0:v", "-map", "[a]"]
    else:
        audio_in = []
        audio_map = ["-map", "0:v", "-map", "1:a:0?"] + (["-af", fade] if fade else [])

    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{OUT_W}x{OUT_H}", "-r", f"{ofps:.4f}", "-i", "-",
           "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(video.resolve()),
           *audio_in,
           *audio_map,
           "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-t", f"{dur:.2f}", out_name]
    log = open(outdir / "ffmpeg.log", "wb")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log, cwd=outdir)

    segmenter = get_segmenter() if any(o["type"] == "silhouette" for o in overlays) else None
    sil_mask, prev_sil = None, False
    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0)
    frame = None
    ww_full = wh_base * 9 / 16
    try:
        for k in range(nf):
            ok = False
            for _ in range(ostep):
                ok, f_new = cap.read()
                if ok:
                    frame = f_new
            if frame is None:
                break
            t = k / ofps
            cx, cy = cam[k]

            active = next((o for o in overlays if o["t0"] <= t < o["t1"]), None)
            broll_on = active is not None and active["type"] == "broll"

            # ---- kamera: zoom + posisi wajah ----
            z, kt0 = key_val(zkeys, t, 0.2)
            xf, _ = key_val(xkeys, t, 0.3)
            if effects:
                z *= (1 + 0.04 * min((t - kt0) / 4.0, 1.0)) * (1 + 0.10 * (1 - ease_io(t / 0.5)))
            z = min(z, wh_base / (0.42 * hmax))
            we, he = ww_full / z, wh_base / z
            x0 = min(max(cx - xf * we, 0), sw - we)
            y0 = min(max(cy - 0.36 * he, 0), sh - he)
            s = OUT_W / we
            img = cv2.warpAffine(frame, np.float32([[s, 0, -x0 * s], [0, s, -y0 * s]]), (OUT_W, OUT_H),
                                 flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

            # ---- siluet: hitung mask orang dari frame yang sudah di-crop ----
            sil_on = active is not None and active["type"] == "silhouette" and segmenter is not None
            if sil_on:
                if not prev_sil:
                    segmenter.reset()
                    sil_mask = None
                if sil_mask is None or k % 2 == 0:       # mask dipakai ulang tiap 2 frame (hemat waktu)
                    face_rect = None
                    sid_now = sid_at(t)
                    fb = box_at(by_id[sid_now], sample_t, t) if sid_now is not None else None
                    if fb:
                        face_rect = ((fb[0] - x0) * s, (fb[1] - y0) * s, fb[2] * s, fb[3] * s)
                    sil_mask = segmenter.mask(img, face_rect)
            prev_sil = sil_on

            # ---- B-roll / mode mono dramatis ----
            if broll_on:
                u = (t - active["t0"]) / (active["t1"] - active["t0"])
                if active["cover"] is not None:
                    cv_img = active["cover"]
                    zz = 1.0 + 0.10 * u
                    ch, cw = cv_img.shape[:2]
                    ss = max(OUT_W / cw, OUT_H / ch) * zz
                    M = np.float32([[ss, 0, (OUT_W - cw * ss) / 2], [0, ss, (OUT_H - ch * ss) / 2]])
                    img = cv2.warpAffine(cv_img, M, (OUT_W, OUT_H), flags=cv2.INTER_LINEAR,
                                         borderMode=cv2.BORDER_REPLICATE)
                    if active["look"] == "mono":
                        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                        img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
                else:   # tanpa gambar AI: dorong zoom + hitam-putih dramatis dari video itu sendiri
                    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                    img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
                    img = cv2.convertScaleAbs(img, alpha=1.15, beta=-25)
            else:
                img = cv2.LUT(img, lut)
            cv2.multiply(img, shade, dst=img, scale=1 / 255.0)
            if sil_on and sil_mask is not None:
                ai = min(1.0, (t - active["t0"]) / 0.25) * min(1.0, (active["t1"] - t) / 0.2)
                img = apply_silhouette(img, sil_mask, ai)
            if broll_on and active.get("arrows"):
                draw_arrows(img, min(1.0, (t - active["t0"]) / 0.45))

            # ---- overlay ----
            if active is not None:
                a, sc = pop_anim(t, active["t0"], active["t1"])
                if active["type"] == "big_text":
                    blit(img, active["img"], OUT_W / 2, OUT_H * 0.775, 0.5, 0.5, a, sc)
                elif active["type"] == "callout":
                    ia, isc = pop_anim(t, active["t0"], active["t1"])
                    blit(img, active["icon_img"], 70, OUT_H * 0.15, 0.0, 0.0, ia, isc)
                    y = OUT_H * 0.15 + 150 + 60
                    out_a = 1.0
                    if t > active["t1"] - 0.2:
                        out_a = max(0.0, (active["t1"] - t) / 0.2)
                    for l in active["lines"]:
                        if t >= l["t"]:
                            la, lsc = pop_anim(t, l["t"], 1e9, tin=0.2)
                            blit(img, l["img"], 70 - 22, y + l["step"] / 2, 0.0, 0.5, la * out_a, lsc)
                        y += l["step"]
                elif active["type"] == "bubble":
                    b = active["bubble"]
                    prog = min(1.0, (t - active["t0"] - 0.15) / max(0.4, (active["t1"] - active["t0"]) * 0.6))
                    n = int(b.total * max(0.0, prog)) if prog > 0 else 1
                    blit(img, b.render(n if prog < 1 else b.total), 62, OUT_H * 0.15, 0.0, 0.0, a, sc)

            # ---- subtitle (tengah layar) ----
            for c in chunks:
                if c["t0"] - 0.02 <= t < c["t1"]:
                    a, sc = pop_anim(t, c["t0"], 1e9, tin=0.14)
                    if t > c["t1"] - 0.06:
                        a *= max(0.0, (c["t1"] - t) / 0.06)
                    blit(img, c["img"], OUT_W / 2, OUT_H * 0.60, 0.5, 0.5, a, sc)
                    break

            # ---- efek: kilatan, fade akhir ----
            if effects:
                for ft in flashes:
                    dt = t - ft
                    if 0 <= dt < 0.18:
                        al = 0.5 * (1 - dt / 0.18)
                        cv2.addWeighted(img, 1 - al, np.full_like(img, 255), al, 0, dst=img)
                if t > dur - 0.4:
                    img = (img.astype(np.float32) * max(0.0, (dur - t) / 0.4)).astype(np.uint8)
            proc.stdin.write(img.tobytes())
    finally:
        cap.release()
        try:
            proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        proc.wait()
        log.close()
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg gagal, lihat " + str(outdir / "ffmpeg.log"))
    return out_name


def get_duration(video: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(video)], capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


# =====================================================================
# MAIN
# =====================================================================
def main():
    ap = argparse.ArgumentParser(description="AI Clipper gaya AFTER (editan otomatis menyesuaikan video)")
    ap.add_argument("url", help="link video atau path file lokal")
    ap.add_argument("--clips", type=int, default=5)
    ap.add_argument("--backend", default="openai", choices=["openai", "gemini", "openrouter", "ollama"],
                    help="AI untuk memilih klip + rancangan edit (default: openai)")
    ap.add_argument("--model", default="", help="nama model (default sesuai backend; openai: gpt-5.4-mini)")
    ap.add_argument("--whisper", default="small", help="tiny/base/small/medium")
    ap.add_argument("--out", default="output")
    ap.add_argument("--height", type=int, default=1080, help="tinggi video unduhan (1080 lebih tajam setelah di-zoom)")
    ap.add_argument("--broll", default="auto", choices=["auto", "none", "openai", "gemini"],
                    help="gambar B-roll AI. auto = aktif bila OPENAI_API_KEY (atau GEMINI_API_KEY) ada; "
                         "none = B-roll jadi mode hitam-putih dramatis dari video itu sendiri")
    ap.add_argument("--image-model", default="", help="nama model gambar (default openai: gpt-image-2, cadangan gpt-image-1.5 / gpt-image-1)")
    ap.add_argument("--image-quality", default="medium", choices=["low", "medium", "high"],
                    help="kualitas gambar B-roll (low = paling murah/cepat)")
    ap.add_argument("--silhouette", default="auto", choices=["auto", "always", "off"],
                    help="efek siluet kuning. auto = AI yang memutuskan; always = paksa satu di akhir tiap klip; off = matikan")
    ap.add_argument("--no-plan", action="store_true", help="lewati rancangan AI: hanya zoom + subtitle")
    ap.add_argument("--no-effects", action="store_true", help="matikan zoom halus, kilatan, dan fade")
    args = ap.parse_args()

    if not args.model or (args.backend == "openai" and args.model == "hermes3"):
        args.model = DEFAULT_MODELS.get(args.backend, "")
    if not args.model:
        sys.exit(f"Backend {args.backend} butuh --model.")
    need = {"openai": ["OPENAI_API_KEY"], "openrouter": ["OPENROUTER_API_KEY"],
            "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"]}.get(args.backend)
    if need and not any(os.environ.get(k) for k in need):
        sys.exit(f"Set dulu environment variable {need[0]} (atau pakai --backend ollama).")
    broll = resolve_broll(args.broll)
    if broll == "openai" and not os.environ.get("OPENAI_API_KEY"):
        broll = "none"
    print(f"Backend: {args.backend} ({args.model}) | B-roll AI: {broll} | siluet: {args.silhouette}")

    try:
        import cv2, numpy, PIL  # noqa: F401,E401
    except ImportError:
        sys.exit("Pasang dulu: python -m pip install opencv-python numpy pillow")

    workdir = Path(args.out)
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        video = download_video(args.url, workdir, args.height)
    except RuntimeError as e:
        sys.exit(str(e))
    segments = transcribe(video, args.whisper, workdir)
    clips = pick_clips(segments, args.clips, args.backend, args.model, get_duration(video))

    print(f"[4/5] Merender {len(clips)} klip...")
    results = []
    for i, c in enumerate(clips, 1):
        print(f"  Klip {i}: {c['title']}  ({fmt(c['start'])} - {fmt(c['end'])})")
        if args.no_plan or not segments:
            plan = {"keywords": [], "overlays": []}
        else:
            print("      AI merancang elemen editan...")
            plan = plan_clip(segments, c, args.backend, args.model)
            kinds = [o["type"] for o in plan["overlays"]]
            print(f"      Elemen: {', '.join(kinds) if kinds else '(tidak ada)'}")
        plan = finalize_silhouette(plan, c["end"] - c["start"], args.silhouette)
        name = render_clip(video, segments, c, plan, i, workdir, broll, args.image_model,
                           effects=not args.no_effects, image_quality=args.image_quality)
        print(f"      ✓ {name}  ({fmt(c['start'])} - {fmt(c['end'])})")   # format dibaca server.py: ✓ file (waktu)
        results.append({**c, "file": name, "plan": plan})

    def clean(o):
        return {k: v for k, v in o.items() if k not in ("img", "icon_img", "bubble", "cover")}
    for r in results:
        r["plan"] = {"keywords": r["plan"]["keywords"],
                     "overlays": [clean({**o, "lines": [clean(l) for l in o["lines"]]} if "lines" in o and o["type"] == "callout"
                                       else o) for o in r["plan"]["overlays"]]}
    (workdir / "clips.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[5/5] Selesai! Hasil ada di folder: {workdir.resolve()}")


if __name__ == "__main__":
    for _st in (sys.stdout, sys.stderr):             # Windows: cegah error saat mencetak karakter non-ASCII ke pipe
        try:
            _st.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    _code = 0
    try:
        main()
    except SystemExit as e:
        _code = e.code if isinstance(e.code, int) else (1 if e.code else 0)
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
    sys.stdout.flush()
    sys.stderr.flush()
    # keluar langsung: library native (mediapipe / onnxruntime / opencv) kadang crash saat interpreter
    # dimatikan sehingga exit code != 0 walau semua klip sudah jadi, dan dashboard menandainya "Gagal".
    os._exit(_code)
