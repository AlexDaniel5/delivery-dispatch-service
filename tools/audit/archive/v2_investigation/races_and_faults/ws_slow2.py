import socket, base64, os, time, threading, httpx, subprocess
PORT=58731
def estab(): return int(subprocess.run(f"ss -tnH state established '( sport = :{PORT} )' | wc -l", shell=True, capture_output=True, text=True).stdout)
s = socket.create_connection(("127.0.0.1", PORT)); s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
s.sendall(f"GET /ws/orders HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
# idle variant: no events at all -> does server close a silent, non-reading client?
t0=time.time()
for i in range(14):
    time.sleep(5); print(f"t={time.time()-t0:.0f}s estab={estab()}", flush=True)
