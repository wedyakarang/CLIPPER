#!/usr/bin/env python3
"""
patch_upload.py: menambahkan opsi --upload dan --upload-args ke ai_clipper.py milikmu (aman, ada cadangan).

Pemakaian:   python patch_upload.py ai_clipper.py
Hasil:       ai_clipper.py diubah, cadangan asli disimpan sebagai ai_clipper.py.bak
"""
import shutil
import sys
from pathlib import Path

path = Path(sys.argv[1] if len(sys.argv) > 1 else "ai_clipper.py")
if not path.exists():
    sys.exit(f"File {path} tidak ditemukan.")
src = path.read_text(encoding="utf-8")
if "--upload-args" in src:
    sys.exit("Sudah ditambal sebelumnya, tidak ada yang diubah.")

ANCHOR_ARGS = '    args = ap.parse_args()\n'
ANCHOR_END = '    print(f"[5/5] Selesai! Hasil ada di folder: {workdir.resolve()}")\n'
if src.count(ANCHOR_ARGS) != 1 or src.count(ANCHOR_END) != 1:
    sys.exit("Struktur ai_clipper.py berbeda dari yang diharapkan, tidak diubah. Kirim file-nya ke saya.")

ADD_ARGS = '''    ap.add_argument("--upload", action="store_true",
                    help="setelah render, kirim klip otomatis ke YouTube Shorts + TikTok lewat Buffer (auto_upload.py)")
    ap.add_argument("--upload-args", default="",
                    help='opsi tambahan untuk auto_upload.py, mis. "--start 2026-11-02 --times 12:00,18:00"')
'''
ADD_END = '''
    if args.upload:
        import shlex
        print("[+] Mengirim klip ke Buffer (YouTube + TikTok)...")
        sys.stdout.flush()
        cmd = [sys.executable, str(HERE / "auto_upload.py"), "--out", str(workdir),
               "--backend", args.backend, "--model", args.model, *shlex.split(args.upload_args)]
        subprocess.run(cmd, check=False)
'''
src = src.replace(ANCHOR_ARGS, ADD_ARGS + ANCHOR_ARGS).replace(ANCHOR_END, ANCHOR_END + ADD_END)
compile(src, str(path), "exec")                 # pastikan hasil akhirnya valid
shutil.copy(path, str(path) + ".bak")
path.write_text(src, encoding="utf-8")
print(f"Selesai. {path} sekarang punya --upload. Cadangan: {path}.bak")
