import argparse
import json
import socket
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", type=str, default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--seconds", type=float, default=5.0)
    args = ap.parse_args()

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((args.bind, int(args.port)))
    s.settimeout(0.5)

    end_t = time.time() + float(args.seconds)
    last = None
    while time.time() < end_t:
        try:
            data, addr = s.recvfrom(65535)
        except socket.timeout:
            continue
        for line in data.splitlines():
            try:
                msg = json.loads(line.decode("utf-8", errors="ignore"))
            except Exception:
                continue
            last = (addr, msg)

    if last is None:
        raise SystemExit("no pose received")

    addr, msg = last
    print("from", addr)
    print(json.dumps(msg, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

