import argparse
import json
import math
import os
import queue
import socket
import sys
import threading
import time
import tkinter as tk

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class UdpPoseReceiver(threading.Thread):
    def __init__(self, bind_ip: str, port: int, out_q: queue.Queue, stop_evt: threading.Event):
        super().__init__(daemon=True)
        self._bind_ip = bind_ip
        self._port = int(port)
        self._out_q = out_q
        self._stop_evt = stop_evt

    def run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self._bind_ip, self._port))
        sock.settimeout(0.5)
        while not self._stop_evt.is_set():
            try:
                data, _ = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            for line in data.splitlines():
                try:
                    msg = json.loads(line.decode("utf-8", errors="ignore"))
                except Exception:
                    continue
                try:
                    self._out_q.put_nowait(msg)
                except queue.Full:
                    pass
        try:
            sock.close()
        except OSError:
            pass


class PoseVizApp:
    def __init__(self, root: tk.Tk, max_trail: int = 5000):
        self._root = root
        self._max_trail = int(max_trail)
        self._canvas = tk.Canvas(root, width=960, height=640, bg="#111")
        self._canvas.pack(fill="both", expand=True)

        self._text = self._canvas.create_text(10, 10, anchor="nw", fill="#0f0", font=("Consolas", 14), text="")

        self._trail = []
        self._last_pose = None
        self._scale = 120.0
        self._center = (0.0, 0.0)

        self._canvas.bind("<Configure>", lambda _: self._redraw())
        root.bind("r", lambda _: self._reset())
        root.bind("+", lambda _: self._zoom(1.15))
        root.bind("-", lambda _: self._zoom(1 / 1.15))

    def _reset(self):
        self._trail.clear()
        self._last_pose = None
        self._center = (0.0, 0.0)
        self._redraw()

    def _zoom(self, k: float):
        self._scale = float(max(10.0, min(800.0, self._scale * float(k))))
        self._redraw()

    def push_pose(self, msg: dict):
        try:
            x = float(msg.get("x", 0.0))
            y = float(msg.get("y", 0.0))
            th = float(msg.get("theta", 0.0))
        except Exception:
            return
        self._last_pose = (x, y, th, msg)
        self._trail.append((x, y))
        if len(self._trail) > self._max_trail:
            self._trail = self._trail[-self._max_trail :]
        if len(self._trail) == 1:
            self._center = (x, y)
        self._redraw()

    def _world_to_canvas(self, x: float, y: float):
        w = float(self._canvas.winfo_width())
        h = float(self._canvas.winfo_height())
        cx, cy = self._center
        px = (x - cx) * self._scale + w * 0.5
        py = (y - cy) * self._scale + h * 0.5
        return px, py

    def _redraw(self):
        self._canvas.delete("trail")
        self._canvas.delete("pose")

        if not self._trail:
            self._canvas.itemconfigure(self._text, text="等待位置数据...  按 r 重置  按 +/- 缩放")
            return

        w = float(self._canvas.winfo_width())
        h = float(self._canvas.winfo_height())
        if self._last_pose is not None:
            x, y, th, msg = self._last_pose
            self._center = (x, y)
            info = [
                f"x={x:.3f} m",
                f"y={y:.3f} m",
                f"theta={th:.2f} rad",
                f"quality={float(msg.get('quality', 0.0)):.2f}",
                f"scale={msg.get('scale_method','?')}:{float(msg.get('scale_conf',0.0)):.2f}",
                f"mpp=({float(msg.get('mpp_x',0.0)):.4f},{float(msg.get('mpp_y',0.0)):.4f})",
                "按 r 重置  按 +/- 缩放",
            ]
            self._canvas.itemconfigure(self._text, text="  ".join(info))

        pts = []
        for x, y in self._trail:
            px, py = self._world_to_canvas(x, y)
            pts.extend([px, py])
        if len(pts) >= 4:
            self._canvas.create_line(*pts, fill="#39f", width=2, tags="trail")

        x, y, th, _ = self._last_pose
        px, py = self._world_to_canvas(x, y)
        r = 6
        self._canvas.create_oval(px - r, py - r, px + r, py + r, fill="#f33", outline="", tags="pose")
        ax = px + math.cos(th) * 30.0
        ay = py + math.sin(th) * 30.0
        self._canvas.create_line(px, py, ax, ay, fill="#f33", width=3, tags="pose")
        self._canvas.create_text(w - 10, h - 10, anchor="se", fill="#888", font=("Consolas", 12), text=f"{self._scale:.1f} px/m", tags="pose")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", type=str, default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--max-trail", type=int, default=5000)
    args = ap.parse_args()

    q = queue.Queue(maxsize=1000)
    stop_evt = threading.Event()
    rx = UdpPoseReceiver(args.bind, args.port, q, stop_evt)
    rx.start()

    root = tk.Tk()
    root.title("pimouse pose viz")
    app = PoseVizApp(root, max_trail=args.max_trail)

    def poll():
        latest = None
        while True:
            try:
                latest = q.get_nowait()
            except queue.Empty:
                break
        if latest is not None:
            app.push_pose(latest)
        root.after(30, poll)

    def on_close():
        stop_evt.set()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(30, poll)
    root.mainloop()


if __name__ == "__main__":
    main()

