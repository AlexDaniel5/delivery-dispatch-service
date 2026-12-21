import asyncio, json, sys, httpx, websockets
from common import wipe
B = sys.argv[1]; NCLI = 12; NORD = 40
async def client(i, got):
    async with websockets.connect(B.replace("http", "ws") + "/ws/orders") as ws:
        got[i] = set()
        try:
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 4))
                got[i].add((ev["order_id"], ev["status"]))
        except asyncio.TimeoutError:
            pass
async def main():
    wipe(); got = {}
    tasks = [asyncio.create_task(client(i, got)) for i in range(NCLI)]
    await asyncio.sleep(1)
    if True:
        pids = set()
        for _ in range(NORD):
            async with httpx.AsyncClient(base_url=B, limits=httpx.Limits(max_keepalive_connections=0)) as c: r = await c.post("/orders", json=dict(pickup_lat=0, pickup_lon=0, dropoff_lat=0, dropoff_lon=0))
    await asyncio.gather(*tasks)
    expected = NORD * 2  # pending + queued (no couriers)
    for i in range(NCLI): print(f"client {i}: {len(got[i])}/{expected} events")
asyncio.run(main())
