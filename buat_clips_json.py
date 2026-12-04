#!/usr/bin/env python3
"""buat_clips_json.py: membuat clips.json dari file clip_*.mp4 yang sudah ada di satu folder,
supaya auto_upload.py bisa dijalankan walau ai_clipper.py berhenti sebelum selesai.

Pemakaian:
    python buat_clips_json.py jobs\\tes1
Judul diambil dari nama file (garis bawah jadi spasi). Jam mulai/selesai tidak diketahui,
jadi AI membuat metadata dari judul saja (bukan dari isi ucapan).
"""
import json
import re
import sys
from pathlib import Path


def main():
    if len(sys.argv) < 2:
        sys.exit("Pemakaian: python buat_clips_json.py FOLDER")
    d = Path(sys.argv[1])
    files = sorted(d.glob("clip_*.mp4"), key=lambda p: int(re.match(r"clip_(\d+)_", p.name).group(1))
                   if re.match(r"clip_(\d+)_", p.name) else 0)
    if not files:
        sys.exit(f"Tidak ada file clip_*.mp4 di {d}")
    target = d / "clips.json"
    if target.exists():
        sys.exit(f"{target} sudah ada, tidak ditimpa.")
    out = []
    for f in files:
        title = re.sub(r"^clip_\d+_", "", f.stem).replace("_", " ").strip() or "klip"
        out.append({"start": 0.0, "end": 0.0, "title": title, "file": f.name})
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(out)} klip dicatat di {target}:")
    for o in out:
        print(f"  - {o['file']}  ->  {o['title']}")


if __name__ == "__main__":
    main()
