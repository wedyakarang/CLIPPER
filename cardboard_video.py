"""
cardboard_video.py
Foto objek -> video tutorial "membuat dari kardus" (9:16) + panduan tertulis + caption.

Alur:
  1. PLAN     Gemini membaca foto dan menyusun desain kardus + langkah + prompt adegan (murah, tanpa video)
              Kalau Gemini gagal, otomatis pindah ke OpenAI (ChatGPT) sebagai cadangan.
  2. KEYFRAME Gemini membuat gambar tiap adegan (foto dipakai sebagai acuan bentuk)
  3. CLIP     Veo mengubah tiap gambar adegan jadi klip video pendek (INI YANG BERBIAYA)
  4. MERGE    ffmpeg memotong dan menggabungkan klip jadi satu video 720x1280

Setup:
  pip install google-genai pillow openai
  set GEMINI_API_KEY=isi_key_kamu        (CMD)   |   $env:GEMINI_API_KEY="..."  (PowerShell)
  set OPENAI_API_KEY=isi_key_openai      (opsional, untuk cadangan tahap rencana)
  ffmpeg harus ada di PATH.

Pemakaian (CLI):
  python cardboard_video.py foto.jpg --plan-only      # cek rencana dulu, belum keluar biaya video
  python cardboard_video.py foto.jpg                  # lengkap, ada konfirmasi sebelum generate video
  python cardboard_video.py --list-models             # lihat nama model yang tersedia untuk key-mu

Nama model sering berganti. Kalau muncul error "model not found", ganti lewat env var:
  GEMINI_TEXT_MODEL, GEMINI_IMAGE_MODEL, GEMINI_VIDEO_MODEL, GEMINI_TEXT_FALLBACK, OPENAI_TEXT_MODEL
Harga Veo dihitung per detik video, cek ai.google.dev/gemini-api/docs/pricing.
"""

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image

TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-3.8-flash")
IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.8-flash-image")
VIDEO_MODEL = os.getenv("GEMINI_VIDEO_MODEL", "veo-3.8-fast-generate-preview")
VIDEO_TIMEOUT = 600  # detik per klip
# Model Gemini cadangan untuk tahap rencana (pisahkan dengan koma). Kosong secara default.
TEXT_FALLBACKS = [m.strip() for m in os.getenv("GEMINI_TEXT_FALLBACK", "").split(",") if m.strip()]
# Cadangan terakhir: OpenAI (dipakai hanya kalau OPENAI_API_KEY terisi). Pilih model yang mendukung gambar.
OPENAI_MODEL = os.getenv("OPENAI_TEXT_MODEL", "gpt-5.4-mini")
RETRY_CODES = {429, 500, 502, 503, 504}

STYLE = (
    "Photorealistic DIY craft video frame, vertical 9:16, plain light gray table, soft natural light, "
    "brown corrugated cardboard, a craftsperson's hands in frame, no text, no logos, no watermark."
)

PLAN_PROMPT = """You are a cardboard-craft designer. Look at the photo. The subject may be anything
(character, animal, vehicle, building, object).

Design a SIMPLIFIED, buildable low-poly cardboard version of the subject (flat cut pieces, slotted or
glued joints, scored folds). Be realistic about what can be made by hand from corrugated cardboard.

Return ONLY JSON with this exact shape:
{{
  "subject": "short name of the subject",
  "cardboard_design": "2-3 sentences (Indonesian): how the cardboard version is simplified and joined",
  "materials": ["Indonesian strings"],
  "tools": ["Indonesian strings"],
  "difficulty": "Mudah | Sedang | Sulit",
  "estimated_time": "Indonesian, e.g. 3-4 jam",
  "steps": [
    {{
      "title": "Indonesian, short",
      "instruction": "Indonesian, 2-3 sentences, concrete and doable",
      "scene_prompt": "English, one visual scene for a video frame showing this step"
    }}
  ],
  "caption": "Indonesian caption for Reels, 1-2 sentences",
  "hashtags": ["#tag1", "#tag2"]
}}

Rules for "steps": EXACTLY {scenes} items, in build order.
- Step 1 scene: flat cardboard sheet on the table with ruler, pencil and craft knife, top-down.
- Last step scene: the finished cardboard model held in both hands in front of a plain light background,
  clearly resembling the subject in the photo.
- Middle steps: marking pattern, cutting, assembling, adding details (adapt to the subject).
- Every scene_prompt: describe only what is visible; no text overlays, no logos.
"""


# ----------------------------------------------------------------------------- util

def _client() -> genai.Client:
    if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
        raise SystemExit("GEMINI_API_KEY belum diisi.")
    return genai.Client()


def _run(cmd: list[str]) -> None:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg gagal:\n{p.stderr[-800:]}")


def _retry(fn, tries: int = 4):
    """Ulangi panggilan API kalau server Google sibuk (503/429/5xx), dengan jeda yang makin lama."""
    delay = 8
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except genai_errors.APIError as e:
            code = getattr(e, "code", None)
            if code not in RETRY_CODES or attempt == tries:
                raise
            print(f"      Server Google sibuk (kode {code}), coba lagi dalam {delay} detik ({attempt}/{tries - 1})...")
            time.sleep(delay)
            delay *= 2


def list_models() -> None:
    for m in _client().models.list():
        print(m.name)


# ----------------------------------------------------------------------------- 1. plan

def _plan_openai(photo_path: str, scenes: int) -> str:
    """Cadangan: minta OpenAI membaca foto dan mengembalikan JSON rencana (teks mentah)."""
    from openai import OpenAI
    img = Image.open(photo_path).convert("RGB")
    img.thumbnail((1600, 1600))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    b64 = base64.b64encode(buf.getvalue()).decode()
    resp = OpenAI().chat.completions.create(
        model=OPENAI_MODEL,
        temperature=0.4,
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": [
            {"type": "text", "text": PLAN_PROMPT.format(scenes=scenes)},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]}],
    )
    return resp.choices[0].message.content


def analyze_photo(client: genai.Client, photo_path: str, scenes: int) -> dict:
    img = Image.open(photo_path)
    text, last_err = None, None

    # 1) Gemini (model utama, lalu model cadangan Gemini kalau ada)
    for model in [TEXT_MODEL] + [m for m in TEXT_FALLBACKS if m != TEXT_MODEL]:
        try:
            resp = _retry(lambda: client.models.generate_content(
                model=model,
                contents=[img, PLAN_PROMPT.format(scenes=scenes)],
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.4),
            ))
            text = resp.text
            break
        except genai_errors.APIError as e:
            last_err = e
            print(f"      Model {model} gagal ({getattr(e, 'code', '?')}).")

    # 2) OpenAI sebagai cadangan terakhir
    if text is None and os.getenv("OPENAI_API_KEY"):
        print(f"      Beralih ke OpenAI ({OPENAI_MODEL})...")
        try:
            text = _plan_openai(photo_path, scenes)
        except Exception as e:
            last_err = e
            print(f"      OpenAI juga gagal: {e}")

    if text is None:
        raise last_err or RuntimeError("Tidak ada model yang bisa dipakai.")

    try:
        plan = json.loads(text)
    except (ValueError, TypeError):
        raise RuntimeError(f"Respons rencana bukan JSON valid: {str(text)[:300]}")
    steps = plan.get("steps", [])
    if len(steps) < 2:
        raise RuntimeError("Rencana tidak berisi langkah yang cukup.")
    plan["steps"] = steps[:scenes]
    return plan


def write_guide(plan: dict, path: Path) -> None:
    lines = [f"# Cara membuat {plan.get('subject', 'objek')} dari kardus", ""]
    lines += [plan.get("cardboard_design", ""), ""]
    lines += [f"**Tingkat kesulitan:** {plan.get('difficulty', '-')}  ",
              f"**Perkiraan waktu:** {plan.get('estimated_time', '-')}", ""]
    lines += ["## Bahan"] + [f"- {x}" for x in plan.get("materials", [])] + [""]
    lines += ["## Alat"] + [f"- {x}" for x in plan.get("tools", [])] + [""]
    lines += ["## Langkah"]
    for i, s in enumerate(plan["steps"], 1):
        lines += [f"{i}. **{s.get('title', '')}** - {s.get('instruction', '')}"]
    lines += ["", "## Caption", plan.get("caption", ""), " ".join(plan.get("hashtags", []))]
    path.write_text("\n".join(lines), encoding="utf-8")


# ----------------------------------------------------------------------------- 2. keyframe

def make_keyframe(client: genai.Client, photo_path: str, scene_prompt: str, out_path: Path) -> tuple[bytes, str]:
    if out_path.exists():  # hemat biaya kalau dijalankan ulang
        return out_path.read_bytes(), "image/png"
    prompt = (
        f"{scene_prompt}\n{STYLE}\n"
        "The reference photo shows the subject being recreated; any finished cardboard model "
        "must clearly resemble that subject."
    )
    resp = _retry(lambda: client.models.generate_content(
        model=IMAGE_MODEL,
        contents=[prompt, Image.open(photo_path)],
        config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
    ))
    for part in (resp.parts or []):
        if getattr(part, "inline_data", None) and part.inline_data.data:
            data, mime = part.inline_data.data, part.inline_data.mime_type or "image/png"
            out_path.write_bytes(data)
            return data, mime
    raise RuntimeError("Model gambar tidak mengembalikan gambar (mungkin diblokir filter keamanan).")


# ----------------------------------------------------------------------------- 3. clip

def make_clip(client: genai.Client, image_bytes: bytes, mime: str, scene_prompt: str,
              out_path: Path, seconds: int) -> None:
    if out_path.exists():
        return
    prompt = f"{scene_prompt} Slow natural hand movement, steady camera, no text, no logos."
    operation = _retry(lambda: client.models.generate_videos(
        model=VIDEO_MODEL,
        prompt=prompt,
        image=types.Image(image_bytes=image_bytes, mime_type=mime),
        config=types.GenerateVideosConfig(aspect_ratio="9:16", duration_seconds=seconds, number_of_videos=1),
    ))
    t0 = time.time()
    while not operation.done:
        if time.time() - t0 > VIDEO_TIMEOUT:
            raise RuntimeError("Timeout menunggu klip video.")
        time.sleep(10)
        operation = client.operations.get(operation)
    if getattr(operation, "error", None):
        raise RuntimeError(f"Veo error: {operation.error}")
    resp = operation.response
    vids = getattr(resp, "generated_videos", None)
    if not vids:
        why = getattr(resp, "rai_media_filtered_reasons", None)
        raise RuntimeError(f"Veo tidak mengembalikan video (kemungkinan diblokir filter): {why}")
    client.files.download(file=vids[0].video)
    vids[0].video.save(str(out_path))


# ----------------------------------------------------------------------------- 4. merge

def merge_clips(clips: list[Path], out_path: Path, use_seconds: float) -> None:
    """Potong tiap klip, samakan format 720x1280/24fps tanpa audio, lalu gabungkan."""
    work = out_path.parent
    norm = []
    for i, c in enumerate(clips):
        n = work / f"norm_{i:02d}.mp4"
        _run(["ffmpeg", "-y", "-v", "error", "-i", str(c), "-t", str(use_seconds),
              "-vf", "scale=720:1280:force_original_aspect_ratio=decrease,"
                     "pad=720:1280:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
              "-an", "-c:v", "libx264", "-crf", "20", "-preset", "medium", str(n)])
        norm.append(n)
    lst = work / "concat.txt"
    lst.write_text("".join(f"file '{n.resolve().as_posix()}'\n" for n in norm), encoding="utf-8")
    _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
          "-c", "copy", "-movflags", "+faststart", str(out_path)])


# ----------------------------------------------------------------------------- orchestrator

def make_cardboard_video(photo_path: str, out_dir: str = "output_cardboard", scenes: int = 5,
                         clip_seconds: int = 4, use_seconds: float = 2.5,
                         plan_only: bool = False, confirm: bool = True) -> dict:
    """
    Return dict: {"plan": {...}, "guide": path, "video": path | None}
    Dari server.py panggil dengan confirm=False. Video hasil bisa langsung dikirim ke
    facebook_uploader.upload_reel(result["video"], caption=...).
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    client = _client()

    print(f"[1/4] Membaca foto dan menyusun rencana ({TEXT_MODEL})...")
    plan = analyze_photo(client, photo_path, scenes)
    (out / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    guide = out / "panduan.md"
    write_guide(plan, guide)
    print(f"      Objek: {plan.get('subject')}  |  {len(plan['steps'])} adegan  |  panduan: {guide}")

    if plan_only:
        return {"plan": plan, "guide": str(guide), "video": None}

    total = len(plan["steps"]) * clip_seconds
    if confirm:
        print(f"\nAkan membuat {len(plan['steps'])} klip x {clip_seconds} detik = {total} detik video "
              f"({VIDEO_MODEL}). Ini berbayar per detik.")
        if input("Lanjut? (y/n): ").strip().lower() != "y":
            return {"plan": plan, "guide": str(guide), "video": None}

    clips = []
    for i, step in enumerate(plan["steps"], 1):
        print(f"[2/4] Adegan {i}: gambar...")
        data, mime = make_keyframe(client, photo_path, step["scene_prompt"], out / f"scene_{i:02d}.png")
        print(f"[3/4] Adegan {i}: klip video (bisa 1-3 menit)...")
        clip = out / f"clip_{i:02d}.mp4"
        make_clip(client, data, mime, step["scene_prompt"], clip, clip_seconds)
        clips.append(clip)

    print("[4/4] Menggabungkan klip...")
    final = out / "final.mp4"
    merge_clips(clips, final, min(use_seconds, clip_seconds))
    print(f"Selesai: {final}")
    return {"plan": plan, "guide": str(guide), "video": str(final)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Foto -> video tutorial kardus")
    ap.add_argument("photo", nargs="?")
    ap.add_argument("--out", default="output_cardboard")
    ap.add_argument("--scenes", type=int, default=5)
    ap.add_argument("--clip-seconds", type=int, default=4, help="durasi tiap klip Veo (4, 6, atau 8)")
    ap.add_argument("--use-seconds", type=float, default=2.5, help="detik yang dipakai dari tiap klip")
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--yes", action="store_true", help="lewati konfirmasi biaya")
    ap.add_argument("--list-models", action="store_true")
    a = ap.parse_args()

    if a.list_models:
        list_models()
        sys.exit(0)
    if not a.photo:
        ap.error("path foto wajib diisi")
    make_cardboard_video(a.photo, a.out, a.scenes, a.clip_seconds, a.use_seconds,
                         plan_only=a.plan_only, confirm=not a.yes)
