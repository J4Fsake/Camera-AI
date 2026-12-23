#!/usr/bin/env node
/**
 * P2-4: glass-to-glass latency of the website's live view, measured in a real (headless) Edge/Chrome.
 *
 * Opens --viewers pages of the dev-server harness (Website/pi-cam-dash/bench/live.html, which renders
 * the real LiveVideo component), lets them play for --warmup s, then for --duration s collects, per page:
 * the transport in use (webrtc | hls | mjpeg), decoded frames with a new burned-in stamp, the latency
 * "frame presented − stamp" (sim_cameras.py stamps every frame just before encoding; same machine clock),
 * and the overlay messages received. Optionally samples `docker stats` CPU of --containers meanwhile.
 *
 *   cd tools/bench && npm ci
 *   node live_latency.mjs --page http://localhost:8080/bench/live.html --server http://127.0.0.1:8000 \
 *       --camera 00000000-0000-4000-8000-000000000001 --viewers 1 --duration 30 [--only webrtc] \
 *       [--containers p24-api-1,p24-mediamtx-1,p24-worker-1] [--out result.json]
 *
 * The user JWT is minted locally (HS256, --jwt-secret, default = the offline server's bench secret);
 * never point this at a real project with a real secret.
 */
import { chromium } from "playwright-core";
import { createHmac } from "node:crypto";
import { execFile } from "node:child_process";
import { existsSync, writeFileSync } from "node:fs";

const DEFAULTS = {
  page: "http://localhost:8080/bench/live.html",
  server: "http://127.0.0.1:8000",
  camera: "00000000-0000-4000-8000-000000000001",
  viewers: 1,
  warmup: 8,
  duration: 30,
  only: "",
  overlay: "1",
  containers: "",
  "jwt-secret": "bench-jwt-secret-offline-server-only-0000",
  "jwt-issuer": "http://offline.invalid/auth/v1",
  "user-id": "0000beef-0000-4000-8000-000000000000",
  browser: "",
  headed: false,
  out: "",
};

function parseArgs(argv) {
  const args = { ...DEFAULTS };
  for (let i = 0; i < argv.length; i++) {
    const key = argv[i].replace(/^--/, "");
    if (!(key in DEFAULTS)) throw new Error(`unknown option --${key}`);
    if (typeof DEFAULTS[key] === "boolean") args[key] = true;
    else args[key] = argv[++i];
  }
  args.viewers = Number(args.viewers);
  args.warmup = Number(args.warmup);
  args.duration = Number(args.duration);
  return args;
}

const b64url = (buf) => Buffer.from(buf).toString("base64url");

function mintJwt(secret, issuer, userId) {
  const now = Math.floor(Date.now() / 1000);
  const header = b64url(JSON.stringify({ alg: "HS256", typ: "JWT" }));
  const claims = { sub: userId, aud: "authenticated", role: "authenticated", iat: now, exp: now + 3600 };
  if (issuer) claims.iss = issuer;
  const body = b64url(JSON.stringify(claims));
  const sig = createHmac("sha256", secret).update(`${header}.${body}`).digest("base64url");
  return `${header}.${body}.${sig}`;
}

function findBrowser(explicit) {
  const candidates = [
    explicit,
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "/usr/bin/microsoft-edge",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
  ].filter(Boolean);
  const found = candidates.find((p) => existsSync(p));
  if (!found) throw new Error("no Edge/Chrome found, pass --browser <path>");
  return found;
}

function percentile(values, q) {
  if (!values.length) return null;
  const s = [...values].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor(q * (s.length - 1) + 0.5))];
}

const round = (v, d = 1) => (v === null || v === undefined ? null : Math.round(v * 10 ** d) / 10 ** d);

function dockerStats(names) {
  return new Promise((resolve) => {
    execFile("docker", ["stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}} {{.MemUsage}}", ...names],
      { timeout: 15000 }, (err, stdout) => {
        if (err) return resolve({});
        const out = {};
        for (const line of stdout.trim().split(/\r?\n/)) {
          const [name, cpu, mem] = line.split(" ");
          if (name) out[name] = { cpu: parseFloat(cpu), mem };
        }
        resolve(out);
      });
  });
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const jwt = mintJwt(args["jwt-secret"], args["jwt-issuer"], args["user-id"]);
  const query = new URLSearchParams({ server: args.server, camera: args.camera, jwt, overlay: args.overlay });
  if (args.only) query.set("only", args.only);
  const url = `${args.page}?${query}`;

  const browser = await chromium.launch({
    executablePath: findBrowser(args.browser),
    headless: !args.headed,
    args: ["--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"],
  });
  const pages = [];
  for (let i = 0; i < args.viewers; i++) {
    // One browser context per viewer = separate users: own connection pool (a browser allows only 6
    // HTTP/1.1 connections per host, which MJPEG streams would otherwise exhaust), own storage.
    const context = await browser.newContext({ viewport: { width: 700, height: 420 } });
    const page = await context.newPage();
    page.on("pageerror", (e) => console.error(`[viewer ${i}] page error: ${e.message}`));
    await page.goto(url);
    pages.push(page);
  }

  await new Promise((r) => setTimeout(r, args.warmup * 1000));
  // Start of the window: forget warm-up samples.
  const startStates = await Promise.all(pages.map((p) => p.evaluate(() => {
    const b = window.__bench;
    b.samples = [];
    b.overlay = { count: 0, latencies: [] };
    b.frames = 0;
    return { state: b.state, video: (() => { const v = document.querySelector("video"); return v ? { readyState: v.readyState, w: v.videoWidth, h: v.videoHeight } : null; })() };
  })));

  const containers = args.containers ? args.containers.split(",").filter(Boolean) : [];
  const cpuSamples = [];
  const t0 = Date.now();
  console.error(`[window] start ${t0}`);   // P4-3: run_stack_bench.py aligns its samplers with the window
  let sampling = containers.length > 0;
  const sampler = (async () => {
    while (sampling && Date.now() - t0 < args.duration * 1000) {
      const s = await dockerStats(containers);
      if (Object.keys(s).length) cpuSamples.push(s);
    }
  })();
  await new Promise((r) => setTimeout(r, args.duration * 1000));
  sampling = false;
  await sampler;
  const t1 = Date.now();
  console.error(`[window] end ${t1}`);

  const results = await Promise.all(pages.map((p) => p.evaluate(() => {
    const b = window.__bench;
    const v = document.querySelector("video");
    return {
      state: b.state,
      samples: b.samples.map((s) => s[1]),
      frames: b.frames,
      overlay: b.overlay,
      errors: b.errors.slice(-5),
      video: v ? { readyState: v.readyState, w: v.videoWidth, h: v.videoHeight } : null,
    };
  })));
  await browser.close();

  const all = results.flatMap((r) => r.samples);
  const overlayLat = results.flatMap((r) => r.overlay.latencies);
  const cpu = {};
  for (const name of containers) {
    const vals = cpuSamples.map((s) => s[name]?.cpu).filter((v) => typeof v === "number" && !Number.isNaN(v));
    cpu[name] = { avg: round(vals.reduce((a, b) => a + b, 0) / Math.max(1, vals.length)), max: round(Math.max(...vals, 0)), samples: vals.length, mem: cpuSamples.at(-1)?.[name]?.mem ?? null };
  }
  const summary = {
    viewers: args.viewers,
    duration_s: args.duration,
    window_start_ms: t0,
    window_end_ms: t1,
    only: args.only || null,
    transports: results.map((r) => r.state?.transport ?? null),
    statuses: results.map((r) => r.state?.status ?? null),
    start: startStates,
    fps_per_viewer: results.map((r) => round(r.frames / args.duration)),
    latency_ms: { p50: percentile(all, 0.5), p95: percentile(all, 0.95), min: all.length ? Math.min(...all) : null, n: all.length },
    per_viewer_p50: results.map((r) => percentile(r.samples, 0.5)),
    overlay: {
      msgs_per_s_per_viewer: results.map((r) => round(r.overlay.count / args.duration)),
      frame_to_browser_ms: { p50: percentile(overlayLat, 0.5), p95: percentile(overlayLat, 0.95) },
    },
    video: results.map((r) => r.video),
    errors: results.flatMap((r) => r.errors),
    cpu_percent: cpu,
  };
  console.log(JSON.stringify(summary, null, 2));
  if (args.out) writeFileSync(args.out, JSON.stringify(summary, null, 2));
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
