// Uses the page in headless Chrome the way a dispatcher would, and checks the plans it shows.
//   node tools/gta_demo/browser_check.mjs [OUTPUT_DIR]     (CHROME=/path/to/chrome to override)
// OUTPUT_DIR receives screenshots and page_plan.json, the sample plan exactly as the page
// solved it (check it with: python -m tools.gta_demo.verify --plan OUTPUT_DIR/page_plan.json).
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const shots = process.argv[2];
const page = new URL('./index.html', import.meta.url).href;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (ok, what, extra = '') => { if (!ok) failures++; console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}${extra ? ` (${extra})` : ''}`); };

async function open(name, width, height, dark) {
  const profile = mkdtempSync(join(tmpdir(), 'gta-check-'));
  const chrome = spawn(process.env.CHROME || 'google-chrome', ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
    '--no-first-run', '--hide-scrollbars', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const endpoint = await new Promise((done, fail) => {
    let text = ''; const timer = setTimeout(() => fail(new Error(`Chrome did not start: ${text}`)), 15000);
    chrome.stderr.on('data', (d) => { text += d; const m = /ws:\/\/\S+/.exec(text); if (m) { clearTimeout(timer); done(m[0]); } });
  });
  const targets = await (await fetch(`http://${new URL(endpoint).host}/json`)).json();
  const ws = new WebSocket(targets.find((t) => t.type === 'page').webSocketDebuggerUrl);
  await new Promise((r) => { ws.onopen = r; });
  let id = 0; const waiting = new Map(), errors = [];
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id) { waiting.get(m.id)(m); waiting.delete(m.id); }
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
  };
  const send = (method, params = {}) => new Promise((r) => { waiting.set(++id, r); ws.send(JSON.stringify({ id, method, params })); });
  const run = async (code) => {
    const { result } = await send('Runtime.evaluate', { expression: code, awaitPromise: true, returnByValue: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
    return result.result.value;
  };
  await send('Runtime.enable'); await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: width < 500 });
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: dark ? 'dark' : 'light' }, { name: 'prefers-reduced-motion', value: 'reduce' }] });
  await send('Page.navigate', { url: page });
  const settled = async () => { await sleep(60); for (let i = 0; i < 200; i++) { if (await run('!!globalThis.gtaDemo && !gtaDemo.solving && !!gtaDemo.plans.best')) return; await sleep(50); } throw new Error('never finished solving'); };
  await settled();
  const mouse = async (type, x, y) => send('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1 });
  return {
    name, run, settled, errors,
    click: async (x, y) => { await mouse('mousePressed', x, y); await mouse('mouseReleased', x, y); },
    drag: async (a, b) => { await mouse('mousePressed', ...a); await mouse('mouseMoved', (a[0] + b[0]) / 2, (a[1] + b[1]) / 2); await mouse('mouseMoved', ...b); await mouse('mouseReleased', ...b); },
    shot: async (label, full) => { if (shots) { const m = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: !!full }); writeFileSync(join(shots, `${label}.png`), Buffer.from(m.result.data, 'base64')); } },
    close: async () => { const gone = new Promise((r) => chrome.once('exit', r)); send('Browser.close'); /* Chrome may exit without replying */ await Promise.race([gone, sleep(3000).then(() => chrome.kill())]); await sleep(100); rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); },
  };
}

/** Rules every displayed plan must keep, worked out from the timed legs alone. */
const RULES = `(() => { const bad = []; const { plans, state } = gtaDemo;
  for (const [name, p] of Object.entries(plans)) { const seen = {};
    for (const r of p.routes) { let load = 0, clock = 0, node = r.at.node;
      for (const l of r.legs) {
        if (Math.abs(l.depart - clock) > 1e-6) bad.push(name + ': gap in the schedule');
        if (Math.abs(l.arrive - l.depart - l.road.minutes) > 1e-6) bad.push(name + ': drive time differs from the road drawn');
        const end = l.road.x.length - 1; if (Math.hypot(l.road.x[end] - l.to.x, l.road.y[end] - l.to.y) > 1e-6) bad.push(name + ': road ends elsewhere');
        if (l.pickup) { load++; if (l.begin < l.order.ready - 1e-9) bad.push(name + ': order ' + l.order.id + ' taken before ready'); seen[l.order.id] = r.slot; }
        else { load--; if (seen[l.order.id] !== r.slot) bad.push(name + ': order ' + l.order.id + ' dropped by the wrong driver'); seen[l.order.id] = 'done'; }
        if (load > 3 || load < 0) bad.push(name + ': load ' + load); clock = l.leave; } }
    if (state.orders.some((o) => seen[o.id] !== 'done')) bad.push(name + ': order not delivered'); }
  const cost = (p) => state.orders.reduce((s, o) => { const t = p.done[o.id].delivered; return s + t + 2 * Math.max(0, t - o.due); }, 0);
  if (cost(plans.best) > cost(plans.today) + 1) bad.push('best plan loses to one at a time'); return bad; })()`;

async function desktop() {
  const p = await open('desktop', 1440, 900, false);
  const rules = async (what) => { const bad = await p.run(RULES); check(!bad.length, `${what}: plans keep every rule`, bad.slice(0, 3).join('; ')); };
  await rules('sample');
  check(await p.run('gtaDemo.plans.best.proven'), 'sample: proven best');
  console.log('     ', await p.run(`JSON.stringify(Object.fromEntries(Object.entries(gtaDemo.plans).map(([k, v]) => [k, { averageMin: +v.average.toFixed(1), late: v.late, km: Math.round(v.km), longestRide: +Math.max(...Object.values(v.done).map((d) => d.delivered - d.picked)).toFixed(1) }])))`));
  if (shots) writeFileSync(join(shots, 'page_plan.json'), await p.run('JSON.stringify(gtaDemo.solved)'));
  await p.shot('desktop-start');
  await p.run(`(() => { const s = document.getElementById('seek'); s.value = 32; s.dispatchEvent(new Event('input')); })()`);
  await p.shot('desktop-mid');
  await p.run(`document.querySelector('[data-plan=today]').click()`);
  await p.shot('desktop-today');
  await p.run(`document.querySelector('[data-plan=best]').click(); document.getElementById('tabOrders').click()`);

  await p.run(`(() => { const i = document.getElementById('ready-2'); i.value = '12:10'; i.dispatchEvent(new Event('change', { bubbles: true })); })()`);
  await p.settled(); await rules('later ready time');
  check(await p.run('gtaDemo.state.orders.find((o) => o.id === 2).ready') === 70, 'ready time edit is stored');
  check(await p.run('gtaDemo.plans.best.done[2].picked') >= 72, 'order 2 is collected only once ready');
  await p.shot('desktop-orders');

  const box = await p.run(`(() => { const b = document.getElementById('top').getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; })()`);
  const at = (fx, fy) => [box[0] + box[2] * fx, box[1] + box[3] * fy];
  const inside = await p.run(`gtaDemo.spots().every((s) => s.x > 0 && s.y > 0 && s.x < ${box[2]} && s.y < ${box[3]})`);
  check(inside, 'every stop and driver is in view at first');
  await p.run(`document.getElementById('addOrder').click()`);
  await p.click(...at(0.35, 0.3)); await p.click(...at(0.6, 0.2)); await p.settled();
  check(await p.run('gtaDemo.state.orders.length') === 15, 'two map clicks add an order'); await rules('added order');
  await p.run(`document.getElementById('undo').click()`); await p.settled();
  check(await p.run('gtaDemo.state.orders.length') === 14, 'undo removes it again');
  await p.run(`document.getElementById('addDriver').click()`); await p.click(...at(0.5, 0.35)); await p.settled();
  check(await p.run('gtaDemo.state.drivers.length') === 6, 'a map click adds a driver'); await rules('added driver');

  const pin = await p.run(`gtaDemo.spots().find((s) => s.kind === 'to' && s.id === 7)`);
  const old = await p.run('gtaDemo.state.orders.find((o) => o.id === 7).to.node');
  await p.drag([box[0] + pin.x, box[1] + pin.y], at(0.3, 0.12)); await p.settled();
  check(await p.run('gtaDemo.state.orders.find((o) => o.id === 7).to.node') !== old, 'dragging a drop-off moves it'); await rules('moved drop-off');
  await p.run(`(() => { const g = document.getElementById('goal'); g.value = '1'; g.dispatchEvent(new Event('change')); })()`); await p.settled(); await rules('less driving');
  for (let i = 0; i < 3; i++) { await p.run(`document.getElementById('shuffle').click()`); await p.settled(); await rules(`shuffle ${i + 1}`); }
  check(!p.errors.length, 'no script errors on desktop', p.errors[0]); await p.close();
}
async function look(name, w, h, dark) {
  const p = await open(name, w, h, dark);
  await p.run(`(() => { const s = document.getElementById('seek'); s.value = 32; s.dispatchEvent(new Event('input')); })()`);
  await sleep(300);
  await p.shot(name, w < 1000);
  check(await p.run('document.documentElement.scrollWidth <= innerWidth'), `${name}: no sideways scroll`);
  check(!p.errors.length, `${name}: no script errors`, p.errors[0]); await p.close();
}
const jobs = await Promise.allSettled([desktop(), look('dark', 1440, 900, true), look('pane', 720, 900, false), look('phone', 390, 844, false)]);
for (const j of jobs) if (j.status === 'rejected') check(false, 'check crashed', j.reason?.stack);
console.log(failures ? `${failures} failures` : 'all passed');
process.exit(failures ? 1 : 0);
