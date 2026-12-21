import socket, base64, os, sys, time, threading, httpx, subprocess
from common import wipe
PORT = int(sys.argv[1]); NSLOW = int(sys.argv[2]); DUR = int(sys.argv[3])
pid = int(subprocess.check_output(["pgrep", "-f", f"port {PORT}"]).split()[0])
def rss(): return int(open(f"/proc/{pid}/status").read().split("VmRSS:")[1].split()[0]) // 1024
socks = []
for _ in range(NSLOW):
    s = socket.create_connection(("127.0.0.1", PORT))
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall(f"GET /ws/orders HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
    socks.append(s)  # never read again after handshake
wipe(); print("rss start MB", rss())
stop = time.time() + DUR; n = [0]
def gen():
    with httpx.Client(base_url=f"http://127.0.0.1:{PORT}") as c:
        while time.time() < stop:
            c.post("/orders", json=dict(pickup_lat=0, pickup_lon=0, dropoff_lat=0, dropoff_lon=0)); n[0] += 2
ts = [threading.Thread(target=gen) for _ in range(8)]; [t.start() for t in ts]
while time.time() < stop:
    time.sleep(10); print(f"events~{n[0]} rss MB {rss()}", flush=True)
[t.join() for t in ts]
time.sleep(5); print("after idle rss MB", rss())
print("open sockets (ESTAB to server):", subprocess.run(f"ss -tn state established '( sport = :{PORT} )' | wc -l", shell=True, capture_output=True, text=True).stdout.strip())
