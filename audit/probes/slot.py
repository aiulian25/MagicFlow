"""Compare wall-clock behaviour of a route WITHOUT the job slot (/thumb) against
one WITH it (/compare-preview). Serialized work scales with N; parallel does not."""
import json, os, struct, sys, threading, time, urllib.request, zlib
BASE = 'http://127.0.0.1:3890'
def chunk(t, d): return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
def noisy_png(side, seed):
    rnd = __import__('random').Random(seed)
    rows = b''.join(b'\0' + bytes(rnd.getrandbits(8) for _ in range(side * 3)) for _ in range(side))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', side, side, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows, 1)) + chunk(b'IEND', b''))

def seed_output(i):
    blob = noisy_png(1400, i)
    b = 'S%d' % i
    body = b''.join(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode()
                    for k, v in [('out_format', 'png'), ('keep_output', 'true')])
    body += (('--%s\r\nContent-Disposition: form-data; name="file"; filename="seed%d.png"\r\n'
              'Content-Type: image/png\r\n\r\n' % (b, i)).encode() + blob + b'\r\n' + ('--%s--\r\n' % b).encode())
    r = json.load(urllib.request.urlopen(urllib.request.Request(BASE + '/convert-image', data=body,
        headers={'Content-Type': 'multipart/form-data; boundary=' + b}), timeout=300))
    return r['output_filename']

def timed_parallel(urls):
    results = [None] * len(urls)
    def go(i, url):
        t0 = time.time()
        try:
            urllib.request.urlopen(url, timeout=300).read(); code = 200
        except urllib.error.HTTPError as e: code = e.code
        except Exception: code = -1
        results[i] = (code, time.time() - t0)
    threads = [threading.Thread(target=go, args=(i, u)) for i, u in enumerate(urls)]
    t0 = time.time()
    for t in threads: t.start()
    for t in threads: t.join()
    return time.time() - t0, results

N = 8
names = [seed_output(i) for i in range(N)]
print(f'seeded {len(names)} outputs (1400x1400 noise)\n')

single, _ = timed_parallel([f'{BASE}/thumb/{names[0]}'])
print(f'  one  GET /thumb (cold)                 : {single:.2f}s')
wall, res = timed_parallel([f'{BASE}/thumb/{n}' for n in names[1:]])
print(f'  {N-1} concurrent GET /thumb (cold)        : {wall:.2f}s   codes={sorted({c for c,_ in res})}')
print(f'    -> serialized would be ~{single*(N-1):.1f}s; parallel ~{single:.1f}s\n')

single2, _ = timed_parallel([f'{BASE}/compare-preview/{names[0]}'])
print(f'  one  GET /compare-preview              : {single2:.2f}s')
wall2, res2 = timed_parallel([f'{BASE}/compare-preview/{n}' for n in names[1:]])
print(f'  {N-1} concurrent GET /compare-preview     : {wall2:.2f}s   codes={sorted({c for c,_ in res2})}')
print(f'    -> serialized would be ~{single2*(N-1):.1f}s; parallel ~{single2:.1f}s')
