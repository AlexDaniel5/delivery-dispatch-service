// Reads a JSON array of instances (see solver.js) on stdin; writes each one's plans.
import './solver.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const S = globalThis.gtaSolver;
const out = JSON.parse(text).map((inst) => {
  const t0 = performance.now();
  const exact = S.exact(inst);
  return { exact, ms: performance.now() - t0, heuristic: S.heuristic(inst), today: S.oneAtATime(inst) };
});
process.stdout.write(JSON.stringify(out));
