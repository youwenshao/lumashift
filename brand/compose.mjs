#!/usr/bin/env node
/**
 * penumbrad — one picture.
 *
 * Reads brand/brand-brief.json and brand/banner.glsl.
 * Renders two exposures (dark wall, paper wall) at 2560×1280 and 1200×630.
 * Type sits on the occluder edge. No plates required.
 *
 *   node brand/compose.mjs [--outdir path] [--plate path]
 */

import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const GLSL_PATH = path.join(__dirname, "banner.glsl");
const BRIEF_PATH = path.join(__dirname, "brand-brief.json");

function parseArgs(argv) {
  const opts = { outdir: path.join(__dirname, "out"), plate: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--outdir" && argv[i + 1]) opts.outdir = argv[++i];
    else if (a === "--plate" && argv[i + 1]) opts.plate = argv[++i];
  }
  return opts;
}

function findBrowser() {
  const candidates = [
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  ];
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error("Could not find Chrome or Edge executable.");
}

function normalize(v) {
  const len = Math.hypot(v[0], v[1]) || 1;
  return [v[0] / len, v[1] / len];
}

/** Same frame as banner.glsl: plane x is uv.x * aspect, y is top-down uv. */
function typePlacement(geom, width, height) {
  const aspect = width / height;
  const dir = normalize(geom.direction_plane);
  let nLight = [-dir[1], dir[0]];
  if (nLight[1] > 0) nLight = [-nLight[0], -nLight[1]];
  const origin = [geom.contact_uv[0] * aspect, geom.contact_uv[1]];
  const anchor = [
    origin[0] + dir[0] * geom.type_along + nLight[0] * geom.type_across,
    origin[1] + dir[1] * geom.type_along + nLight[1] * geom.type_across,
  ];
  const deg = (Math.atan2(dir[1], dir[0]) * 180) / Math.PI;
  return {
    x: (anchor[0] / aspect) * width,
    y: anchor[1] * height,
    deg,
  };
}

function buildOverlay(geom, width, height) {
  const place = typePlacement(geom, width, height);
  const titlePx = Math.round(height * 0.084);
  const monoPx = Math.round(height * 0.018);
  const gap = Math.round(height * 0.02);
  // Positive across sits in the lit field, which stays the light pole in both exposures.
  const onLit = geom.type_across >= 0;
  const ink = onLit ? "#141519" : "#EAE8E1";
  const mute = onLit ? "#3E3A34" : "#B7B2A6";
  return `
  <div style="position:absolute; left:${place.x.toFixed(2)}px; top:${place.y.toFixed(2)}px; transform-origin:0 0; transform:rotate(${place.deg.toFixed(3)}deg); white-space:nowrap; color:${ink};">
    <div style="font-family:'Instrument Sans', sans-serif; font-weight:600; font-size:${titlePx}px; letter-spacing:-0.045em; line-height:1.05;">penumbrad</div>
    <div style="margin-top:${gap}px; font-family:'JetBrains Mono', monospace; font-weight:400; font-size:${monoPx}px; letter-spacing:0.04em; line-height:1; color:${mute};">0.34 / 0.44&ensp;·&ensp;0.62 / 0.72</div>
  </div>`;
}

function buildPageHtml(glslSource, geom, isLight, width, height, hasPlate) {
  const overlay = buildOverlay(geom, width, height);
  const contact = geom.contact_uv;
  const dir = geom.direction_plane;
  return `<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<link rel="preconnect" href="https://fonts.googleapis.com"/>
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin/>
<link href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@500;600&family=JetBrains+Mono:wght@400&display=swap" rel="stylesheet"/>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { width: ${width}px; height: ${height}px; overflow: hidden; background: ${isLight ? "#F7F6F2" : "#0D0E11"}; }
  #stage { position: relative; width: ${width}px; height: ${height}px; }
  canvas { display: block; width: ${width}px; height: ${height}px; }
</style>
</head>
<body>
<div id="stage">
  <canvas id="gl" width="${width}" height="${height}"></canvas>
  ${overlay}
</div>
<script>
const FRAG_SRC = ${JSON.stringify(glslSource)};
const VERT_SRC = \`#version 300 es
in vec2 a_pos;
out vec2 v_uv;
void main() {
  v_uv = a_pos * 0.5 + 0.5;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}\`;

window.__RENDER_READY = (async () => {
  try { await document.fonts.ready; } catch {}
  const canvas = document.getElementById('gl');
  const gl = canvas.getContext('webgl2', { preserveDrawingBuffer: true, antialias: false });
  if (!gl) throw new Error('WebGL2 unavailable');

  function compile(type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      throw new Error(gl.getShaderInfoLog(sh));
    }
    return sh;
  }

  const prog = gl.createProgram();
  gl.attachShader(prog, compile(gl.VERTEX_SHADER, VERT_SRC));
  gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FRAG_SRC));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    throw new Error(gl.getProgramInfoLog(prog));
  }
  gl.useProgram(prog);

  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, 1,1]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, 'a_pos');
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

  const tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

  if (${hasPlate ? "true" : "false"}) {
    const img = new Image();
    img.src = '/plate';
    await img.decode();
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 1);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
  } else {
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([13, 14, 17, 255]));
  }

  gl.viewport(0, 0, ${width}, ${height});
  gl.uniform2f(gl.getUniformLocation(prog, 'u_resolution'), ${width}, ${height});
  gl.uniform2f(gl.getUniformLocation(prog, 'u_contact'), ${contact[0]}, ${contact[1]});
  gl.uniform2f(gl.getUniformLocation(prog, 'u_dir_plane'), ${dir[0]}, ${dir[1]});
  gl.uniform1f(gl.getUniformLocation(prog, 'u_spread'), ${geom.spread});
  gl.uniform1i(gl.getUniformLocation(prog, 'u_light_mode'), ${isLight ? 1 : 0});
  gl.uniform1i(gl.getUniformLocation(prog, 'u_has_plate'), ${hasPlate ? 1 : 0});
  gl.uniform1i(gl.getUniformLocation(prog, 'u_plate'), 0);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  gl.finish();
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  return 'OK';
})();
</script>
</body>
</html>`;
}

async function connectCdp(wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => {
    ws.addEventListener("open", res, { once: true });
    ws.addEventListener("error", rej, { once: true });
  });
  let idSeq = 0;
  const pending = new Map();
  const eventWaiters = new Map();
  ws.addEventListener("message", (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(msg.error.message));
      else resolve(msg.result);
    } else if (msg.method && eventWaiters.has(msg.method)) {
      const resolvers = eventWaiters.get(msg.method);
      eventWaiters.delete(msg.method);
      for (const r of resolvers) r(msg.params);
    }
  });
  const call = (method, params = {}) =>
    new Promise((resolve, reject) => {
      const id = ++idSeq;
      pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });
  const onceEvent = (method) =>
    new Promise((resolve) => {
      if (!eventWaiters.has(method)) eventWaiters.set(method, []);
      eventWaiters.get(method).push(resolve);
    });
  return { ws, call, onceEvent };
}

async function launchBrowser(browserExe, userDataDir) {
  const proc = spawn(
    browserExe,
    [
      "--headless=new",
      "--disable-gpu-sandbox",
      "--enable-webgl",
      "--use-gl=angle",
      "--use-angle=swiftshader",
      "--enable-unsafe-swiftshader",
      "--no-first-run",
      "--no-default-browser-check",
      "--remote-debugging-port=0",
      `--user-data-dir=${userDataDir}`,
      "about:blank",
    ],
    { stdio: ["ignore", "pipe", "pipe"] }
  );

  const wsEndpoint = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Browser DevTools timeout")), 15000);
    const onData = (chunk) => {
      const txt = chunk.toString("utf8");
      const m = txt.match(/DevTools listening on (ws:\/\/[^\s]+)/);
      if (m) {
        clearTimeout(timer);
        resolve(m[1]);
      }
    };
    proc.stderr.on("data", onData);
    proc.stdout.on("data", onData);
    proc.on("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`Browser exited early with ${code}`));
    });
  });

  const url = new URL(wsEndpoint);
  const targets = await (await fetch(`http://127.0.0.1:${url.port}/json/list`)).json();
  const pageTarget = targets.find((t) => t.type === "page") || targets[0];
  return { proc, wsUrl: pageTarget.webSocketDebuggerUrl };
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  fs.mkdirSync(opts.outdir, { recursive: true });
  const brief = JSON.parse(fs.readFileSync(BRIEF_PATH, "utf8"));
  const geom = brief.picture.geometry;
  const glslSource = fs.readFileSync(GLSL_PATH, "utf8");
  const hasPlate = Boolean(opts.plate);

  const jobs = [
    { name: "banner-dark.png", isLight: false, w: 2560, h: 1280 },
    { name: "banner-light.png", isLight: true, w: 2560, h: 1280 },
    { name: "og-dark.png", isLight: false, w: 1200, h: 630 },
    { name: "og-light.png", isLight: true, w: 1200, h: 630 },
  ];

  let activeHtml = "";
  const server = http.createServer((req, res) => {
    if (req.url === "/plate" && opts.plate && fs.existsSync(opts.plate)) {
      const ext = path.extname(opts.plate).toLowerCase();
      const type = ext === ".png" ? "image/png" : ext === ".webp" ? "image/webp" : "image/jpeg";
      res.writeHead(200, { "Content-Type": type });
      fs.createReadStream(opts.plate).pipe(res);
      return;
    }
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    res.end(activeHtml);
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const port = server.address().port;

  const browserExe = findBrowser();
  const tmpProfile = fs.mkdtempSync(path.join(process.env.TEMP || "/tmp", "penumbrad-cdp-"));
  const { proc, wsUrl } = await launchBrowser(browserExe, tmpProfile);
  const { ws, call, onceEvent } = await connectCdp(wsUrl);
  await call("Page.enable");
  await call("Runtime.enable");

  try {
    for (const job of jobs) {
      activeHtml = buildPageHtml(glslSource, geom, job.isLight, job.w, job.h, hasPlate);
      await call("Emulation.setDeviceMetricsOverride", {
        width: job.w,
        height: job.h,
        deviceScaleFactor: 1,
        mobile: false,
      });
      const loaded = onceEvent("Page.loadEventFired");
      await call("Page.navigate", { url: `http://127.0.0.1:${port}/?t=${job.name}&n=${Date.now()}` });
      await loaded;
      const evalRes = await call("Runtime.evaluate", {
        expression: "window.__RENDER_READY",
        awaitPromise: true,
        returnByValue: true,
      });
      if (evalRes.exceptionDetails) {
        throw new Error(`Render error in ${job.name}: ${JSON.stringify(evalRes.exceptionDetails)}`);
      }
      const shot = await call("Page.captureScreenshot", { format: "png", fromSurface: true });
      const outPath = path.join(opts.outdir, job.name);
      fs.writeFileSync(outPath, Buffer.from(shot.data, "base64"));
      console.log(`Rendered ${outPath}`);
    }
  } finally {
    ws.close();
    const exited = new Promise((r) => proc.once("exit", r));
    proc.kill();
    await Promise.race([exited, new Promise((r) => setTimeout(r, 1500))]);
    server.close();
    try {
      fs.rmSync(tmpProfile, { recursive: true, force: true });
    } catch {}
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
