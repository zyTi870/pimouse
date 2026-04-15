import argparse
import json
import queue
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>PiMouse 轨迹</title>
  <style>
    html, body { height: 100%; margin: 0; background: #0e0f12; color: #e7e7e7; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
    #top { padding: 10px 12px; display: flex; gap: 14px; align-items: baseline; flex-wrap: wrap; }
    #top b { color: #7ef; }
    #canvasWrap { height: calc(100% - 56px); }
    canvas { width: 100%; height: 100%; display: block; background: #111; }
    a { color: #9cf; text-decoration: none; }
    .muted { color: #9aa0a6; }
    .btn { cursor: pointer; padding: 4px 8px; border: 1px solid #333; border-radius: 6px; background: #171a21; }
  </style>
</head>
<body>
  <div id="top">
    <div><b>PiMouse</b> <span class="muted">Web 轨迹</span></div>
    <div id="status" class="muted">连接中...</div>
    <div id="info"></div>
    <div id="hover" class="muted">悬停轨迹点查看温湿度</div>
    <div class="btn" id="reset">重置</div>
    <div class="btn" id="zoomIn">放大</div>
    <div class="btn" id="zoomOut">缩小</div>
  </div>
  <div id="canvasWrap"><canvas id="cv"></canvas></div>

<script>
(() => {
  const cv = document.getElementById('cv');
  const ctx = cv.getContext('2d');
  const statusEl = document.getElementById('status');
  const infoEl = document.getElementById('info');

  let scalePxPerM = 140;
  let trail = [];
  let center = {x: 0, y: 0};
  let lastPose = null;
  let maxTrail = 6000;
  let hoverIndex = -1;

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    const rect = cv.getBoundingClientRect();
    cv.width = Math.max(1, Math.floor(rect.width * dpr));
    cv.height = Math.max(1, Math.floor(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }

  window.addEventListener('resize', resize);

  function worldToCanvas(x, y) {
    const w = cv.getBoundingClientRect().width;
    const h = cv.getBoundingClientRect().height;
    const px = (x - center.x) * scalePxPerM + w * 0.5;
    const py = (y - center.y) * scalePxPerM + h * 0.5;
    return {x: px, y: py};
  }

  function numOrNull(v) {
    if (v === null || v === undefined || v === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function fmtTemp(v) {
    const n = numOrNull(v);
    return n === null ? '--' : `${n.toFixed(1)}C`;
  }

  function fmtHum(v) {
    const n = numOrNull(v);
    return n === null ? '--' : `${n.toFixed(1)}%`;
  }

  function drawGrid() {
    const w = cv.getBoundingClientRect().width;
    const h = cv.getBoundingClientRect().height;
    ctx.save();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#111';
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = '#1b1f2a';
    ctx.lineWidth = 1;
    const step = 0.5 * scalePxPerM;
    const cx = w * 0.5;
    const cy = h * 0.5;
    for (let x = cx % step; x < w; x += step) {
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke();
    }
    for (let y = cy % step; y < h; y += step) {
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
    }
    ctx.restore();
  }

  function draw() {
    const w = cv.getBoundingClientRect().width;
    const h = cv.getBoundingClientRect().height;
    if (w <= 0 || h <= 0) return;
    drawGrid();
    if (trail.length < 2) return;

    ctx.save();
    for (let i = 1; i < trail.length; i++) {
      const p0 = worldToCanvas(trail[i - 1].x, trail[i - 1].y);
      const p1 = worldToCanvas(trail[i].x, trail[i].y);
      const temp = numOrNull(trail[i].temp_c);
      const humidity = numOrNull(trail[i].humidity_pct);
      let r = 74, g = 163, b = 255;
      if (temp !== null) {
        const k = Math.max(0, Math.min(1, (temp - 10) / 25));
        r = Math.round(70 + k * 185);
        g = Math.round(170 - k * 90);
        b = Math.round(255 - k * 140);
      } else if (humidity !== null) {
        const k = Math.max(0, Math.min(1, humidity / 100));
        r = Math.round(90 - k * 40);
        g = Math.round(120 + k * 90);
        b = Math.round(160 + k * 70);
      }
      ctx.strokeStyle = `rgb(${r},${g},${b})`;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(p0.x, p0.y);
      ctx.lineTo(p1.x, p1.y);
      ctx.stroke();
    }
    ctx.restore();

    if (hoverIndex >= 0 && hoverIndex < trail.length) {
      const hp = worldToCanvas(trail[hoverIndex].x, trail[hoverIndex].y);
      ctx.save();
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(hp.x, hp.y, 7, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    if (lastPose) {
      const p = worldToCanvas(lastPose.x, lastPose.y);
      const th = lastPose.theta || 0;
      ctx.save();
      ctx.fillStyle = '#ff4d4d';
      ctx.beginPath();
      ctx.arc(p.x, p.y, 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = '#ff4d4d';
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(p.x, p.y);
      ctx.lineTo(p.x + Math.cos(th) * 28, p.y + Math.sin(th) * 28);
      ctx.stroke();
      ctx.fillStyle = '#9aa0a6';
      ctx.font = '12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
      ctx.fillText(`${scalePxPerM.toFixed(0)} px/m`, w - 90, h - 16);
      ctx.restore();
    }
  }

  function pushPose(msg) {
    const x = Number(msg.x || 0);
    const y = Number(msg.y || 0);
    const theta = Number(msg.theta || 0);
    lastPose = {x, y, theta, msg};
    trail.push({
      x,
      y,
      theta,
      t: Number(msg.t || 0),
      seq: Number(msg.seq || 0),
      temp_c: msg.temp_c,
      humidity_pct: msg.humidity_pct,
    });
    if (trail.length > maxTrail) trail = trail.slice(trail.length - maxTrail);
    center = {x, y};
    infoEl.textContent = `x=${x.toFixed(3)}m  y=${y.toFixed(3)}m  th=${theta.toFixed(2)}rad  T=${fmtTemp(msg.temp_c)}  H=${fmtHum(msg.humidity_pct)}  q=${Number(msg.quality||0).toFixed(2)}  ${String(msg.scale_method||'?')}:${Number(msg.scale_conf||0).toFixed(2)}`;
    draw();
  }

  function updateHover(clientX, clientY) {
    if (!trail.length) return;
    const rect = cv.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    let bestIdx = -1;
    let bestD2 = 14 * 14;
    for (let i = 0; i < trail.length; i++) {
      const p = worldToCanvas(trail[i].x, trail[i].y);
      const dx = p.x - x;
      const dy = p.y - y;
      const d2 = dx * dx + dy * dy;
      if (d2 < bestD2) {
        bestD2 = d2;
        bestIdx = i;
      }
    }
    hoverIndex = bestIdx;
    const hoverEl = document.getElementById('hover');
    if (bestIdx >= 0) {
      const p = trail[bestIdx];
      hoverEl.textContent = `点#${p.seq}  x=${p.x.toFixed(3)}m  y=${p.y.toFixed(3)}m  t=${Number(p.t).toFixed(1)}s  T=${fmtTemp(p.temp_c)}  H=${fmtHum(p.humidity_pct)}`;
    } else {
      hoverEl.textContent = '悬停轨迹点查看温湿度';
    }
    draw();
  }

  function connect() {
    const es = new EventSource('/events');
    es.onopen = () => statusEl.textContent = '已连接';
    es.onerror = () => statusEl.textContent = '连接异常，自动重连...';
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        pushPose(msg);
      } catch {}
    };
  }

  document.getElementById('reset').onclick = () => { trail = []; lastPose = null; center = {x: 0, y: 0}; draw(); };
  document.getElementById('zoomIn').onclick = () => { scalePxPerM = Math.min(800, scalePxPerM * 1.15); draw(); };
  document.getElementById('zoomOut').onclick = () => { scalePxPerM = Math.max(10, scalePxPerM / 1.15); draw(); };
  cv.addEventListener('mousemove', (ev) => updateHover(ev.clientX, ev.clientY));
  cv.addEventListener('mouseleave', () => {
    hoverIndex = -1;
    document.getElementById('hover').textContent = '悬停轨迹点查看温湿度';
    draw();
  });

  resize();
  connect();
})();
</script>
</body>
</html>
"""


class PoseHub:
    def __init__(self):
        self._clients = set()
        self._lock = threading.Lock()

    def add(self, q: queue.Queue):
        with self._lock:
            self._clients.add(q)

    def remove(self, q: queue.Queue):
        with self._lock:
            self._clients.discard(q)

    def publish(self, msg: dict):
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass


class UdpReceiver(threading.Thread):
    def __init__(self, bind_ip: str, udp_port: int, hub: PoseHub, stop_evt: threading.Event):
        super().__init__(daemon=True)
        self._bind_ip = bind_ip
        self._udp_port = int(udp_port)
        self._hub = hub
        self._stop_evt = stop_evt

    def run(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((self._bind_ip, self._udp_port))
        s.settimeout(0.5)
        while not self._stop_evt.is_set():
            try:
                data, _ = s.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            for line in data.splitlines():
                try:
                    msg = json.loads(line.decode("utf-8", errors="ignore"))
                except Exception:
                    continue
                if isinstance(msg, dict):
                    self._hub.publish(msg)
        try:
            s.close()
        except OSError:
            pass


def make_handler(hub: PoseHub):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path == "/" or self.path.startswith("/?"):
                body = HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path.startswith("/events"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                q = queue.Queue(maxsize=200)
                hub.add(q)
                try:
                    self.wfile.write(b"event: hello\ndata: {}\n\n")
                    self.wfile.flush()
                    last_send = time.time()
                    while True:
                        try:
                            msg = q.get(timeout=1.0)
                            data = json.dumps(msg, separators=(",", ":")).encode("utf-8")
                            self.wfile.write(b"data: " + data + b"\n\n")
                            self.wfile.flush()
                            last_send = time.time()
                        except queue.Empty:
                            if time.time() - last_send > 10:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                                last_send = time.time()
                except Exception:
                    pass
                finally:
                    hub.remove(q)
                return

            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("not found".encode("utf-8"))

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--http-bind", type=str, default="0.0.0.0")
    ap.add_argument("--http-port", type=int, default=8000)
    ap.add_argument("--udp-bind", type=str, default="0.0.0.0")
    ap.add_argument("--udp-port", type=int, default=5005)
    args = ap.parse_args()

    stop_evt = threading.Event()
    hub = PoseHub()
    rx = UdpReceiver(args.udp_bind, args.udp_port, hub, stop_evt)
    rx.start()

    server = ThreadingHTTPServer((args.http_bind, int(args.http_port)), make_handler(hub))
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_evt.set()
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
