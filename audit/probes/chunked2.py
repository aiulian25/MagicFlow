"""Well-formed multipart FILE part, streamed chunked with no Content-Length."""
import socket, subprocess, time
HOST, PORT = '127.0.0.1', 3890
def used():
    return int(subprocess.run(['docker','exec','mf-f3','sh','-c',"df -k / | tail -1 | awk '{print $3}'"],
                              capture_output=True,text=True).stdout.strip())
before = used()
s = socket.create_connection((HOST, PORT)); s.settimeout(60)
s.sendall((f'POST /convert HTTP/1.1\r\nHost: {HOST}:{PORT}\r\n'
           'Content-Type: multipart/form-data; boundary=X\r\n'
           'Transfer-Encoding: chunked\r\n\r\n').encode())
head = (b'--X\r\nContent-Disposition: form-data; name="files"; filename="big.png"\r\n'
        b'Content-Type: image/png\r\n\r\n\x89PNG\r\n\x1a\n')
s.sendall(b'%x\r\n' % len(head) + head + b'\r\n')
block = b'Z' * 65536
sent = 0; peak = before; closed = None
try:
    for i in range(4800):                     # up to ~315 MB, bounded
        s.sendall(b'%x\r\n' % len(block) + block + b'\r\n')
        sent += len(block)
        if sent % (64 * 1024 * 1024) == 0:
            now = used(); peak = max(peak, now)
            print(f'   streamed {sent/1024**2:6.0f} MB   container disk +{(now-before)/1024:5.0f} MB   (no refusal)')
except (BrokenPipeError, ConnectionResetError) as exc:
    closed = f'{exc} after {sent/1024**2:.0f} MB'
peak = max(peak, used())
print()
if closed:
    print(f'   server closed the connection: {closed}')
else:
    print(f'   streamed {sent/1024**2:.0f} MB with NO Content-Length and was never refused.')
print(f'   MAX_REQUEST_BYTES is {1024+8} MB and is checked from Content-Length only.')
print(f'   peak extra disk inside the container: {(peak-before)/1024:.0f} MB')
s.close(); time.sleep(3)
print(f'   after abort, disk settles at +{(used()-before)/1024:.0f} MB')
