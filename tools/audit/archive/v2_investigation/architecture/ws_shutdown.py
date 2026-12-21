import asyncio, subprocess, time, signal, os, sys
import websockets
env=dict(os.environ, DISPATCH_DATABASE_URL="sqlite:////tmp/claude-1000/s/524240135651/scratchpad/work-arch/uv2.db")
async def main():
    p=subprocess.Popen([sys.executable,"-m","uvicorn","app.main:app","--port","58124"],cwd="/tmp/claude-1000/s/524240135651/scratchpad/repo-copy",env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    await asyncio.sleep(3)
    ws=await websockets.connect("ws://127.0.0.1:58124/ws/orders")
    t=time.time(); p.send_signal(signal.SIGTERM)
    try: p.wait(timeout=15); print("exited after %.1fs rc=%s"%(time.time()-t,p.returncode))
    except subprocess.TimeoutExpired: print("still running after 15s"); p.kill(); p.wait()
    out=p.stdout.read(); print("\n".join(l for l in out.splitlines() if "Warning" not in l and "frozen" not in l)[-900:])
asyncio.run(main())
