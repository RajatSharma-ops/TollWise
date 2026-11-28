import { spawn, execFileSync } from 'child_process';
import fs from 'fs';

const TARGET_URL = 'https://rajmargyatra.nhai.gov.in/eligible-toll-plazas';
const SEARCH_INPUT_SELECTOR = 'input[placeholder="Search for Eligible Toll Plazas"]';

function findChromePath() {
  if (process.env.CHROME_PATH && fs.existsSync(process.env.CHROME_PATH)) {
    return process.env.CHROME_PATH;
  }
  const candidates = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  for (const bin of ['google-chrome', 'chromium', 'chromium-browser']) {
    try {
      const resolved = execFileSync('which', [bin], { encoding: 'utf8' }).trim();
      if (resolved) return resolved;
    } catch {}
  }
  throw new Error('Chrome/Chromium executable not found. Set CHROME_PATH environment variable.');
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function getWsUrl(port) {
  for (let i = 0; i < 40; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/list`);
      const targets = await res.json();
      const page = targets.find(t => t.type === 'page' && t.url.includes('rajmargyatra'));
      if (page?.webSocketDebuggerUrl) return page.webSocketDebuggerUrl;
    } catch {}
    await sleep(300);
  }
  throw new Error('Timed out waiting for Chrome DevTools target');
}

class CDP {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.id = 1;
    this.pending = new Map();
    this.ws.onmessage = ev => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      }
    };
  }
  async ready() {
    if (this.ws.readyState === 1) return;
    await new Promise((res, rej) => {
      this.ws.onopen = res;
      this.ws.onerror = rej;
    });
  }
  send(method, params = {}) {
    const id = this.id++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expression) {
    const res = await this.send('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (res.exceptionDetails) {
      throw new Error(`Runtime.evaluate error: ${JSON.stringify(res.exceptionDetails)}`);
    }
    return res.result?.value;
  }
  close() {
    this.ws.close();
  }
}

async function main() {
  const chromePath = findChromePath();
  const port = 9222 + Math.floor(Math.random() * 500);
  const userDataDir = `/tmp/tollwise-rajmargyatra-${Date.now()}`;

  const chrome = spawn(
    chromePath,
    [
      '--headless=new',
      `--remote-debugging-port=${port}`,
      `--user-data-dir=${userDataDir}`,
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-gpu',
      '--no-sandbox',
      TARGET_URL,
    ],
    { stdio: 'ignore' }
  );

  let cdp = null;
  try {
    const wsUrl = await getWsUrl(port);
    cdp = new CDP(wsUrl);
    await cdp.ready();
    await cdp.send('Runtime.enable');

    for (let i = 0; i < 40; i++) {
      const ready = await cdp.eval(`!!document.querySelector(${JSON.stringify(SEARCH_INPUT_SELECTOR)})`);
      if (ready) break;
      await sleep(500);
    }
    await sleep(800);

    async function searchTerm(term) {
      await cdp.eval(`(() => {
        const inp = document.querySelector(${JSON.stringify(SEARCH_INPUT_SELECTOR)});
        if (!inp) throw new Error('Search input not found');
        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
        setter.call(inp, ${JSON.stringify(term)});
        inp.dispatchEvent(new Event('input', { bubbles: true }));
      })()`);

      for (let i = 0; i < 45; i++) {
        await sleep(200);
        const spinning = await cdp.eval(`!!document.querySelector('.animate-spin')`);
        if (!spinning && i >= 2) break;
      }

      return await cdp.eval(`(() => {
        const inp = document.querySelector(${JSON.stringify(SEARCH_INPUT_SELECTOR)});
        const fiberKey = Object.keys(inp).find(k => k.startsWith('__reactFiber$'));
        let cur = inp[fiberKey];
        while (cur) {
          let st = cur.memoizedState;
          while (st) {
            if (Array.isArray(st.memoizedState) && st.memoizedState.length > 0 && st.memoizedState[0]?.tollplaza_name) {
              return st.memoizedState;
            }
            st = st.next;
          }
          cur = cur.return;
        }
        return [];
      })()`);
    }

    const chars = 'abcdefghijklmnopqrstuvwxyz0123456789'.split('');
    const allRecords = [];
    for (const ch of chars) {
      const items = await searchTerm(ch);
      if (Array.isArray(items)) {
        allRecords.push(...items);
      }
    }

    const payload = {
      source_url: TARGET_URL,
      retrieved_at: new Date().toISOString(),
      source_version: 'rajmargyatra-web',
      records: allRecords,
    };
    process.stdout.write(JSON.stringify(payload));
  } finally {
    if (cdp) cdp.close();
    chrome.kill('SIGKILL');
    await sleep(400);
    try {
      fs.rmSync(userDataDir, { recursive: true, force: true });
    } catch {}
  }
}

main().catch(err => {
  process.stderr.write(err?.stack || String(err));
  process.exit(1);
});
