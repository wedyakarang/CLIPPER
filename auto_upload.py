#!/usr/bin/env python3
"""
auto_upload.py: upload otomatis hasil ai_clipper.py ke YouTube Shorts + TikTok lewat Buffer (paket GRATIS).

Alur per klip:
  1. AI membuat judul, deskripsi, caption, hashtag dari transkrip klip (Ollama lokal = gratis)
  2. Video diunggah ke Cloudinary (gratis) -> dapat URL publik permanen
  3. Buffer API (createPost) menjadwalkan posting ke channel YouTube dan TikTok

Aman dijalankan berulang: klip yang sudah terkirim dicatat di upload_state.json dan dilewati.

Persiapan (sekali saja): lihat PANDUAN di jawaban / README. Isi file .env di folder yang sama:
  BUFFER_API_KEY=...
  CLOUDINARY_CLOUD_NAME=...
  CLOUDINARY_API_KEY=...
  CLOUDINARY_API_SECRET=...

Pemakaian:
  python auto_upload.py --list-channels                       # lihat ID channel Buffer-mu
  python auto_upload.py --out output --dry-run --only 1       # uji tanpa mengirim apa pun
  python auto_upload.py --out output --only 1                 # kirim 1 klip dulu (uji nyata)
  python auto_upload.py --out output                          # kirim semua (masuk antrean Buffer)
  python auto_upload.py --out output --start 2026-11-02 --times 12:00,18:00 --utc-offset 7
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
BUFFER_API = "https://api.buffer.com"
YT_CATEGORIES = {"education": "27", "tech": "28", "entertainment": "24", "howto": "26", "people": "22",
                 "news": "25", "comedy": "23", "gaming": "20", "music": "10"}


# ---------------------------------------------------------------- util
def load_dotenv():
    """Baca .env sederhana (tanpa pustaka tambahan). Variabel yang sudah ada di sistem tidak ditimpa."""
    p = HERE / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def need_env(name):
    v = os.environ.get(name)
    if not v:
        sys.exit(f"Variabel {name} belum diisi. Isi di file .env (lihat panduan).")
    return v


def gstr(s: str) -> str:
    """String literal GraphQL yang aman (escape tanda kutip, baris baru, dll)."""
    return json.dumps(s, ensure_ascii=False)


def slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_")[:40] or "klip"


# ---------------------------------------------------------------- Buffer
def gql(query, variables=None, tries=4):
    key = need_env("BUFFER_API_KEY")
    body = {"query": query}
    if variables:
        body["variables"] = variables
    last = ""
    for attempt in range(tries):
        r = requests.post(BUFFER_API, json=body, timeout=90,
                          headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            j = r.json()
        except ValueError:
            j = {}
        errs = j.get("errors") or []
        retry = None
        for e in errs:
            retry = (e.get("extensions") or {}).get("retryAfter") or retry
        if r.status_code == 429 or retry:
            wait = int(retry or 30) + 1
            print(f"      Kena batas kecepatan Buffer, menunggu {wait} detik...")
            time.sleep(wait)
            continue
        if r.status_code >= 400 or (errs and not j.get("data")):
            last = f"HTTP {r.status_code}: {json.dumps(errs or r.text[:300], ensure_ascii=False)[:500]}"
            if r.status_code in (401, 403):
                sys.exit(f"Buffer menolak API key ({r.status_code}). Buat ulang di publish.buffer.com/settings/api")
            time.sleep(3 * (attempt + 1))
            continue
        return j["data"]
    raise RuntimeError(f"Buffer API gagal: {last}")


def list_channels():
    orgs = gql("query GetOrganizations { account { organizations { id name } } }")["account"]["organizations"]
    out = []
    for o in orgs:
        chans = gql("query GetChannels($organizationId: OrganizationId!) "
                    "{ channels(input: { organizationId: $organizationId }) { id name service } }",
                    {"organizationId": o["id"]})["channels"]
        for c in chans:
            out.append({"org": o["name"], "id": c["id"], "name": c["name"], "service": str(c["service"])})
    return out


def pick_channel(channels, service, forced):
    if forced:
        return forced
    m = [c for c in channels if c["service"].lower() == service]
    if len(m) == 1:
        return m[0]["id"]
    if not m:
        sys.exit(f"Tidak ada channel {service} di Buffer. Hubungkan dulu di publish.buffer.com lalu coba lagi.")
    sys.exit(f"Ada {len(m)} channel {service}. Pilih satu dengan --{'yt' if service == 'youtube' else 'tt'}-channel ID "
             "(lihat ID dengan --list-channels).")


def build_mutation(text, channel_id, video_url, metadata, due_at=None, thumb_ms=None):
    mode = f'mode: customScheduled\n    dueAt: {gstr(due_at)}' if due_at else "mode: addToQueue"
    vmeta = f" metadata: {{ thumbnailOffset: {int(thumb_ms)} }}" if thumb_ms else ""
    return f"""mutation CreatePost {{
  createPost(
    input: {{
      text: {gstr(text)}
      channelId: {gstr(channel_id)}
      schedulingType: automatic
      {mode}
      assets: [{{ video: {{ url: {gstr(video_url)}{vmeta} }} }}]
      {metadata}
    }}
  ) {{
    ... on PostActionSuccess {{ post {{ id }} }}
    ... on MutationError {{ message }}
  }}
}}"""


def yt_metadata(title, category_id, ai_label, privacy=None):
    priv = f" privacy: {privacy}" if privacy and re.fullmatch(r"[A-Za-z_]+", privacy) else ""
    return (f"metadata: {{ youtube: {{ title: {gstr(title[:100])} categoryId: {gstr(category_id)} "
            f"isAiGenerated: {'true' if ai_label else 'false'}{priv} }} }}")


def tt_metadata(ai_label):
    return f"metadata: {{ tiktok: {{ isAiGenerated: {'true' if ai_label else 'false'} }} }}"


def create_post(mutation):
    """-> (post_id | None, pesan_error | None)"""
    d = gql(mutation)["createPost"]
    if d.get("post"):
        return d["post"]["id"], None
    return None, d.get("message", "error tidak diketahui")


# ---------------------------------------------------------------- Cloudinary
def cloudinary_upload(path: Path):
    cn = need_env("CLOUDINARY_CLOUD_NAME")
    key = need_env("CLOUDINARY_API_KEY")
    secret = need_env("CLOUDINARY_API_SECRET")
    mb = path.stat().st_size / 1e6
    if mb > 95:
        print(f"      Peringatan: file {mb:.0f} MB, paket gratis Cloudinary biasanya membatasi ukuran upload "
              "(cek batas terbaru). Turunkan kualitas (crf) kalau gagal.")
    ts = int(time.time())
    public_id = f"clips/{slug(path.stem)}_{ts}"
    sig = hashlib.sha1(f"public_id={public_id}&timestamp={ts}{secret}".encode()).hexdigest()
    with open(path, "rb") as f:
        r = requests.post(f"https://api.cloudinary.com/v1_1/{cn}/video/upload",
                          data={"api_key": key, "timestamp": ts, "public_id": public_id, "signature": sig},
                          files={"file": f}, timeout=900)
    if r.status_code != 200:
        raise RuntimeError(f"Cloudinary gagal ({r.status_code}): {r.text[:300]}")
    return r.json()["secure_url"]


def check_url(url):
    """Pastikan URL publik, langsung ke file video (syarat Buffer)."""
    try:
        r = requests.head(url, allow_redirects=False, timeout=30)
        ok = r.status_code == 200 and "video" in r.headers.get("Content-Type", "")
        return ok, f"HTTP {r.status_code} {r.headers.get('Content-Type', '')}"
    except Exception as e:  # noqa: BLE001
        return False, str(e)


# ---------------------------------------------------------------- metadata AI
META_PROMPT = """Kamu ahli copywriting untuk YouTube Shorts dan TikTok.
Dari transkrip klip berikut, buat metadata unggahan. Gunakan bahasa yang sama dengan transkrip.

Aturan:
- title: maks 60 karakter, menarik, mengandung kata kunci topik, JANGAN menipu (isi video harus sesuai judul), maks 1 emoji.
- description: 2-3 kalimat. Kalimat pertama = hook. Boleh ajakan berkomentar.
- caption: untuk TikTok, maks 120 karakter, ada hook.
- hashtags: 4-5 hashtag relevan TANPA tanda #, satu kata tiap hashtag.
- category: salah satu dari education, tech, entertainment, howto, people, news, comedy, gaming, music.

Balas HANYA JSON valid:
{{"title":"...","description":"...","caption":"...","hashtags":["..",".."],"category":"education"}}

Judul sementara klip: {title}
TRANSKRIP:
{transcript}
"""


def make_meta(clip, segments, backend, model, cta, base_tags):
    lines = [s["text"] for s in segments if s["end"] > clip["start"] and s["start"] < clip["end"]]
    data = None
    if lines:
        try:
            sys.path.insert(0, str(HERE))
            from ai_clipper import ask_json
            data = ask_json(META_PROMPT.format(title=clip["title"], transcript="\n".join(lines)[:6000]),
                            backend, model, tries=3)
        except Exception as e:  # noqa: BLE001
            print(f"      AI metadata gagal ({e}), memakai judul dasar.")
    data = data or {}
    title = str(data.get("title") or clip["title"]).strip()[:100]
    tags = [re.sub(r"[^\w]", "", str(t)) for t in (data.get("hashtags") or [])]
    tags = [t for t in tags if t][:5] or [re.sub(r"[^\w]", "", t) for t in base_tags]
    tag_line = " ".join(f"#{t}" for t in tags)
    desc = str(data.get("description") or title).strip()
    caption = str(data.get("caption") or title).strip()[:140]
    return {
        "title": title,
        "yt_text": f"{desc}\n\n{cta}\n\n#Shorts {tag_line}".strip(),
        "tt_text": f"{caption} {tag_line}".strip()[:300],
        "category": YT_CATEGORIES.get(str(data.get("category", "")).lower(), "22"),
    }


# ---------------------------------------------------------------- jadwal
def slots(start, times, utc_offset, n):
    """n waktu jadwal (UTC, format ISO) mulai tanggal `start` (waktu lokal) pada jam-jam `times`."""
    day0 = datetime.strptime(start, "%Y-%m-%d")
    hhmm = [tuple(int(x) for x in t.split(":")) for t in times]
    out = []
    for i in range(n):
        d = day0 + timedelta(days=i // len(hhmm))
        h, m = hhmm[i % len(hhmm)]
        local = d.replace(hour=h, minute=m)
        utc = (local - timedelta(hours=utc_offset)).replace(tzinfo=timezone.utc)
        out.append(utc)
    return out


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ---------------------------------------------------------------- main
def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description="Upload otomatis klip ke YouTube Shorts + TikTok via Buffer (gratis)")
    ap.add_argument("--out", default="output", help="folder hasil ai_clipper.py")
    ap.add_argument("--list-channels", action="store_true", help="tampilkan channel Buffer lalu keluar")
    ap.add_argument("--platforms", default="youtube,tiktok")
    ap.add_argument("--yt-channel", default="", help="ID channel YouTube (kalau lebih dari satu)")
    ap.add_argument("--tt-channel", default="", help="ID channel TikTok (kalau lebih dari satu)")
    ap.add_argument("--backend", default="ollama", choices=["ollama", "openrouter", "gemini", "openai"])
    ap.add_argument("--model", default="hermes3")
    ap.add_argument("--start", default="", help="tanggal mulai jadwal YYYY-MM-DD (waktu lokal). Kosong = antrean Buffer")
    ap.add_argument("--times", default="", help="jam posting per hari, mis. 12:00,18:00,20:00")
    ap.add_argument("--utc-offset", type=float, default=7.0, help="selisih jam lokal dari UTC (WIB=7, WITA=8, WIT=9)")
    ap.add_argument("--cta", default="Follow untuk konten baru setiap hari 🔔")
    ap.add_argument("--base-tags", default="fyp,viral,tips")
    ap.add_argument("--ai-label", action="store_true", help="tandai konten sebagai buatan/diedit AI (bila B-roll AI dipakai)")
    ap.add_argument("--yt-privacy", default="", help="opsional, nama enum YoutubePrivacy dari API Explorer Buffer")
    ap.add_argument("--only", type=int, default=0, help="proses hanya N klip belum terkirim")
    ap.add_argument("--dry-run", action="store_true", help="uji: tidak upload dan tidak membuat posting")
    args = ap.parse_args()
    if args.backend == "openai" and args.model == "hermes3":
        args.model = "gpt-5.4-mini"

    if args.list_channels:
        for c in list_channels():
            print(f"{c['service']:<12} {c['name']:<30} id={c['id']}   (org: {c['org']})")
        return

    out = Path(args.out)
    clips_f, trans_f = out / "clips.json", out / "transcript.json"
    if not clips_f.exists():
        sys.exit(f"{clips_f} tidak ditemukan. Jalankan ai_clipper.py dulu.")
    clips = json.loads(clips_f.read_text(encoding="utf-8"))
    segments = json.loads(trans_f.read_text(encoding="utf-8")) if trans_f.exists() else []
    state_f = out / "upload_state.json"
    state = json.loads(state_f.read_text(encoding="utf-8")) if state_f.exists() else {}

    platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    channel = {}
    if not args.dry_run:
        chans = list_channels()
        if "youtube" in platforms:
            channel["youtube"] = pick_channel(chans, "youtube", args.yt_channel)
        if "tiktok" in platforms:
            channel["tiktok"] = pick_channel(chans, "tiktok", args.tt_channel)
    else:
        channel = {p: "DRY_RUN_CHANNEL" for p in platforms}

    sched = None
    if args.start and args.times:
        sched = slots(args.start, [t.strip() for t in args.times.split(",")], args.utc_offset, len(clips))
    elif args.start or args.times:
        sys.exit("Isi --start DAN --times bersamaan, atau kosongkan keduanya untuk memakai antrean Buffer.")

    done_n = 0
    for i, c in enumerate(clips):
        f = out / c["file"]
        st = state.setdefault(c["file"], {})
        if all(st.get(p) for p in platforms):
            continue
        if not f.exists():
            print(f"[{i + 1}] {c['file']} tidak ada, dilewati.")
            continue
        if args.only and done_n >= args.only:
            break
        done_n += 1
        print(f"[{i + 1}/{len(clips)}] {c['title']}")

        if "meta" not in st:
            print("      AI membuat judul/deskripsi/hashtag...")
            st["meta"] = make_meta(c, segments, args.backend, args.model, args.cta, args.base_tags.split(","))
        m = st["meta"]
        print(f"      Judul   : {m['title']}")
        print(f"      Caption : {m['tt_text']}")

        due = None
        if sched:
            when = sched[i]
            if when <= datetime.now(timezone.utc) + timedelta(minutes=5):
                print("      Peringatan: waktu jadwal sudah lewat / terlalu dekat, klip ini dilewati. Ubah --start.")
                continue
            due = iso(when)
            print(f"      Jadwal  : {due} (UTC)")

        if args.dry_run:
            url = "https://example.com/DRY_RUN.mp4"
        else:
            if not st.get("url"):
                print("      Mengunggah ke Cloudinary...")
                st["url"] = cloudinary_upload(f)
                state_f.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            ok, info = check_url(st["url"])
            if not ok:
                print(f"      URL video belum bisa diakses publik ({info}). Dilewati, coba lagi nanti.")
                continue
            url = st["url"]

        stop = False
        for p in platforms:
            if st.get(p):
                continue
            if p == "youtube":
                mut = build_mutation(m["yt_text"], channel[p], url,
                                     yt_metadata(m["title"], m["category"], args.ai_label, args.yt_privacy or None), due)
            else:
                mut = build_mutation(m["tt_text"], channel[p], url, tt_metadata(args.ai_label), due, thumb_ms=1000)
            if args.dry_run:
                print(f"      [dry-run] mutation {p}:\n" + "\n".join("        " + l for l in mut.splitlines()))
                continue
            pid, err = create_post(mut)
            if pid:
                st[p] = pid
                print(f"      [OK] {p} terjadwal (post id {pid})")
            else:
                print(f"      [GAGAL] {p} ditolak Buffer: {err}")
                if re.search(r"limit|queue|full|maximum", err or "", re.I):
                    print("      Antrean/batas paket gratis tercapai. Jalankan lagi setelah beberapa posting terbit.")
                    stop = True
                    break
            state_f.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            time.sleep(1)
        state_f.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        if stop:
            break
    print("Selesai." if not args.dry_run else "Dry-run selesai (tidak ada yang dikirim).")


if __name__ == "__main__":
    for _st in (sys.stdout, sys.stderr):      # Windows: cegah error saat mencetak emoji / karakter non-ASCII
        try:
            _st.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    main()
