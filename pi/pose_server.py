import argparse
import json
import socket
import time
import os
import sys
import threading
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from pimouse_core import FlowOdometry, Pose2D, estimate_grid_scale


@dataclass
class DhtState:
    temperature_c: Optional[float] = None
    humidity_pct: Optional[float] = None
    last_ok_t: Optional[float] = None
    last_try_t: float = 0.0
    backend: str = "none"


class DhtReader:
    def __init__(self, gpio_pin: int = 4, sensor_type: str = "DHT11", interval_s: float = 2.0):
        self._gpio_pin = int(gpio_pin)
        self._interval_s = float(interval_s)
        self._state = DhtState()
        self._sensor_type = sensor_type.upper()
        self._reader = None
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread = None
        self._init_backend()
        if self._reader is not None:
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()

    def _init_backend(self):
        try:
            import board  # type: ignore
            import adafruit_dht  # type: ignore

            pin = getattr(board, f"D{self._gpio_pin}")
            sensor = adafruit_dht.DHT11(pin, use_pulseio=False)

            def _read():
                return sensor.temperature, sensor.humidity

            self._reader = _read
            self._state.backend = "adafruit_dht"
            return
        except Exception:
            pass

        try:
            import Adafruit_DHT  # type: ignore

            sensor = getattr(Adafruit_DHT, self._sensor_type, Adafruit_DHT.DHT11)
            platform = getattr(Adafruit_DHT, "Raspberry_Pi", None)

            def _read():
                for _ in range(5):
                    if platform is None:
                        humidity, temperature = Adafruit_DHT.read(sensor, self._gpio_pin)
                    else:
                        humidity, temperature = Adafruit_DHT.read(sensor, self._gpio_pin, platform=platform)
                    if temperature is not None and humidity is not None:
                        return temperature, humidity
                    time.sleep(0.05)
                return None, None

            self._reader = _read
            self._state.backend = "Adafruit_DHT"
            return
        except Exception:
            pass

        self._reader = None
        self._state.backend = "unavailable"

    def _worker(self):
        while not self._stop_evt.is_set():
            now = time.time()
            try:
                temperature_c, humidity_pct = self._reader()
                with self._lock:
                    self._state.last_try_t = now
                    if temperature_c is not None and humidity_pct is not None:
                        self._state.temperature_c = float(temperature_c)
                        self._state.humidity_pct = float(humidity_pct)
                        self._state.last_ok_t = now
            except Exception:
                with self._lock:
                    self._state.last_try_t = now
            self._stop_evt.wait(self._interval_s)

    def update(self, now: float) -> DhtState:
        with self._lock:
            return DhtState(
                temperature_c=self._state.temperature_c,
                humidity_pct=self._state.humidity_pct,
                last_ok_t=self._state.last_ok_t,
                last_try_t=self._state.last_try_t,
                backend=self._state.backend,
            )


def _open_camera(index: int, width: int, height: int, fps: int):
    tried = []
    for candidate in [index] + [i for i in range(8) if i != index]:
        tried.append(candidate)
        cap = cv2.VideoCapture(candidate, cv2.CAP_V4L2)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(candidate)
        if not cap.isOpened():
            cap.release()
            continue
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
        if fps > 0:
            cap.set(cv2.CAP_PROP_FPS, float(fps))
        ok, _ = cap.read()
        if ok:
            return cap
        cap.release()
    raise SystemExit(f"camera open failed, tried indexes: {tried}")


def _make_udp_sender(pc_ip: str, pc_port: int, broadcast: bool):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if broadcast:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    addr = (pc_ip, int(pc_port))
    return sock, addr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera-index", type=int, default=0)
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=360)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--pc-ip", type=str, default="255.255.255.255")
    ap.add_argument("--pc-port", type=int, default=5005)
    ap.add_argument("--no-broadcast", action="store_true")
    ap.add_argument("--grid-size-m", type=float, default=0.5)
    ap.add_argument("--fov-width-m", type=float, default=2.25)
    ap.add_argument("--fov-height-m", type=float, default=1.25)
    ap.add_argument("--scale-refresh-s", type=float, default=3.0)
    ap.add_argument("--dht-gpio", type=int, default=4)
    ap.add_argument("--dht-type", type=str, default="DHT11")
    ap.add_argument("--dht-interval-s", type=float, default=2.0)
    ap.add_argument("--display", action="store_true")
    args = ap.parse_args()

    cap = _open_camera(args.camera_index, args.width, args.height, args.fps)

    sock, addr = _make_udp_sender(args.pc_ip, args.pc_port, broadcast=not args.no_broadcast)

    odom = FlowOdometry()
    pose = Pose2D()
    dht = DhtReader(gpio_pin=args.dht_gpio, sensor_type=args.dht_type, interval_s=args.dht_interval_s)

    seq = 0
    last_scale_t = 0.0
    meters_per_pixel_x = args.fov_width_m / float(args.width)
    meters_per_pixel_y = args.fov_height_m / float(args.height)
    scale_method = "fov"
    scale_conf = 0.2

    t0 = time.time()
    last_frame_t = None

    while True:
        ok, frame = cap.read()
        if not ok or frame is None:
            time.sleep(0.01)
            continue

        if frame.shape[1] != args.width or frame.shape[0] != args.height:
            frame = cv2.resize(frame, (args.width, args.height), interpolation=cv2.INTER_AREA)

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        now = time.time()
        dht_state = dht.update(now)
        if now - last_scale_t >= float(args.scale_refresh_s):
            est = estimate_grid_scale(gray, grid_size_m=float(args.grid_size_m))
            if est is not None:
                meters_per_pixel_x = float(est.meters_per_pixel_x)
                meters_per_pixel_y = float(est.meters_per_pixel_y)
                scale_method = est.method
                scale_conf = float(est.confidence)
                last_scale_t = now

        res = odom.update(gray)
        if res is not None:
            dx_m = -res.dx_pix * meters_per_pixel_x
            dy_m = -res.dy_pix * meters_per_pixel_y
            dtheta = -res.dtheta_rad
            pose.integrate_body_delta(dx_m, dy_m, dtheta)

        t_rel = now - t0
        if last_frame_t is None:
            dt = 0.0
        else:
            dt = float(now - last_frame_t)
        last_frame_t = now

        payload = {
            "seq": int(seq),
            "t": float(t_rel),
            "dt": float(dt),
            "x": float(pose.x_m),
            "y": float(pose.y_m),
            "theta": float(pose.theta_rad),
            "mpp_x": float(meters_per_pixel_x),
            "mpp_y": float(meters_per_pixel_y),
            "scale_method": str(scale_method),
            "scale_conf": float(scale_conf),
            "quality": float(res.quality) if res is not None else 0.0,
            "n_tracked": int(res.n_tracked) if res is not None else 0,
            "n_inliers": int(res.n_inliers) if res is not None else 0,
            "temp_c": dht_state.temperature_c,
            "humidity_pct": dht_state.humidity_pct,
            "dht_backend": dht_state.backend,
            "dht_age_s": None if dht_state.last_ok_t is None else float(now - dht_state.last_ok_t),
        }
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            sock.sendto(data, addr)
        except OSError:
            pass

        seq += 1

        if args.display:
            if payload["temp_c"] is None or payload["humidity_pct"] is None:
                dht_info = f"dht={payload['dht_backend']}"
            else:
                dht_info = f"T={payload['temp_c']:.1f}C H={payload['humidity_pct']:.1f}%"
            info = f"x={pose.x_m:.3f} y={pose.y_m:.3f} th={pose.theta_rad:.2f} q={payload['quality']:.2f} {scale_method}:{scale_conf:.2f} {dht_info}"
            vis = frame.copy()
            cv2.putText(vis, info, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2, cv2.LINE_AA)
            cv2.imshow("pimouse_pose", vis)
            key = cv2.waitKey(1) & 0xFF
            if key == 27:
                break

    cap.release()
    sock.close()
    if args.display:
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()

