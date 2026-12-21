import itertools, random, sys
sys.path.insert(0, "../work-dispatch")
from sim import hungarian
r = random.Random(1)
for _ in range(300):
    n = r.randint(1, 5); m = r.randint(n, 7)
    c = [[r.uniform(0, 10) for _ in range(m)] for _ in range(n)]
    s = hungarian(c); got = sum(c[i][s[i]] for i in range(n))
    best = min(sum(c[i][p[i]] for i in range(n)) for p in itertools.permutations(range(m), n))
    assert abs(got - best) < 1e-9 and len(set(s)) == n
print("hungarian ok")
