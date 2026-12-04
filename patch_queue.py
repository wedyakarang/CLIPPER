#!/usr/bin/env python3
"""patch_queue.py: menambal server.py supaya memakai antrean upload harian (auto_queue.py).

Pemakaian (sekali saja, di folder yang sama dengan server.py):
    python patch_queue.py server.py
Cadangan server.py asli disimpan sebagai server.py.bak. Setelah berhasil, file ini boleh dihapus.
"""
import re
import shutil
import sys
from pathlib import Path

path = Path(sys.argv[1] if len(sys.argv) > 1 else "server.py")
if not path.is_file():
    sys.exit(f"{path} tidak ditemukan. Jalankan dari folder clipper: python patch_queue.py server.py")
src = path.read_text(encoding="utf-8")
if "auto_queue" in src:
    sys.exit("server.py sudah ditambal sebelumnya. Tidak ada yang diubah.")

# 1) import
src, n1 = re.subn(r"^(from pathlib import Path[ \t]*)$",
                  lambda m: m[1] + "\n\nimport auto_queue", src, count=1, flags=re.M)

# 2) tiap klip baru masuk antrean (ada 2 tempat: mode anak-anak dan mode podcast)
src, n2 = re.subn(r"^([ \t]*)s\[\"clips\"\]\.append\(clip\)[ \t]*$",
                  lambda m: m[0] + "\n" + m[1] + "auto_queue.enqueue(jid, clip)", src, flags=re.M)

# 3) judul yang dibuat lewat tombol di web ikut tersimpan di antrean
src, n3 = re.subn(r"^([ \t]*)self\.reply\(200, \{\"title\": t\}\)[ \t]*$",
                  lambda m: m[1] + "auto_queue.set_title(m[1], m[2], t)\n" + m[0],
                  src, count=1, flags=re.M)

# 4) endpoint /api/queue
src, n4 = re.subn(r"^([ \t]*)m = re\.fullmatch\(r\"/api/jobs/\(\[0-9a-f\]\{12\}\)\", path\)[ \t]*$",
                  lambda m: (m[1] + "if path == \"/api/queue\":\n" + m[1] +
                             "    return self.reply(200, auto_queue.snapshot())\n" + m[0]),
                  src, count=1, flags=re.M)

# 5) jalankan penjadwal saat server mulai
src, n5 = re.subn(r"^([ \t]*)threading\.Timer\(1, lambda: webbrowser\.open\(.*\)\)\.start\(\)[ \t]*$",
                  lambda m: (m[1] + "auto_queue.start(ROOT, JOBS, state, make_title, DEFAULT_MODEL,\n" +
                             m[1] + "                 import_existing_clips=\"--import-existing\" in sys.argv,\n" +
                             m[1] + "                 force=\"--upload-now\" in sys.argv)\n" + m[0]),
                  src, count=1, flags=re.M)

if (n1, n2, n3, n4, n5) != (1, 2, 1, 1, 1):
    sys.exit(f"Bentuk server.py-mu berbeda dari yang saya kira (cocok: {n1},{n2},{n3},{n4},{n5}; "
             "seharusnya 1,2,1,1,1). Tidak ada yang diubah. Kirim server.py-mu ke saya.")

shutil.copy(path, path.with_name(path.name + ".bak"))
path.write_text(src, encoding="utf-8")
print("Selesai. server.py ditambal (cadangan: server.py.bak).")
print("Pastikan auto_queue.py dan auto_upload.py ada di folder yang sama, lalu jalankan: python server.py")
