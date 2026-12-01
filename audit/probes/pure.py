import sys, struct, zlib, tempfile, os
sys.path.insert(0, '/app')
from utils import sanitize_filename, is_apng, build_concat_list, video_crf_for_quality

print('== sanitize_filename: documented contract is "max 200 chars" ==')
for label, name in [
    ('long stem, short suffix', 'a' * 300 + '.png'),
    ('short stem, LONG suffix', 'a' * 10 + '.' + 'b' * 250),
    ('no suffix at all',        'c' * 400),
]:
    out = sanitize_filename(name)
    flag = 'OVER CAP' if len(out) > 200 else 'ok'
    print(f'  {label:24} in={len(name):4} -> out={len(out):4}  {flag}')

print('\n== sanitize_filename: distinct uploads collapsing to one name ==')
for a, b in [('my file.png', 'my_file.png'), ('a*b.png', 'ab.png'), ('..x.png', 'x.png')]:
    print(f'  {a!r:16} and {b!r:16} -> {sanitize_filename(a)!r} / {sanitize_filename(b)!r}'
          f'   {"COLLIDE" if sanitize_filename(a)==sanitize_filename(b) else ""}')

print('\n== is_apng: acTL is only searched in the first 64 KiB ==')
def chunk(t, d): return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
def apng(pad_bytes):
    ihdr = chunk(b'IHDR', struct.pack('>IIBBBBB', 4, 4, 8, 6, 0, 0, 0))
    pad  = chunk(b'iTXt', b'padding\0\0\0\0\0' + b'P' * pad_bytes) if pad_bytes else b''
    actl = chunk(b'acTL', struct.pack('>II', 2, 0))
    fctl = chunk(b'fcTL', struct.pack('>IIIIIHHBB', 0, 4, 4, 0, 0, 1, 10, 0, 0))
    idat = chunk(b'IDAT', zlib.compress((b'\0' + b'\xff\0\0\xff' * 4) * 4))
    return b'\x89PNG\r\n\x1a\n' + ihdr + pad + actl + fctl + idat + chunk(b'IEND', b'')
for pad in (0, 60_000, 70_000, 200_000):
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as fh:
        fh.write(apng(pad)); path = fh.name
    got = is_apng(path); os.unlink(path)
    note = '' if got else '  <-- animation NOT detected'
    print(f'  acTL at ~{pad//1000:4} KB offset, file {len(apng(pad))//1000:4} KB -> is_apng={got}{note}')

print('\n== build_concat_list: paths are wrapped in single quotes ==')
print(' ', repr(build_concat_list(["/tmp/it's/f.png"], [10]).splitlines()[0]))

print('\n== video_crf_for_quality: lower CRF must mean better quality ==')
for fmt in ('webm', 'mp4'):
    vals = [video_crf_for_quality(fmt, q) for q in range(1, 101)]
    bad = [(q + 1, vals[q - 1], vals[q]) for q in range(1, 100) if vals[q] > vals[q - 1]]
    print(f'  {fmt}: q1={vals[0]} q85={vals[84]} q100={vals[99]}  non-monotonic points: {bad if bad else "none"}')
