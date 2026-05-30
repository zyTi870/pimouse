import argparse
import datetime as dt
import json
import os
import queue
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


BUILD = "pimouse-dashboard-v1.3"


def _now_ms() -> int:
    return int(time.time() * 1000.0)


def _date_key_from_ms(ts_ms: int) -> str:
    d = dt.datetime.fromtimestamp(ts_ms / 1000.0)
    return d.strftime("%Y-%m-%d")


class DataStore:
    def __init__(self, base_dir: str, max_file_mb: int = 128):
        self._base = Path(base_dir)
        self._base.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._max_file_bytes = int(max_file_mb) * 1024 * 1024
        self._latest = None

    def append(self, msg: dict) -> None:
        ts_ms = msg.get("epoch_ms")
        if not isinstance(ts_ms, (int, float)):
            ts_ms = msg.get("_pc_ts_ms")
        if not isinstance(ts_ms, (int, float)):
            ts_ms = _now_ms()
        ts_ms = int(ts_ms)
        msg["ts_ms"] = ts_ms
        msg["_pc_ts_ms"] = int(msg.get("_pc_ts_ms") or ts_ms)
        self._latest = msg

        day = _date_key_from_ms(ts_ms)
        out_path = self._base / f"{day}.jsonl"
        line = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")
        with self._lock:
            try:
                if out_path.exists() and out_path.stat().st_size > self._max_file_bytes:
                    alt = self._base / f"{day}-{int(ts_ms)}.jsonl"
                    out_path = alt
            except OSError:
                pass
            with open(out_path, "ab") as f:
                f.write(line)

    def latest(self):
        return self._latest

    def query(
        self,
        start_ms: int,
        end_ms: int,
        limit: int = 6000,
        fields: list[str] | None = None,
    ) -> list[dict]:
        if end_ms < start_ms:
            start_ms, end_ms = end_ms, start_ms
        start_day = _date_key_from_ms(start_ms)
        end_day = _date_key_from_ms(end_ms)
        days = []
        d0 = dt.datetime.strptime(start_day, "%Y-%m-%d").date()
        d1 = dt.datetime.strptime(end_day, "%Y-%m-%d").date()
        cur = d0
        while cur <= d1:
            days.append(cur.strftime("%Y-%m-%d"))
            cur += dt.timedelta(days=1)

        out: list[dict] = []
        for day in days:
            for p in sorted(self._base.glob(f"{day}*.jsonl")):
                try:
                    with open(p, "rb") as f:
                        for raw in f:
                            try:
                                msg = json.loads(raw.decode("utf-8", errors="ignore"))
                            except Exception:
                                continue
                            if not isinstance(msg, dict):
                                continue
                            ts = msg.get("ts_ms") or msg.get("epoch_ms") or msg.get("_pc_ts_ms")
                            if not isinstance(ts, (int, float)):
                                continue
                            ts = int(ts)
                            if ts < start_ms or ts > end_ms:
                                continue
                            if fields:
                                slim = {"ts_ms": ts}
                                for k in fields:
                                    if k in msg:
                                        slim[k] = msg.get(k)
                                if "x" in msg:
                                    slim["x"] = msg.get("x")
                                    slim["y"] = msg.get("y")
                                    slim["theta"] = msg.get("theta")
                                out.append(slim)
                            else:
                                out.append(msg)
                except OSError:
                    continue

        out.sort(key=lambda m: int(m.get("ts_ms") or 0))
        if limit is not None and limit > 0 and len(out) > int(limit):
            step = int((len(out) + int(limit) - 1) // int(limit))
            out = out[:: max(1, step)]
        return out


class UdpStatus:
    def __init__(self):
        self._lock = threading.Lock()
        self.bind_ok = False
        self.bind_error = ""
        self.last_rx_ms = 0
        self.rx_count = 0
        self.msg_count = 0
        self.store_errors = 0
        self.bind_ip = ""
        self.udp_port = 0

    def on_bind_ok(self, bind_ip: str, udp_port: int) -> None:
        with self._lock:
            self.bind_ok = True
            self.bind_error = ""
            self.bind_ip = str(bind_ip)
            self.udp_port = int(udp_port)

    def on_bind_error(self, bind_ip: str, udp_port: int, err: Exception) -> None:
        with self._lock:
            self.bind_ok = False
            self.bind_error = f"{type(err).__name__}: {err}"
            self.bind_ip = str(bind_ip)
            self.udp_port = int(udp_port)

    def on_rx(self, ts_ms: int) -> None:
        with self._lock:
            self.last_rx_ms = int(ts_ms)
            self.rx_count += 1

    def on_msg(self) -> None:
        with self._lock:
            self.msg_count += 1

    def on_store_error(self) -> None:
        with self._lock:
            self.store_errors += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "bind_ok": bool(self.bind_ok),
                "bind_error": str(self.bind_error),
                "udp_bind": str(self.bind_ip),
                "udp_port": int(self.udp_port),
                "last_rx_ms": int(self.last_rx_ms),
                "rx_count": int(self.rx_count),
                "msg_count": int(self.msg_count),
                "store_errors": int(self.store_errors),
            }


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>PiMouse Dashboard</title>
  <style>
    :root {
      --bg: #0b0d12;
      --panel: #101522;
      --panel2: #0f1420;
      --text: #e7e7e7;
      --muted: #98a2b3;
      --line: rgba(255,255,255,0.08);
      --accent: #7ef;
      --good: #60d394;
      --warn: #ffd166;
      --bad: #ff4d4d;
    }
    html, body { height: 100%; margin: 0; background: var(--bg); color: var(--text); font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, PingFang SC, Microsoft YaHei, sans-serif; }
    #app { height: 100%; display: flex; flex-direction: column; }
    header { padding: 12px 14px; display: flex; gap: 12px; align-items: center; flex-wrap: wrap; border-bottom: 1px solid var(--line); background: linear-gradient(180deg, rgba(255,255,255,0.04), rgba(255,255,255,0)); }
    header b { color: var(--accent); font-weight: 700; }
    .chip { padding: 4px 8px; border: 1px solid var(--line); background: rgba(255,255,255,0.03); border-radius: 999px; color: var(--muted); font-size: 12px; }
    .tabs { display: flex; gap: 8px; }
    .tab { cursor: pointer; padding: 6px 10px; border: 1px solid var(--line); background: rgba(255,255,255,0.02); border-radius: 10px; color: var(--muted); font-size: 13px; }
    .tab.active { background: rgba(126,255,255,0.10); color: var(--text); border-color: rgba(126,255,255,0.25); }
    .grow { flex: 1; }
    main { flex: 1; display: flex; gap: 12px; padding: 12px; min-height: 0; }
    .side { width: 320px; display: flex; flex-direction: column; gap: 12px; min-height: 0; }
    .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 12px; }
    .panel h3 { margin: 0 0 10px 0; font-size: 14px; color: var(--muted); font-weight: 600; }
    .kv { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .card { background: var(--panel2); border: 1px solid var(--line); border-radius: 12px; padding: 10px; }
    .card .k { color: var(--muted); font-size: 12px; }
    .card .v { font-size: 20px; font-weight: 700; margin-top: 2px; }
    .card .u { color: var(--muted); font-size: 12px; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    label { color: var(--muted); font-size: 12px; }
    input, select, button { background: rgba(255,255,255,0.04); color: var(--text); border: 1px solid var(--line); border-radius: 10px; padding: 6px 10px; }
    button { cursor: pointer; }
    button.primary { background: rgba(126,255,255,0.12); border-color: rgba(126,255,255,0.22); }
    button:disabled { opacity: 0.5; cursor: default; }
    .view { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 12px; min-height: 0; }
    .canvasWrap { flex: 1; min-height: 0; background: var(--panel); border: 1px solid var(--line); border-radius: 14px; overflow: hidden; display: flex; flex-direction: column; }
    .canvasTop { padding: 10px 12px; border-bottom: 1px solid var(--line); display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .canvasTop .hint { color: var(--muted); font-size: 12px; }
    canvas { width: 100%; height: 100%; display: block; background: #0c101a; }
    .hidden { display: none; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  </style>
</head>
<body>
<div id="app">
  <header>
    <div><b>PiMouse</b> <span class="chip">Dashboard</span></div>
    <div class="chip mono" id="build">__BUILD__</div>
    <div class="chip" id="status">连接中...</div>
    <div class="tabs">
      <div class="tab active" data-tab="realtime">实时</div>
      <div class="tab" data-tab="history">历史</div>
      <div class="tab" data-tab="map">地图</div>
      <div class="tab" data-tab="fft">FFT</div>
    </div>
    <div class="grow"></div>
    <div class="chip mono" id="clock">--</div>
  </header>

  <main>
    <div class="side">
      <div class="panel">
        <h3>实时值</h3>
        <div class="kv">
          <div class="card">
            <div class="k">温度</div>
            <div class="v" id="rtTemp">--</div>
            <div class="u">°C</div>
          </div>
          <div class="card">
            <div class="k">湿度</div>
            <div class="v" id="rtHum">--</div>
            <div class="u">%</div>
          </div>
          <div class="card">
            <div class="k">光照</div>
            <div class="v" id="rtLight">--</div>
            <div class="u">0~255</div>
          </div>
          <div class="card">
            <div class="k">位置</div>
            <div class="v mono" id="rtPose">--</div>
            <div class="u">m / rad</div>
          </div>
        </div>
      </div>

      <div class="panel" id="controlsRealtime">
        <h3>实时控制</h3>
        <div class="row">
          <button id="btnResetTrail">重置轨迹</button>
          <button id="btnCenter">居中</button>
        </div>
        <div class="row">
          <label>今日曲线</label>
          <span class="chip mono" id="todayRange">--</span>
        </div>
      </div>

      <div class="panel hidden" id="controlsHistory">
        <h3>历史查询</h3>
        <div class="row">
          <label>开始</label><input type="date" id="histStart" />
          <label>结束</label><input type="date" id="histEnd" />
        </div>
        <div class="row">
          <label>最大点数</label>
          <select id="histLimit">
            <option value="2000">2000</option>
            <option value="6000" selected>6000</option>
            <option value="12000">12000</option>
          </select>
          <button class="primary" id="btnLoadHist">加载</button>
        </div>
        <div class="row">
          <span class="chip" id="histStat">--</span>
        </div>
        <div class="row">
          <span class="hint">滚轮缩放，拖拽平移，双击重置视图</span>
        </div>
      </div>

      <div class="panel hidden" id="controlsMap">
        <h3>环境分布</h3>
        <div class="row">
          <label>参数</label>
          <select id="mapField">
            <option value="temp_c">温度</option>
            <option value="humidity_pct">湿度</option>
            <option value="light_raw">光照(0~255)</option>
          </select>
          <label>来源</label>
          <select id="mapSource">
            <option value="realtime" selected>实时(最近)</option>
            <option value="history">历史(已加载)</option>
          </select>
          <button class="primary" id="btnRebuildMap">刷新着色</button>
        </div>
        <div class="row">
          <span class="hint">按环境参数给轨迹分段着色（非热力图）</span>
        </div>
        <div class="row">
          <span class="chip mono" id="mapPick">点击轨迹点查看该点测量数据</span>
        </div>
      </div>

      <div class="panel hidden" id="controlsFft">
        <h3>FFT</h3>
        <div class="row">
          <label>信号</label>
          <select id="fftField">
            <option value="light_raw">光照</option>
            <option value="light_raw_ch0">光照 CH0</option>
            <option value="light_raw_ch1">光照 CH1</option>
            <option value="light_raw_ch2">光照 CH2</option>
            <option value="light_raw_ch3">光照 CH3</option>
            <option value="temp_c">温度</option>
            <option value="humidity_pct">湿度</option>
          </select>
          <label>N</label>
          <select id="fftN">
            <option value="128">128</option>
            <option value="256" selected>256</option>
            <option value="512">512</option>
          </select>
          <button class="primary" id="btnFft">计算</button>
        </div>
        <div class="row">
          <span class="hint">对最近 N 个采样做时域 + FFT（会自动插值到等间隔）</span>
        </div>
      </div>
    </div>

    <div class="view">
      <div class="canvasWrap" id="viewRealtime">
        <div class="canvasTop">
          <div class="chip">实时轨迹 + 今日曲线</div>
          <div class="hint">左侧是实时值；右侧上半轨迹，下半曲线</div>
        </div>
        <canvas id="cvRealtime"></canvas>
      </div>

      <div class="canvasWrap hidden" id="viewHistory">
        <div class="canvasTop">
          <div class="chip">历史曲线</div>
          <div class="hint">温度/湿度/光照三条曲线</div>
        </div>
        <canvas id="cvHistory"></canvas>
      </div>

      <div class="canvasWrap hidden" id="viewMap">
        <div class="canvasTop">
          <div class="chip">轨迹着色</div>
          <div class="hint">环境参数只体现在轨迹颜色变化</div>
        </div>
        <canvas id="cvMap"></canvas>
      </div>

      <div class="canvasWrap hidden" id="viewFft">
        <div class="canvasTop">
          <div class="chip">时域 + 频谱</div>
          <div class="hint">上：时域波形，下：幅度谱</div>
        </div>
        <canvas id="cvFft"></canvas>
      </div>
    </div>
  </main>
</div>

<script>
(() => {
  const state = {
    build: '__BUILD__',
    connected: false,
    server: { udp: { bind_ok: false, bind_error: '', last_rx_ms: 0, rx_count: 0 } },
    lastMsg: null,
    samples: [],
    maxSamples: 50000,
    trail: [],
    maxTrail: 12000,
    center: {x: 0, y: 0},
    view: 'realtime',
    today: { day: '', samples: [] },
    hist: { samples: [], view: {x0: 0, x1: 1} },
    map: { field: 'temp_c', source: 'realtime' },
    mapPick: { idx: -1, ts_ms: 0, x: 0, y: 0 },
    mapRender: { pts: [], w: 0, h: 0 },
    fft: { field: 'light_raw', N: 256, t: [], y: [], f: [], mag: [] },
  };

  const el = (id) => document.getElementById(id);
  const fmt = {
    n1: (v) => (Number.isFinite(v) ? v.toFixed(1) : '--'),
    n2: (v) => (Number.isFinite(v) ? v.toFixed(2) : '--'),
    u8: (v) => {
      const n = Number(v);
      if (!Number.isFinite(n)) return '--';
      const r = Math.round(n);
      if (r < 0 || r > 255) return '--';
      return String(r);
    },
  };
  function fmtTs(ts_ms) {
    const n = num(ts_ms);
    if (n === null) return '--';
    const d = new Date(n);
    return Number.isFinite(d.getTime()) ? d.toLocaleString() : '--';
  }

  function nowStr() {
    const d = new Date();
    const z = (x) => String(x).padStart(2, '0');
    return `${d.getFullYear()}-${z(d.getMonth()+1)}-${z(d.getDate())} ${z(d.getHours())}:${z(d.getMinutes())}:${z(d.getSeconds())}`;
  }

  setInterval(() => { el('clock').textContent = nowStr(); }, 500);
  el('clock').textContent = nowStr();
  el('build').textContent = state.build;

  function setTab(name) {
    state.view = name;
    document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === name));
    el('viewRealtime').classList.toggle('hidden', name !== 'realtime');
    el('viewHistory').classList.toggle('hidden', name !== 'history');
    el('viewMap').classList.toggle('hidden', name !== 'map');
    el('viewFft').classList.toggle('hidden', name !== 'fft');
    el('controlsRealtime').classList.toggle('hidden', name !== 'realtime');
    el('controlsHistory').classList.toggle('hidden', name !== 'history');
    el('controlsMap').classList.toggle('hidden', name !== 'map');
    el('controlsFft').classList.toggle('hidden', name !== 'fft');
    draw();
  }
  document.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => setTab(t.dataset.tab)));

  function num(v) { const n = Number(v); return Number.isFinite(n) ? n : null; }

  function ymdFromMs(ts_ms) {
    const d = new Date(ts_ms);
    const z = (x) => String(x).padStart(2, '0');
    return `${d.getFullYear()}-${z(d.getMonth()+1)}-${z(d.getDate())}`;
  }

  function mergeByTs(existing, incoming, limit) {
    const map = new Map();
    for (const s of existing) {
      const t = num(s.ts_ms);
      if (t !== null) map.set(String(Math.round(t)), s);
    }
    for (const s of incoming) {
      const t = num(s.ts_ms);
      if (t !== null) map.set(String(Math.round(t)), s);
    }
    const out = Array.from(map.values());
    out.sort((a,b) => (Number(a.ts_ms||0) - Number(b.ts_ms||0)));
    if (limit && out.length > limit) return out.slice(out.length - limit);
    return out;
  }

  function updateRealtimeCards(msg) {
    const temp = num(msg.temp_c);
    const hum = num(msg.humidity_pct);
    const light = num(msg.light_raw);
    el('rtTemp').textContent = temp === null ? '--' : temp.toFixed(1);
    el('rtHum').textContent = hum === null ? '--' : hum.toFixed(1);
    el('rtLight').textContent = light === null ? '--' : String(Math.round(light));
    const x = num(msg.x), y = num(msg.y), th = num(msg.theta);
    if (x === null || y === null || th === null) el('rtPose').textContent = '--';
    else el('rtPose').textContent = `${x.toFixed(3)},${y.toFixed(3)},${th.toFixed(2)}`;
  }

  function pushSample(msg) {
    const ts = num(msg.ts_ms) ?? num(msg.epoch_ms) ?? num(msg._pc_ts_ms);
    if (ts === null) return;
    msg.ts_ms = ts;
    state.lastMsg = msg;
    state.samples.push(msg);
    if (state.samples.length > state.maxSamples) state.samples = state.samples.slice(state.samples.length - state.maxSamples);
    const day = ymdFromMs(ts);
    if (!state.today.day) state.today.day = day;
    if (day === state.today.day) {
      state.today.samples.push(msg);
      if (state.today.samples.length > 20000) state.today.samples = state.today.samples.slice(state.today.samples.length - 20000);
    }
    const x = num(msg.x) ?? 0;
    const y = num(msg.y) ?? 0;
    state.trail.push({
      x,
      y,
      ts_ms: ts,
      temp_c: msg.temp_c,
      humidity_pct: msg.humidity_pct,
      light_raw: msg.light_raw,
      light_raw_ch0: msg.light_raw_ch0,
      light_raw_ch1: msg.light_raw_ch1,
      light_raw_ch2: msg.light_raw_ch2,
      light_raw_ch3: msg.light_raw_ch3,
    });
    if (state.trail.length > state.maxTrail) state.trail = state.trail.slice(state.trail.length - state.maxTrail);
    state.center = {x, y};
    updateRealtimeCards(msg);
  }

  function dayStartMs(ts_ms) {
    const d = new Date(ts_ms);
    d.setHours(0,0,0,0);
    return d.getTime();
  }
  function activeDayStartMs() {
    const last = state.lastMsg;
    const ts = last ? (num(last.ts_ms) ?? num(last.epoch_ms) ?? num(last._pc_ts_ms)) : null;
    return dayStartMs(ts ?? Date.now());
  }

  async function loadTodayFromServer() {
    let day = ymdFromMs(Date.now());
    try {
      const latestRes = await fetch('/api/latest');
      if (latestRes.ok) {
        const latest = await latestRes.json();
        const ts = num(latest.ts_ms) ?? num(latest.epoch_ms) ?? num(latest._pc_ts_ms);
        if (ts !== null) day = ymdFromMs(ts);
      }
    } catch {}
    const qs = new URLSearchParams({start: day, end: day, limit: '12000', fields: 'ts_ms,temp_c,humidity_pct,light_raw,x,y,theta,light_raw_ch0,light_raw_ch1,light_raw_ch2,light_raw_ch3'});
    try {
      const res = await fetch(`/api/query?${qs.toString()}`);
      if (!res.ok) return;
      const data = await res.json();
      if (!Array.isArray(data)) return;
      state.today.day = day;
      state.today.samples = mergeByTs(state.today.samples, data, 20000);
      state.samples = mergeByTs(state.samples, data, state.maxSamples);
      draw();
    } catch {}
  }

  function pickSeries(samples) {
    const xs = [];
    const temp = [];
    const hum = [];
    const light = [];
    for (const s of samples) {
      const t = num(s.ts_ms);
      if (t === null) continue;
      xs.push(t);
      temp.push(num(s.temp_c));
      hum.push(num(s.humidity_pct));
      light.push(num(s.light_raw));
    }
    return {xs, temp, hum, light};
  }

  function drawAxesTime(ctx, w, h, pad, x0, x1, y0, y1, gridN=5) {
    ctx.save();
    ctx.strokeStyle = 'rgba(255,255,255,0.08)';
    ctx.lineWidth = 1;
    for (let i=0;i<=gridN;i++){
      const k=i/gridN;
      const x=pad + k*(w-2*pad);
      const y=pad + k*(h-2*pad);
      ctx.beginPath(); ctx.moveTo(x, pad); ctx.lineTo(x, h-pad); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(w-pad, y); ctx.stroke();
    }
    ctx.fillStyle='rgba(255,255,255,0.65)';
    ctx.font='12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    const d0 = new Date(x0);
    const d1 = new Date(x1);
    const date0 = Number.isFinite(d0.getTime()) ? d0.toLocaleDateString('zh-CN', {year:'numeric', month:'2-digit', day:'2-digit'}) : '--';
    const date1 = Number.isFinite(d1.getTime()) ? d1.toLocaleDateString('zh-CN', {year:'numeric', month:'2-digit', day:'2-digit'}) : '--';
    const spanMs = Math.max(0, Number(x1) - Number(x0));

    function z2(n) { return String(n).padStart(2, '0'); }
    function timeStr(d, withSeconds) {
      if (!Number.isFinite(d.getTime())) return '--';
      const hh = z2(d.getHours());
      const mm = z2(d.getMinutes());
      if (!withSeconds) return `${hh}:${mm}`;
      const ss = z2(d.getSeconds());
      return `${hh}:${mm}:${ss}`;
    }

    let withSeconds = spanMs <= 2 * 3600 * 1000;
    let t0 = timeStr(d0, withSeconds);
    let t1 = timeStr(d1, withSeconds);
    const yDate = h - 22;
    const yTime = h - 6;
    const wL = Math.max(ctx.measureText(date0).width, ctx.measureText(t0).width);
    let wR = Math.max(ctx.measureText(date1).width, ctx.measureText(t1).width);
    let xR = (w - pad) - wR;
    if (xR < pad + wL + 10 && withSeconds) {
      withSeconds = false;
      t0 = timeStr(d0, withSeconds);
      t1 = timeStr(d1, withSeconds);
      wR = Math.max(ctx.measureText(date1).width, ctx.measureText(t1).width);
      xR = (w - pad) - wR;
    }
    const overlap = xR < pad + wL + 10;
    ctx.fillText(date0, pad, yDate);
    if (!overlap) ctx.fillText(date1, xR, yDate);
    ctx.fillText(t0, pad, yTime);
    if (!overlap) ctx.fillText(t1, xR, yTime);
    ctx.restore();
  }

  function drawAxesNum(ctx, w, h, pad, x0, x1, y0, y1, xUnit, gridN=5) {
    ctx.save();
    ctx.strokeStyle = 'rgba(255,255,255,0.08)';
    ctx.lineWidth = 1;
    for (let i=0;i<=gridN;i++){
      const k=i/gridN;
      const x=pad + k*(w-2*pad);
      const y=pad + k*(h-2*pad);
      ctx.beginPath(); ctx.moveTo(x, pad); ctx.lineTo(x, h-pad); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(w-pad, y); ctx.stroke();
    }
    ctx.fillStyle='rgba(255,255,255,0.65)';
    ctx.font='12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    const unit = xUnit ? ` ${xUnit}` : '';
    const span = Math.abs(Number(x1) - Number(x0));
    const digits = span >= 1000 ? 0 : span >= 100 ? 1 : 2;
    const a = Number.isFinite(x0) ? x0.toFixed(digits) : '--';
    const b = Number.isFinite(x1) ? x1.toFixed(digits) : '--';
    const left = `${a}${unit}`;
    const right = `${b}${unit}`;
    const yLabel = h - 6;
    const wL = ctx.measureText(left).width;
    const wR = ctx.measureText(right).width;
    const xL = pad;
    const xR = (w - pad) - wR;
    const overlap = xR < xL + wL + 10;
    ctx.fillText(left, xL, yLabel);
    if (!overlap) ctx.fillText(right, xR, yLabel);
    ctx.restore();
  }

  function drawLine(ctx, pts, color) {
    if (pts.length < 2) return;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i=1;i<pts.length;i++) ctx.lineTo(pts[i].x, pts[i].y);
    ctx.stroke();
    ctx.restore();
  }

  function boundsOf(series) {
    let min = Infinity, max = -Infinity;
    for (const v of series) {
      if (v === null || v === undefined) continue;
      const n = Number(v);
      if (!Number.isFinite(n)) continue;
      if (n < min) min = n;
      if (n > max) max = n;
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) return null;
    if (min === max) return {min: min - 1, max: max + 1};
    const pad = (max - min) * 0.08;
    return {min: min - pad, max: max + pad};
  }

  function mapToPts(xs, ys, x0, x1, y0, y1, w, h, pad) {
    const pts = [];
    for (let i=0;i<xs.length;i++){
      const x = xs[i], y = ys[i];
      if (y === null || y === undefined) continue;
      const xv = Number(x), yv = Number(y);
      if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
      const px = pad + ((xv - x0) / (x1 - x0)) * (w - 2*pad);
      const py = h - pad - ((yv - y0) / (y1 - y0)) * (h - 2*pad);
      pts.push({x: px, y: py});
    }
    return pts;
  }

  function resizeCanvas(cv) {
    const dpr = window.devicePixelRatio || 1;
    const rect = cv.getBoundingClientRect();
    cv.width = Math.max(2, Math.floor(rect.width * dpr));
    cv.height = Math.max(2, Math.floor(rect.height * dpr));
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr,0,0,dpr,0,0);
    return {w: rect.width, h: rect.height, ctx};
  }

  function drawRealtime() {
    const cv = el('cvRealtime');
    const {w, h, ctx} = resizeCanvas(cv);
    ctx.clearRect(0,0,w,h);
    const mid = Math.floor(h * 0.55);
    const pad = 46;

    ctx.save();
    ctx.fillStyle = '#0c101a';
    ctx.fillRect(0,0,w,mid);
    ctx.fillRect(0,mid,w,h-mid);
    ctx.strokeStyle = 'rgba(255,255,255,0.08)';
    ctx.beginPath(); ctx.moveTo(0, mid); ctx.lineTo(w, mid); ctx.stroke();
    ctx.restore();

    const trail = state.trail;
    if (trail.length >= 2) {
      let minx=Infinity,maxx=-Infinity,miny=Infinity,maxy=-Infinity;
      for (const p of trail) { minx=Math.min(minx,p.x); maxx=Math.max(maxx,p.x); miny=Math.min(miny,p.y); maxy=Math.max(maxy,p.y); }
      if (minx === maxx) { minx -= 1; maxx += 1; }
      if (miny === maxy) { miny -= 1; maxy += 1; }
      const pad2 = 28;
      const sx = (w - 2*pad2) / (maxx - minx);
      const sy = (mid - 2*pad2) / (maxy - miny);
      const s = Math.min(sx, sy);
      const ox = pad2 + (w - 2*pad2 - (maxx-minx)*s)/2 - minx*s;
      const oy = pad2 + (mid - 2*pad2 - (maxy-miny)*s)/2 - miny*s;
      ctx.save();
      ctx.strokeStyle = 'rgba(126,255,255,0.18)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let i=0;i<trail.length;i++){
        const px = ox + trail[i].x*s;
        const py = oy + trail[i].y*s;
        if (i===0) ctx.moveTo(px,py); else ctx.lineTo(px,py);
      }
      ctx.stroke();
      const last = trail[trail.length-1];
      ctx.fillStyle = '#ff4d4d';
      ctx.beginPath();
      ctx.arc(ox + last.x*s, oy + last.y*s, 5, 0, Math.PI*2);
      ctx.fill();
      ctx.restore();
    } else {
      ctx.save();
      ctx.fillStyle = 'rgba(255,255,255,0.55)';
      ctx.font = '14px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
      ctx.fillText('等待轨迹数据...', 16, 28);
      ctx.restore();
    }

    const start = activeDayStartMs();
    const end = Date.now();
    const today = (state.today.samples || []).filter(s => (num(s.ts_ms) ?? 0) >= start);
    const dayLabel = state.today.day || ymdFromMs(start);
    el('todayRange').textContent = `${dayLabel} 00:00 ~ 现在 (${today.length})`;
    const {xs, temp, hum, light} = pickSeries(today);

    const bTemp = boundsOf(temp);
    const bHum = boundsOf(hum);
    const bLight = boundsOf(light);
    const yMin = Math.min(bTemp?.min ?? 0, bHum?.min ?? 0, bLight?.min ?? 0);
    const yMax = Math.max(bTemp?.max ?? 1, bHum?.max ?? 1, bLight?.max ?? 1);

    ctx.save();
    ctx.translate(0, mid);
    drawAxesTime(ctx, w, h - mid, pad, start, end, yMin, yMax, 5);
    const ptsT = mapToPts(xs, temp, start, end, yMin, yMax, w, h - mid, pad);
    const ptsH = mapToPts(xs, hum, start, end, yMin, yMax, w, h - mid, pad);
    const ptsL = mapToPts(xs, light, start, end, yMin, yMax, w, h - mid, pad);
    drawLine(ctx, ptsT, '#ff6b6b');
    drawLine(ctx, ptsH, '#60d394');
    drawLine(ctx, ptsL, '#74a3ff');
    ctx.fillStyle='rgba(255,255,255,0.75)';
    ctx.font='12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    ctx.fillText('红=温度  绿=湿度  蓝=光照', 16, 20);
    ctx.restore();
  }

  function drawHistory() {
    const cv = el('cvHistory');
    const {w, h, ctx} = resizeCanvas(cv);
    ctx.clearRect(0,0,w,h);
    const pad = 46;
    const s = state.hist.samples;
    if (!s || s.length < 2) {
      ctx.fillStyle='rgba(255,255,255,0.55)';
      ctx.font='14px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
      ctx.fillText('点击左侧“加载”获取历史数据', 16, 28);
      return;
    }
    const {xs, temp, hum, light} = pickSeries(s);
    const x0 = xs[0], x1 = xs[xs.length-1];
    const bTemp = boundsOf(temp);
    const bHum = boundsOf(hum);
    const bLight = boundsOf(light);
    const yMin = Math.min(bTemp?.min ?? 0, bHum?.min ?? 0, bLight?.min ?? 0);
    const yMax = Math.max(bTemp?.max ?? 1, bHum?.max ?? 1, bLight?.max ?? 1);
    const view = state.hist.view;
    const vx0 = view.x0 || x0;
    const vx1 = view.x1 || x1;
    drawAxesTime(ctx, w, h, pad, vx0, vx1, yMin, yMax, 6);
    const ptsT = mapToPts(xs, temp, vx0, vx1, yMin, yMax, w, h, pad);
    const ptsH = mapToPts(xs, hum, vx0, vx1, yMin, yMax, w, h, pad);
    const ptsL = mapToPts(xs, light, vx0, vx1, yMin, yMax, w, h, pad);
    drawLine(ctx, ptsT, '#ff6b6b');
    drawLine(ctx, ptsH, '#60d394');
    drawLine(ctx, ptsL, '#74a3ff');
    ctx.fillStyle='rgba(255,255,255,0.75)';
    ctx.font='12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    ctx.fillText('红=温度  绿=湿度  蓝=光照', 16, 20);
  }

  function colorRamp01(t) {
    const x = Math.max(0, Math.min(1, t));
    const r = Math.round(30 + x * 220);
    const g = Math.round(180 - x * 120);
    const b = Math.round(255 - x * 170);
    return [r,g,b];
  }

  function drawMap() {
    const cv = el('cvMap');
    const {w, h, ctx} = resizeCanvas(cv);
    ctx.clearRect(0,0,w,h);
    const src = state.map.source === 'history' ? (state.hist.samples || []) : (state.trail || []);
    const field = state.map.field;
    const pts = [];
    for (const p of src) {
      const x = num(p.x), y = num(p.y);
      const v = num(p[field]);
      if (x === null || y === null) continue;
      pts.push({
        x,
        y,
        v,
        ts_ms: num(p.ts_ms),
        temp_c: num(p.temp_c),
        humidity_pct: num(p.humidity_pct),
        light_raw: num(p.light_raw),
        light_raw_ch0: num(p.light_raw_ch0),
        light_raw_ch1: num(p.light_raw_ch1),
        light_raw_ch2: num(p.light_raw_ch2),
        light_raw_ch3: num(p.light_raw_ch3),
      });
    }
    if (pts.length < 2) {
      ctx.fillStyle='rgba(255,255,255,0.55)';
      ctx.font='14px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
      ctx.fillText('没有足够的轨迹数据', 16, 28);
      state.mapRender = { pts: [], w, h };
      return;
    }

    let minx=Infinity,maxx=-Infinity,miny=Infinity,maxy=-Infinity;
    let vmin=Infinity,vmax=-Infinity;
    for (const p of pts) {
      minx=Math.min(minx,p.x); maxx=Math.max(maxx,p.x);
      miny=Math.min(miny,p.y); maxy=Math.max(maxy,p.y);
      if (p.v !== null && p.v !== undefined) {
        vmin=Math.min(vmin,p.v);
        vmax=Math.max(vmax,p.v);
      }
    }
    if (!Number.isFinite(vmin) || !Number.isFinite(vmax) || vmin === vmax) { vmin = 0; vmax = 1; }
    if (minx===maxx) { minx-=1; maxx+=1; }
    if (miny===maxy) { miny-=1; maxy+=1; }
    const pad = 24;
    const sx = (w - 2*pad) / (maxx - minx);
    const sy = (h - 2*pad) / (maxy - miny);
    const s = Math.min(sx, sy);
    const ox = pad + (w - 2*pad - (maxx-minx)*s)/2 - minx*s;
    const oy = pad + (h - 2*pad - (maxy-miny)*s)/2 - miny*s;

    ctx.save();
    ctx.strokeStyle = 'rgba(255,255,255,0.08)';
    ctx.lineWidth = 1;
    ctx.strokeRect(pad, pad, w - 2*pad, h - 2*pad);
    ctx.restore();

    const renderPts = [];
    for (let i=0;i<pts.length;i++){
      renderPts.push({
        px: ox + pts[i].x*s,
        py: oy + pts[i].y*s,
        p: pts[i],
        idx: i,
      });
    }
    state.mapRender = { pts: renderPts, w, h };

    for (let i=1;i<pts.length;i++){
      const a = pts[i-1];
      const b = pts[i];
      const v = b.v;
      const t = v === null || v === undefined ? 0.0 : Math.max(0, Math.min(1, (v - vmin)/(vmax - vmin)));
      const [r,g,bl] = colorRamp01(t);
      ctx.save();
      ctx.strokeStyle = `rgb(${r},${g},${bl})`;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(ox + a.x*s, oy + a.y*s);
      ctx.lineTo(ox + b.x*s, oy + b.y*s);
      ctx.stroke();
      ctx.restore();
    }
    const last = pts[pts.length-1];
    ctx.save();
    ctx.fillStyle = '#ff4d4d';
    ctx.beginPath();
    ctx.arc(ox + last.x*s, oy + last.y*s, 5, 0, Math.PI*2);
    ctx.fill();
    ctx.restore();

    if (state.mapPick && state.mapPick.idx >= 0 && state.mapPick.idx < renderPts.length) {
      const sel = renderPts[state.mapPick.idx];
      ctx.save();
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(sel.px, sel.py, 8, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    ctx.save();
    ctx.fillStyle='rgba(255,255,255,0.85)';
    ctx.font='12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    ctx.fillText(`${field}  v=[${vmin.toFixed(2)}, ${vmax.toFixed(2)}]  来源=${state.map.source==='history'?'历史':'实时'}`, 16, 20);
    ctx.restore();
  }

  function fftRadix2(re, im) {
    const n = re.length;
    let j = 0;
    for (let i = 1; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) {
        [re[i], re[j]] = [re[j], re[i]];
        [im[i], im[j]] = [im[j], im[i]];
      }
    }
    for (let len = 2; len <= n; len <<= 1) {
      const ang = -2 * Math.PI / len;
      const wlenRe = Math.cos(ang);
      const wlenIm = Math.sin(ang);
      for (let i = 0; i < n; i += len) {
        let wRe = 1, wIm = 0;
        for (let k = 0; k < len / 2; k++) {
          const uRe = re[i + k], uIm = im[i + k];
          const vRe = re[i + k + len/2] * wRe - im[i + k + len/2] * wIm;
          const vIm = re[i + k + len/2] * wIm + im[i + k + len/2] * wRe;
          re[i + k] = uRe + vRe;
          im[i + k] = uIm + vIm;
          re[i + k + len/2] = uRe - vRe;
          im[i + k + len/2] = uIm - vIm;
          const nRe = wRe * wlenRe - wIm * wlenIm;
          const nIm = wRe * wlenIm + wIm * wlenRe;
          wRe = nRe; wIm = nIm;
        }
      }
    }
  }

  function computeFft(field, N) {
    const s = state.samples;
    const vals = [];
    const times = [];
    for (let i = s.length - 1; i >= 0 && vals.length < N; i--) {
      const v = num(s[i][field]);
      const t = num(s[i].ts_ms);
      if (v === null || t === null) continue;
      vals.push(v);
      times.push(t);
    }
    vals.reverse(); times.reverse();
    if (vals.length < 16) return null;
    const dtList = [];
    for (let i=1;i<times.length;i++) dtList.push((times[i]-times[i-1])/1000.0);
    dtList.sort((a,b)=>a-b);
    const dt = dtList[Math.floor(dtList.length/2)] || 0.2;
    const fs = 1.0 / Math.max(1e-3, dt);
    const t0 = times[0]/1000.0;
    const yUni = [];
    const tUni = [];
    for (let i=0;i<N;i++){
      const t = t0 + i*dt;
      tUni.push(t);
      const target = t*1000.0;
      let j = 0;
      while (j+1 < times.length && times[j+1] < target) j++;
      if (j+1 >= times.length) yUni.push(vals[vals.length-1]);
      else {
        const tA = times[j], tB = times[j+1];
        const a = vals[j], b = vals[j+1];
        const k = (target - tA) / Math.max(1.0, (tB - tA));
        yUni.push(a + (b - a) * k);
      }
    }
    const re = yUni.slice();
    const im = new Array(N).fill(0);
    for (let i=0;i<N;i++){
      const w = 0.5 - 0.5*Math.cos(2*Math.PI*i/(N-1));
      re[i] *= w;
    }
    fftRadix2(re, im);
    const mag = [];
    const freq = [];
    for (let k=0;k<N/2;k++){
      const m = Math.sqrt(re[k]*re[k] + im[k]*im[k]) / (N/2);
      mag.push(m);
      freq.push(k * fs / N);
    }
    return {tUni, yUni, freq, mag};
  }

  function drawFft() {
    const cv = el('cvFft');
    const {w, h, ctx} = resizeCanvas(cv);
    ctx.clearRect(0,0,w,h);
    const mid = Math.floor(h * 0.5);
    const pad = 46;
    const fft = state.fft;
    if (!fft || !fft.y || fft.y.length < 16) {
      ctx.fillStyle='rgba(255,255,255,0.55)';
      ctx.font='14px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
      ctx.fillText('点击左侧“计算”生成波形与频谱', 16, 28);
      return;
    }
    const yB = boundsOf(fft.y) || {min: -1, max: 1};
    const t0 = fft.t[0], t1 = fft.t[fft.t.length-1];
    drawAxesTime(ctx, w, mid, pad, t0*1000, t1*1000, yB.min, yB.max, 5);
    const pts = [];
    for (let i=0;i<fft.t.length;i++){
      const x = fft.t[i]*1000;
      const y = fft.y[i];
      const px = pad + ((x - t0*1000) / ((t1-t0)*1000)) * (w - 2*pad);
      const py = mid - pad - ((y - yB.min) / (yB.max - yB.min)) * (mid - 2*pad);
      pts.push({x:px, y:py});
    }
    drawLine(ctx, pts, '#74a3ff');
    const mB = boundsOf(fft.mag) || {min:0,max:1};
    const f1 = fft.f[fft.f.length-1];
    ctx.save();
    ctx.translate(0, mid);
    drawAxesNum(ctx, w, h-mid, pad, 0, f1, mB.min, mB.max, 'Hz', 5);
    const pts2 = [];
    for (let i=0;i<fft.f.length;i++){
      const f = fft.f[i];
      const m = fft.mag[i];
      const px = pad + (f / f1) * (w - 2*pad);
      const py = (h-mid - pad) - ((m - mB.min) / (mB.max - mB.min)) * ((h-mid) - 2*pad);
      pts2.push({x:px, y:py});
    }
    drawLine(ctx, pts2, '#ff6b6b');
    ctx.fillStyle='rgba(255,255,255,0.75)';
    ctx.font='12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    ctx.fillText(`fs≈${(fft.f[fft.f.length-1]*2).toFixed(2)}Hz`, 16, 20);
    ctx.restore();
  }

  function draw() {
    if (state.view === 'realtime') drawRealtime();
    if (state.view === 'history') drawHistory();
    if (state.view === 'map') drawMap();
    if (state.view === 'fft') drawFft();
  }

  window.addEventListener('resize', draw);

  el('btnResetTrail').onclick = () => { state.trail = []; draw(); };
  el('btnCenter').onclick = () => { draw(); };

  function ymd(d) {
    const z = (x) => String(x).padStart(2,'0');
    return `${d.getFullYear()}-${z(d.getMonth()+1)}-${z(d.getDate())}`;
  }
  const today = new Date();
  el('histEnd').value = ymd(today);
  const y2 = new Date(today.getTime() - 24*3600*1000);
  el('histStart').value = ymd(y2);

  async function loadHistory() {
    const start = el('histStart').value;
    const end = el('histEnd').value;
    const limit = Number(el('histLimit').value || 6000);
    el('histStat').textContent = '加载中...';
    const qs = new URLSearchParams({start, end, limit: String(limit), fields: 'ts_ms,temp_c,humidity_pct,light_raw,x,y,theta'});
    const res = await fetch(`/api/query?${qs.toString()}`);
    if (!res.ok) { el('histStat').textContent = `加载失败 ${res.status}`; return; }
    const data = await res.json();
    state.hist.samples = Array.isArray(data) ? data : [];
    if (state.hist.samples.length >= 2) {
      const xs = state.hist.samples.map(s => Number(s.ts_ms || 0)).filter(n => Number.isFinite(n));
      xs.sort((a,b)=>a-b);
      state.hist.view = {x0: xs[0], x1: xs[xs.length-1]};
    }
    el('histStat').textContent = `点数 ${state.hist.samples.length}`;
    draw();
  }
  el('btnLoadHist').onclick = () => loadHistory();

  function attachPanZoom(cv, viewKey) {
    let down = false;
    let lastX = 0;
    cv.addEventListener('dblclick', () => {
      const s = state.hist.samples;
      if (s && s.length >= 2) {
        const xs = s.map(m => Number(m.ts_ms||0)).filter(n=>Number.isFinite(n)).sort((a,b)=>a-b);
        state.hist.view = {x0: xs[0], x1: xs[xs.length-1]};
        draw();
      }
    });
    cv.addEventListener('mousedown', (ev) => { down = true; lastX = ev.clientX; });
    window.addEventListener('mouseup', () => { down = false; });
    window.addEventListener('mousemove', (ev) => {
      if (!down) return;
      const dx = ev.clientX - lastX;
      lastX = ev.clientX;
      const v = state.hist.view;
      const span = v.x1 - v.x0;
      const k = dx / Math.max(1, cv.getBoundingClientRect().width);
      const shift = -k * span;
      state.hist.view = {x0: v.x0 + shift, x1: v.x1 + shift};
      draw();
    });
    cv.addEventListener('wheel', (ev) => {
      ev.preventDefault();
      const v = state.hist.view;
      const span = v.x1 - v.x0;
      const factor = ev.deltaY > 0 ? 1.12 : 0.90;
      const mx = ev.offsetX / Math.max(1, cv.getBoundingClientRect().width);
      const cx = v.x0 + span * mx;
      const nspan = span * factor;
      state.hist.view = {x0: cx - nspan*mx, x1: cx + nspan*(1-mx)};
      draw();
    }, {passive:false});
  }
  attachPanZoom(el('cvHistory'), 'hist');

  el('mapField').onchange = () => { state.map.field = el('mapField').value; };
  el('mapSource').onchange = () => { state.map.source = el('mapSource').value; };
  el('btnRebuildMap').onclick = async () => {
    state.map.field = el('mapField').value;
    state.map.source = el('mapSource').value;
    draw();
  };

  el('cvMap').addEventListener('click', (ev) => {
    const cv = el('cvMap');
    const rect = cv.getBoundingClientRect();
    const x = ev.clientX - rect.left;
    const y = ev.clientY - rect.top;
    const pts = (state.mapRender && state.mapRender.pts) ? state.mapRender.pts : [];
    if (!pts.length) return;
    let best = null;
    let bestD2 = 14 * 14;
    for (const rp of pts) {
      const dx = rp.px - x;
      const dy = rp.py - y;
      const d2 = dx*dx + dy*dy;
      if (d2 < bestD2) { bestD2 = d2; best = rp; }
    }
    if (!best) return;
    state.mapPick = { idx: best.idx, ts_ms: best.p.ts_ms || 0, x: best.p.x, y: best.p.y };
    const p = best.p;
    const txt =
      `t=${fmtTs(p.ts_ms)}  x=${p.x.toFixed(3)} y=${p.y.toFixed(3)}  ` +
      `T=${p.temp_c===null?'--':p.temp_c.toFixed(1)}C  ` +
      `H=${p.humidity_pct===null?'--':p.humidity_pct.toFixed(1)}%  ` +
      `L=${p.light_raw===null?'--':String(Math.round(p.light_raw))}  ` +
      `ch[${p.light_raw_ch0===null?'--':String(Math.round(p.light_raw_ch0))},${p.light_raw_ch1===null?'--':String(Math.round(p.light_raw_ch1))},${p.light_raw_ch2===null?'--':String(Math.round(p.light_raw_ch2))},${p.light_raw_ch3===null?'--':String(Math.round(p.light_raw_ch3))}]`;
    el('mapPick').textContent = txt;
    draw();
  });

  el('fftField').onchange = () => state.fft.field = el('fftField').value;
  el('fftN').onchange = () => state.fft.N = Number(el('fftN').value || 256);
  el('btnFft').onclick = () => {
    const field = el('fftField').value;
    const N = Number(el('fftN').value || 256);
    const res = computeFft(field, N);
    if (!res) return;
    state.fft = {field, N, t: res.tUni, y: res.yUni, f: res.freq, mag: res.mag};
    draw();
  };

  function connect() {
    const es = new EventSource('/events');
    es.onopen = () => { el('status').textContent = '已连接'; state.connected = true; };
    es.onerror = () => { el('status').textContent = '连接异常，自动重连...'; state.connected = false; };
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        pushSample(msg);
        if (state.view === 'realtime') draw();
      } catch {}
    };
  }

  async function pollStatus() {
    try {
      const res = await fetch('/api/status');
      if (!res.ok) return;
      const st = await res.json();
      state.server = st || state.server;
      const udp = (st && st.udp) ? st.udp : null;
      if (udp && udp.last_rx_ms) {
        const ageS = Math.max(0, (Date.now() - Number(udp.last_rx_ms)) / 1000);
        const msgCount = Number(udp.msg_count || 0);
        const errCount = Number(udp.store_errors || 0);
        if (errCount > 0) {
          el('status').textContent = `保存异常 err=${errCount} msg=${msgCount}`;
        } else {
          el('status').textContent = ageS < 2 ? `数据正常 msg=${msgCount}` : `数据延迟 ${ageS.toFixed(1)}s msg=${msgCount}`;
        }
      } else if (udp && udp.bind_ok === false && udp.bind_error) {
        el('status').textContent = `UDP绑定失败`;
      }
    } catch {}
  }

  connect();
  setInterval(pollStatus, 1200);
  pollStatus();
  loadTodayFromServer();
  setInterval(loadTodayFromServer, 60 * 1000);
  draw();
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
    def __init__(
        self,
        bind_ip: str,
        udp_port: int,
        hub: PoseHub,
        store: DataStore,
        status: UdpStatus,
        stop_evt: threading.Event,
    ):
        super().__init__(daemon=True)
        self._bind_ip = bind_ip
        self._udp_port = int(udp_port)
        self._hub = hub
        self._store = store
        self._status = status
        self._stop_evt = stop_evt

    def run(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((self._bind_ip, self._udp_port))
            self._status.on_bind_ok(self._bind_ip, self._udp_port)
        except OSError as e:
            self._status.on_bind_error(self._bind_ip, self._udp_port, e)
            return
        s.settimeout(0.5)
        while not self._stop_evt.is_set():
            try:
                data, _ = s.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            pc_ts = _now_ms()
            self._status.on_rx(pc_ts)
            for line in data.splitlines():
                try:
                    msg = json.loads(line.decode("utf-8", errors="ignore"))
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                self._status.on_msg()
                msg["_pc_ts_ms"] = pc_ts
                if "ts_ms" not in msg:
                    msg["ts_ms"] = int(msg.get("epoch_ms") or pc_ts)
                try:
                    self._store.append(msg)
                except Exception:
                    self._status.on_store_error()
                self._hub.publish(msg)
        try:
            s.close()
        except OSError:
            pass


def _json_reply(h: BaseHTTPRequestHandler, obj, status: int = 200):
    body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    h.send_response(int(status))
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


def make_handler(hub: PoseHub, store: DataStore, udp_status: UdpStatus):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            u = urlparse(self.path)
            path = u.path
            qs = parse_qs(u.query or "")

            if path == "/api/version":
                _json_reply(self, {"build": BUILD})
                return

            if path == "/api/latest":
                _json_reply(self, store.latest() or {})
                return

            if path == "/api/status":
                _json_reply(
                    self,
                    {
                        "build": BUILD,
                        "utc_ms": _now_ms(),
                        "udp": udp_status.snapshot(),
                    },
                )
                return

            if path == "/api/query":
                start = (qs.get("start") or [""])[0]
                end = (qs.get("end") or [""])[0]
                limit = int((qs.get("limit") or ["6000"])[0])
                fields_s = (qs.get("fields") or [""])[0]
                fields = [f.strip() for f in fields_s.split(",") if f.strip()] if fields_s else None

                try:
                    if start and end:
                        d0 = dt.datetime.strptime(start, "%Y-%m-%d").replace(hour=0, minute=0, second=0, microsecond=0)
                        d1 = dt.datetime.strptime(end, "%Y-%m-%d").replace(hour=23, minute=59, second=59, microsecond=999000)
                        start_ms = int(d0.timestamp() * 1000.0)
                        end_ms = int(d1.timestamp() * 1000.0)
                    else:
                        now = _now_ms()
                        start_ms = now - 24 * 3600 * 1000
                        end_ms = now
                except Exception:
                    now = _now_ms()
                    start_ms = now - 24 * 3600 * 1000
                    end_ms = now

                data = store.query(start_ms=start_ms, end_ms=end_ms, limit=limit, fields=fields)
                _json_reply(self, data)
                return

            if path == "/" or path.startswith("/"):
                if path == "/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()

                    q = queue.Queue(maxsize=300)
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

                if path == "/" or path.startswith("/?"):
                    body = HTML.replace("__BUILD__", BUILD).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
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
    ap.add_argument("--data-dir", type=str, default=str(Path(__file__).resolve().parent / "pc_data"))
    args = ap.parse_args()

    stop_evt = threading.Event()
    hub = PoseHub()
    store = DataStore(args.data_dir)
    udp_status = UdpStatus()
    rx = UdpReceiver(args.udp_bind, args.udp_port, hub, store, udp_status, stop_evt)
    rx.start()

    server = ThreadingHTTPServer((args.http_bind, int(args.http_port)), make_handler(hub, store, udp_status))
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
