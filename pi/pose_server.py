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


class OdomSmoother:
    def __init__(
        self,
        alpha_good: float = 0.35,
        alpha_bad: float = 0.05,
        quality_min: float = 0.25,
        min_inliers: int = 12,
        max_speed_mps: float = 0.8,
        max_rot_rps: float = 2.5,
        fallback_dt_s: float = 0.033,
    ):
        self._alpha_good = float(alpha_good)
        self._alpha_bad = float(alpha_bad)
        self._quality_min = float(quality_min)
        self._min_inliers = int(min_inliers)
        self._max_speed_mps = float(max_speed_mps)
        self._max_rot_rps = float(max_rot_rps)
        self._fallback_dt_s = float(fallback_dt_s)
        self._inited = False
        self._dx = 0.0
        self._dy = 0.0
        self._dtheta = 0.0

    def update(self, dx_m: float, dy_m: float, dtheta_rad: float, dt_s: float, quality: float, n_inliers: int):
        dt = float(dt_s)
        if not np.isfinite(dt) or dt <= 0.0:
            dt = float(self._fallback_dt_s)
        dt = float(np.clip(dt, 1e-3, 0.25))

        good = bool(np.isfinite(quality) and quality >= self._quality_min and int(n_inliers) >= self._min_inliers)
        alpha = self._alpha_good if good else self._alpha_bad
        alpha = float(np.clip(alpha, 0.0, 1.0))

        max_trans = float(max(0.0, self._max_speed_mps * dt))
        max_rot = float(max(0.0, self._max_rot_rps * dt))
        rx = float(dx_m) if good else 0.0
        ry = float(dy_m) if good else 0.0
        rt = float(dtheta_rad) if good else 0.0
        if not np.isfinite(rx):
            rx = 0.0
        if not np.isfinite(ry):
            ry = 0.0
        if not np.isfinite(rt):
            rt = 0.0
        if max_trans > 0.0:
            rx = float(np.clip(rx, -max_trans, max_trans))
            ry = float(np.clip(ry, -max_trans, max_trans))
        if max_rot > 0.0:
            rt = float(np.clip(rt, -max_rot, max_rot))

        if not self._inited:
            self._dx, self._dy, self._dtheta = rx, ry, rt
            self._inited = True
        else:
            k = float(alpha)
            self._dx = (1.0 - k) * self._dx + k * rx
            self._dy = (1.0 - k) * self._dy + k * ry
            self._dtheta = (1.0 - k) * self._dtheta + k * rt

        return float(self._dx), float(self._dy), float(self._dtheta)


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


@dataclass
class LightState:
    raw_u8: Optional[int] = None
    voltage_v: Optional[float] = None
    norm_0_1: Optional[float] = None
    last_ok_t: Optional[float] = None
    last_try_t: float = 0.0
    backend: str = "none"
    i2c_addr: Optional[int] = None
    channel: Optional[int] = None
    ch_used: Optional[int] = None
    raw_ch0: Optional[int] = None
    raw_ch1: Optional[int] = None
    raw_ch2: Optional[int] = None
    raw_ch3: Optional[int] = None


class Pcf8591LightReader:
    def __init__(
        self,
        i2c_bus: int = 1,
        i2c_addr: int = 0x48,
        channel: int = 0,
        vref_v: float = 3.3,
        interval_s: float = 0.2,
        auto_channel: bool = True,
    ):
        self._i2c_bus = int(i2c_bus)
        self._i2c_addr = int(i2c_addr)
        self._channel = int(channel)
        self._vref_v = float(vref_v)
        self._interval_s = float(interval_s)
        self._auto_channel = bool(auto_channel)
        self._state = LightState()
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread = None
        self._bus = None
        self._i2c_msg = None
        self._sample_buf = [[], [], [], []]
        self._buf_max = 25
        self._ch_used = int(self._channel)
        self._init_backend()
        with self._lock:
            self._state.channel = int(self._channel)
            self._state.i2c_addr = int(self._i2c_addr)
        if self._bus is not None:
            self._autodetect_addr()
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()

    def _init_backend(self):
        if self._channel < 0 or self._channel > 3:
            self._state.backend = "invalid_channel"
            self._bus = None
            return

        bus = None
        try:
            import smbus2  # type: ignore
            from smbus2 import i2c_msg  # type: ignore

            bus = smbus2.SMBus(self._i2c_bus)
            self._i2c_msg = i2c_msg
            self._state.backend = "smbus2"
        except Exception:
            try:
                import smbus  # type: ignore

                bus = smbus.SMBus(self._i2c_bus)
                self._state.backend = "smbus"
            except Exception:
                self._state.backend = "unavailable"
                bus = None

        self._bus = bus

    def _pcf_control(self, channel: int) -> int:
        ch = int(channel) & 0x03
        return 0x40 | ch

    def _probe_addr(self, addr: int) -> bool:
        if self._bus is None:
            return False
        control = self._pcf_control(self._channel)
        try:
            self._bus.write_byte(int(addr), int(control))
            _ = self._bus.read_byte(int(addr))
            _ = self._bus.read_byte(int(addr))
            return True
        except Exception:
            return False

    def _autodetect_addr(self):
        if self._bus is None:
            return
        candidates = [int(self._i2c_addr)] + [a for a in range(0x48, 0x50) if a != int(self._i2c_addr)]
        for addr in candidates:
            if self._probe_addr(addr):
                self._i2c_addr = int(addr)
                with self._lock:
                    self._state.i2c_addr = int(addr)
                    self._state.last_try_t = time.time()
                return

    def _read_channel(self, channel: int):
        if self._bus is None:
            return None
        addr = int(self._i2c_addr)
        control = self._pcf_control(channel)

        if self._i2c_msg is not None:
            try:
                w = self._i2c_msg.write(addr, [int(control)])
                r = self._i2c_msg.read(addr, 2)
                self._bus.i2c_rdwr(w, r)
                data = list(r)
                if len(data) >= 2:
                    raw = int(data[1]) & 0xFF
                    return raw
            except Exception:
                pass

        try:
            self._bus.write_byte(addr, int(control))
            _ = self._bus.read_byte(addr)
            raw = int(self._bus.read_byte(addr)) & 0xFF
            return raw
        except Exception:
            pass

        try:
            _ = self._bus.read_byte_data(addr, int(control))
            raw = int(self._bus.read_byte_data(addr, int(control))) & 0xFF
            return raw
        except Exception:
            pass

        try:
            self._bus.write_byte(addr, int(control))
            data = self._bus.read_i2c_block_data(addr, int(control), 2)
            if not data or len(data) < 2:
                return None
            raw = int(data[1]) & 0xFF
            return raw
        except Exception:
            return None

    def _push_sample(self, ch: int, raw: int):
        buf = self._sample_buf[int(ch)]
        buf.append(int(raw))
        if len(buf) > self._buf_max:
            del buf[0 : len(buf) - self._buf_max]

    def _range(self, ch: int) -> int:
        buf = self._sample_buf[int(ch)]
        if not buf:
            return 0
        return int(max(buf) - min(buf))

    def _worker(self):
        while not self._stop_evt.is_set():
            now = time.time()
            raws = [self._read_channel(0), self._read_channel(1), self._read_channel(2), self._read_channel(3)]
            with self._lock:
                self._state.last_try_t = now

                for ch in range(4):
                    v = raws[ch]
                    if v is not None:
                        self._push_sample(ch, int(v))

                def _safe_u8(v):
                    return None if v is None else int(v) & 0xFF

                self._state.raw_ch0 = _safe_u8(raws[0])
                self._state.raw_ch1 = _safe_u8(raws[1])
                self._state.raw_ch2 = _safe_u8(raws[2])
                self._state.raw_ch3 = _safe_u8(raws[3])

                if self._auto_channel:
                    ranges = [self._range(0), self._range(1), self._range(2), self._range(3)]
                    best = int(max(range(4), key=lambda i: (ranges[i], -abs(i - self._ch_used))))
                    self._ch_used = best
                else:
                    self._ch_used = int(self._channel)

                self._state.ch_used = int(self._ch_used)
                raw_used = raws[int(self._ch_used)]
                if raw_used is not None:
                    raw_used = int(raw_used) & 0xFF
                    self._state.raw_u8 = int(raw_used)
                    self._state.voltage_v = float((raw_used / 255.0) * self._vref_v)
                    self._state.norm_0_1 = float(raw_used / 255.0)
                    self._state.last_ok_t = now
            self._stop_evt.wait(self._interval_s)

    def update(self, now: float) -> LightState:
        with self._lock:
            return LightState(
                raw_u8=self._state.raw_u8,
                voltage_v=self._state.voltage_v,
                norm_0_1=self._state.norm_0_1,
                last_ok_t=self._state.last_ok_t,
                last_try_t=self._state.last_try_t,
                backend=self._state.backend,
                i2c_addr=self._state.i2c_addr,
                channel=self._state.channel,
                ch_used=self._state.ch_used,
                raw_ch0=self._state.raw_ch0,
                raw_ch1=self._state.raw_ch1,
                raw_ch2=self._state.raw_ch2,
                raw_ch3=self._state.raw_ch3,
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
    ap.add_argument("--odom-smooth-alpha", type=float, default=0.35)
    ap.add_argument("--odom-smooth-alpha-bad", type=float, default=0.05)
    ap.add_argument("--odom-quality-min", type=float, default=0.25)
    ap.add_argument("--odom-min-inliers", type=int, default=12)
    ap.add_argument("--odom-max-speed-mps", type=float, default=0.8)
    ap.add_argument("--odom-max-rot-rps", type=float, default=2.5)
    ap.add_argument("--dht-gpio", type=int, default=4)
    ap.add_argument("--dht-type", type=str, default="DHT11")
    ap.add_argument("--dht-interval-s", type=float, default=2.0)
    ap.add_argument("--light-i2c-bus", type=int, default=1)
    ap.add_argument("--light-i2c-addr", type=lambda s: int(str(s), 0), default=0x48)
    ap.add_argument("--light-channel", type=int, default=0)
    ap.add_argument("--light-vref-v", type=float, default=3.3)
    ap.add_argument("--light-interval-s", type=float, default=0.2)
    ap.add_argument("--no-light-auto-channel", action="store_true")
    ap.add_argument("--no-light-fallback-camera", action="store_true")
    ap.add_argument("--display", action="store_true")
    args = ap.parse_args()

    cap = _open_camera(args.camera_index, args.width, args.height, args.fps)

    sock, addr = _make_udp_sender(args.pc_ip, args.pc_port, broadcast=not args.no_broadcast)

    odom = FlowOdometry()
    pose = Pose2D()
    dht = DhtReader(gpio_pin=args.dht_gpio, sensor_type=args.dht_type, interval_s=args.dht_interval_s)
    light = Pcf8591LightReader(
        i2c_bus=args.light_i2c_bus,
        i2c_addr=args.light_i2c_addr,
        channel=args.light_channel,
        vref_v=args.light_vref_v,
        interval_s=args.light_interval_s,
        auto_channel=not bool(args.no_light_auto_channel),
    )

    seq = 0
    last_scale_t = 0.0
    meters_per_pixel_x = args.fov_width_m / float(args.width)
    meters_per_pixel_y = args.fov_height_m / float(args.height)
    scale_method = "fov"
    scale_conf = 0.2

    t0 = time.time()
    last_frame_t = None
    smoother = OdomSmoother(
        alpha_good=args.odom_smooth_alpha,
        alpha_bad=args.odom_smooth_alpha_bad,
        quality_min=args.odom_quality_min,
        min_inliers=args.odom_min_inliers,
        max_speed_mps=args.odom_max_speed_mps,
        max_rot_rps=args.odom_max_rot_rps,
        fallback_dt_s=1.0 / float(max(1, int(args.fps))),
    )

    while True:
        ok, frame = cap.read()
        if not ok or frame is None:
            time.sleep(0.01)
            continue

        if frame.shape[1] != args.width or frame.shape[0] != args.height:
            frame = cv2.resize(frame, (args.width, args.height), interpolation=cv2.INTER_AREA)

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        now = time.time()
        if last_frame_t is None:
            dt = 0.0
        else:
            dt = float(now - last_frame_t)
        dht_state = dht.update(now)
        light_state = light.update(now)
        use_light_fallback = not bool(args.no_light_fallback_camera)
        if use_light_fallback and light_state.raw_u8 is None:
            mean_u8 = int(np.clip(np.mean(gray), 0, 255))
            light_state.raw_u8 = mean_u8
            light_state.voltage_v = (mean_u8 / 255.0) * float(args.light_vref_v)
            light_state.norm_0_1 = mean_u8 / 255.0
            light_state.backend = "camera_mean"
            light_state.last_ok_t = now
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
            dx_m_raw = -res.dx_pix * meters_per_pixel_x
            dy_m_raw = -res.dy_pix * meters_per_pixel_y
            dtheta_raw = -res.dtheta_rad
            dx_m, dy_m, dtheta = smoother.update(dx_m_raw, dy_m_raw, dtheta_raw, dt, res.quality, res.n_inliers)
            pose.integrate_body_delta(dx_m, dy_m, dtheta)

        t_rel = now - t0
        last_frame_t = now

        payload = {
            "seq": int(seq),
            "epoch_ms": int(now * 1000.0),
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
            "light_raw": light_state.raw_u8,
            "light_v": light_state.voltage_v,
            "light_norm": light_state.norm_0_1,
            "light_backend": light_state.backend,
            "light_age_s": None if light_state.last_ok_t is None else float(now - light_state.last_ok_t),
            "light_i2c_addr": light_state.i2c_addr,
            "light_channel": light_state.channel,
            "light_ch_used": light_state.ch_used,
            "light_raw_ch0": light_state.raw_ch0,
            "light_raw_ch1": light_state.raw_ch1,
            "light_raw_ch2": light_state.raw_ch2,
            "light_raw_ch3": light_state.raw_ch3,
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
            if payload["light_raw"] is None:
                light_info = f"light={payload['light_backend']}"
            else:
                light_info = f"L={payload['light_raw']} ({payload['light_v']:.2f}V)"
            info = f"x={pose.x_m:.3f} y={pose.y_m:.3f} th={pose.theta_rad:.2f} q={payload['quality']:.2f} {scale_method}:{scale_conf:.2f} {dht_info} {light_info}"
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
