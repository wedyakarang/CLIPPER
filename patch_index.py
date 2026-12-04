"""
patch_index.py
Menambahkan pilihan mode PODCAST / ANAK-ANAK ke index.html Clip Genius yang sudah ada.
Desain, animasi, dan galaksi TIDAK diubah. Hanya menyisipkan:
  - dua tombol mode di kotak upload
  - pengiriman field "mode" (dan opsi anak-anak) ke /api/jobs
  - label progres khusus anak-anak, penanda mode di kartu klip

Pemakaian:
  python patch_index.py index.html
Backup otomatis dibuat sebagai index.html.bak. Kalau ada bagian yang tidak cocok,
skrip berhenti dan TIDAK mengubah file apa pun.
"""
import shutil
import sys
from pathlib import Path

CSS = """.modes{display:flex;gap:12px;justify-content:center;margin:2px auto 12px;max-width:560px}
.md{flex:1;cursor:pointer;color:#fff;text-align:left;padding:12px 14px;border-radius:14px;border:1px solid var(--bd);background:rgba(255,255,255,.05);transition:transform .3s,box-shadow .3s,border-color .3s,background .3s;font-size:14px;display:flex;flex-direction:column;gap:2px}
.md small{color:var(--mut);font-size:11px}
.md:hover{transform:perspective(700px) translateY(-3px) rotateX(6deg)}
.md.on{border-color:var(--p2);background:linear-gradient(150deg,rgba(124,77,255,.45),rgba(20,14,56,.7));box-shadow:0 14px 34px rgba(124,77,255,.5)}
.mh{font-size:12px;color:var(--mut);margin:0 0 14px}
"""

MODES_HTML = (
    '<div class="modes" id="modes">'
    '<button class="md" data-m="podcast" onclick="setMode(\'podcast\')">\U0001F399\ufe0f <b>Podcast</b><small>Potong momen + subtitle</small></button>'
    '<button class="md" data-m="kids" onclick="setMode(\'kids\')">\U0001F9F8 <b>Anak-anak</b><small>Gambar utuh, tanpa subtitle</small></button>'
    '</div><div class="mh" id="mh"></div>'
)

JS = """/* ===== mode Podcast / Anak-anak ===== */
const SNK=['Memulai','Mengunduh video','Mendeteksi adegan','Menyusun klip','Merender klip','Selesai'];
const MH={podcast:'Momen terbaik dipotong, subtitle otomatis, crop vertikal 9:16.',kids:'Gambar tampil utuh (tidak di-crop), latar blur, tanpa subtitle, suara asli.'};
function markMode(){document.querySelectorAll('.md').forEach(b=>b.classList.toggle('on',b.dataset.m===(S.mode||'podcast')));const h=$('mh');if(h)h.textContent=MH[S.mode||'podcast']}
function setMode(m){S.mode=m;sv('cg_set',S);renderAll();toast(m==='kids'?'Mode anak-anak: gambar utuh, tanpa subtitle.':'Mode podcast: potong momen + subtitle.')}
function stepLabels(){const L=window._jm==='kids'?['Unduh','Deteksi adegan','Susun klip','Render','Selesai']:['Unduh','Transkrip','Pilih klip','Render','Selesai'];$('ps').innerHTML=L.map(t=>'<span>'+t+'</span>').join('')}
"""

# (teks lama, teks baru). Tiap teks lama harus muncul tepat satu kali.
EDITS = [
    ("</style></head>", CSS + "</style></head>"),
    ("const DEF={n:'5',", "const DEF={mode:'podcast',n:'5',"),
    ("function renderAll(){", "function renderAll(){markMode();"),
    (
        "$('c1').textContent=S.n+' klip · '+S.w+(S.cap?' · caption':'')+(S.vert?' · 9:16':'');",
        "$('c1').textContent=(S.mode==='kids')?S.n+' klip · gambar utuh · tanpa subtitle':S.n+' klip · '+S.w+(S.cap?' · caption':'')+(S.vert?' · 9:16':'');",
    ),
    ('<div class="lk"><div class="inw">', MODES_HTML + '<div class="lk"><div class="inw">'),
    (
        "async function start(){const own0=U,u=$('url').value.trim();",
        "async function start(){window._jm=S.mode||'podcast';const own0=U,u=$('url').value.trim();",
    ),
    (
        "$('prog').style.display='block';$('lg').textContent='';",
        "$('prog').style.display='block';stepLabels();$('lg').textContent='';",
    ),
    (
        "captions:S.cap,vertical:S.vert,highlight:S.hl,platform:S.plat,template:S.tpl})",
        "captions:S.mode==='kids'?false:S.cap,vertical:S.mode==='kids'?false:S.vert,highlight:S.hl,platform:S.plat,template:S.tpl,mode:S.mode||'podcast',clip_len:30,bg:'blur'})",
    ),
    (":SN[st]+'...'", ":((window._jm==='kids'?SNK:SN)[st])+'...'"),
    ("const rec={src:'/files/'+id+'/'+k.file,", "const rec={mode:window._jm||'podcast',src:'/files/'+id+'/'+k.file,"),
    (
        "<div><span>'+esc(k.time||'')+'</span>",
        "<div><span>'+(k.mode==='kids'?'\U0001F9F8 ':'\U0001F399\ufe0f ')+esc(k.time||'')+'</span>",
    ),
    (
        "if(U){$('landing').classList.add('off');showApp()}",
        JS + "if(U){$('landing').classList.add('off');showApp()}",
    ),
]


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Pemakaian: python patch_index.py index.html")
    path = Path(sys.argv[1])
    if not path.is_file():
        sys.exit(f"File tidak ditemukan: {path}")
    src = path.read_text(encoding="utf-8")
    if 'id="modes"' in src:
        sys.exit("File ini sudah pernah ditambal. Tidak ada yang diubah.")

    out, bad = src, []
    for i, (old, new) in enumerate(EDITS, 1):
        n = out.count(old)
        if n != 1:
            bad.append(f"  #{i}: ditemukan {n}x -> {old[:70]!r}")
            continue
        out = out.replace(old, new, 1)
    if bad:
        sys.exit("Dibatalkan, file TIDAK diubah. Bagian ini tidak cocok dengan index.html-mu:\n" + "\n".join(bad))

    shutil.copy(path, path.with_name(path.name + ".bak"))
    path.write_text(out, encoding="utf-8")
    print(f"Berhasil. Backup: {path.name}.bak  |  {len(EDITS)} penyisipan diterapkan.")


if __name__ == "__main__":
    main()
