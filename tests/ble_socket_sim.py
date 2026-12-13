# -*- coding: utf-8 -*-
"""Development aid: exposes the BLE bridge protocol over TCP instead of BLE.

Each packet travels as [2-byte big-endian length][packet bytes]. Lets the
mobile app's protocol client be tested against the real bridge session and a
running SIP without Bluetooth hardware:

    python3 tests/ble_socket_sim.py --sip-port 8080 --listen 9999 --pin 123456
"""
import argparse
import os
import socket
import struct
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins"))
import _ble_bridge as bb  # noqa: E402


def serve(conn, args):
    lock = threading.Lock()

    def send_packet(p):
        with lock:
            conn.sendall(struct.pack(">H", len(p)) + p)

    session = bb.BridgeSession(send_packet, bb.http_forwarder(args.sip_port),
                               lambda: args.pin, lambda: {"id": args.id, "name": "Sim"},
                               chunk_size=args.chunk)
    buf = b""
    while True:
        data = conn.recv(4096)
        if not data:
            return
        buf += data
        while len(buf) >= 2:
            n = struct.unpack(">H", buf[:2])[0]
            if len(buf) < 2 + n:
                break
            session.on_packet(buf[2:2 + n])
            buf = buf[2 + n:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sip-port", type=int, default=80)
    ap.add_argument("--listen", type=int, default=9999)
    ap.add_argument("--pin", default="123456")
    ap.add_argument("--id", default="sim001")
    ap.add_argument("--chunk", type=int, default=180)
    args = ap.parse_args()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.listen))
    srv.listen(4)
    print("BLE simulator on 127.0.0.1:%d -> SIP :%d" % (args.listen, args.sip_port), flush=True)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=serve, args=(conn, args), daemon=True).start()


if __name__ == "__main__":
    main()
