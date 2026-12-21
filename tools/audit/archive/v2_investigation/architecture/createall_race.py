import os, sys, multiprocessing as mp
URL="postgresql+psycopg://audit:audit@127.0.0.1:55432/agent_arch"
os.environ["DISPATCH_DATABASE_URL"]=URL
sys.path.insert(0, "/tmp/claude-1000/s/524240135651/scratchpad/repo-copy")
def worker(b):
    from app.database import init_db
    b.wait()
    try: init_db(); return "ok"
    except Exception as e: return type(e).__name__+": "+str(e).splitlines()[0][:90]
if __name__=="__main__":
    from app.database import get_engine
    from app.models import Base
    fails=0
    for trial in range(10):
        Base.metadata.drop_all(get_engine()); get_engine().dispose()
        m=mp.Manager(); b=m.Barrier(4)
        with mp.Pool(4) as p: res=p.map(worker,[b]*4)
        bad=[r for r in res if r!="ok"]; fails+=bool(bad)
        if bad and trial<3: print(bad[0])
    print("trials with a failing worker:", fails, "/ 10")
