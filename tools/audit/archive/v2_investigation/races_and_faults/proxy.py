import asyncio, sys
async def pipe(r, w):
    try:
        while (d := await r.read(65536)): w.write(d); await w.drain()
    except Exception: pass
    finally: w.close()
async def handle(r, w):
    ur, uw = await asyncio.open_connection("127.0.0.1", 55432)
    await asyncio.gather(pipe(r, uw), pipe(ur, w))
async def main():
    srv = await asyncio.start_server(handle, "127.0.0.1", int(sys.argv[1])); await srv.serve_forever()
asyncio.run(main())
