import asyncio, sys
async def handle(r, w): await asyncio.sleep(10**6)
async def main():
    srv = await asyncio.start_server(handle, "127.0.0.1", int(sys.argv[1])); await srv.serve_forever()
asyncio.run(main())
