#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dnsserver_v6.py — DNS server for Kodak Cherish C525 cloud pairing

Acts as the network's DNS server (router points all clients here).
Overrides 3 dead perimetersafe.com r3 domains to live r1 IPs.
Forwards everything else to a real upstream DNS (default: 8.8.8.8).

Only 3 domains are broken and need overriding:
  api-t01-r3.perimetersafe.com   (EU ELB dead) -> r1 API IP
  mqtt-t01-r3.perimetersafe.com  (EU ELB dead) -> r1 MQTT IP
  uapi-t01-r3.perimetersafe.com  (EU ELB dead) -> r1 API IP

REQUIRES: sudo (port 53)
RUN AS:   sudo python3 dnsserver_v6.py
"""

import argparse
import os
import socket
import struct
import sys
import threading
import time
from datetime import datetime

LOG_FILE = "dns_queries.log"

# Override dead r3 domains -> laptop IP (proxy_v1.py forwards to real cloud)
# Set by --ip argument at startup
DNS_OVERRIDES = {}

QTYPE_NAMES = {1: "A", 28: "AAAA", 255: "ANY", 5: "CNAME", 15: "MX", 6: "SOA", 12: "PTR"}

# Upstream DNS for forwarding (avoid recursion since router points to us)
UPSTREAM_DNS = "8.8.8.8"
UPSTREAM_PORT = 53
UPSTREAM_TIMEOUT = 3


def now():
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def log(msg):
    line = f"[{now()}] {msg}"
    print(line)
    sys.stdout.flush()
    try:
        with open(LOG_FILE, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def parse_query(data):
    """Parse DNS query: extract domain, end position, query type."""
    i, labels = 12, []
    while i < len(data) and data[i] != 0:
        ln = data[i]
        labels.append(data[i + 1:i + 1 + ln].decode("utf-8", errors="ignore"))
        i += 1 + ln
    q_end = i + 5  # null byte + QTYPE(2) + QCLASS(2)
    qtype = struct.unpack(">H", data[i + 1:i + 3])[0] if i + 3 <= len(data) else 1
    return ".".join(labels).lower(), q_end, qtype


def build_A_response(query, q_end, ip):
    """Build a DNS A record response."""
    resp = query[:2] + b"\x81\x80" + b"\x00\x01\x00\x01\x00\x00\x00\x00"
    resp += query[12:q_end]
    resp += b"\xc0\x0c" + b"\x00\x01\x00\x01" + struct.pack(">I", 60)
    resp += b"\x00\x04" + socket.inet_aton(ip)
    return resp


def forward_to_upstream(data, upstream_ip, upstream_port):
    """Forward DNS query to upstream and return response."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(UPSTREAM_TIMEOUT)
    try:
        sock.sendto(data, (upstream_ip, upstream_port))
        resp, _ = sock.recvfrom(4096)
        return resp
    except Exception:
        return None
    finally:
        sock.close()


class DNSServer:
    def __init__(self, port=53, upstream=UPSTREAM_DNS):
        self.port = port
        self.upstream = upstream
        self.total = 0
        self.overrides = 0

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", self.port))

        print("=" * 60)
        print(f"  DNS SERVER v6 on :{self.port}")
        print(f"  Upstream: {self.upstream}")
        print(f"  Log: {os.path.abspath(LOG_FILE)}")
        print("=" * 60)
        print()
        print("  Overrides (dead r3 -> laptop proxy):")
        for domain, ip in DNS_OVERRIDES.items():
            print(f"    {domain} -> {ip}")
        print()
        print("  All other queries forwarded to upstream.")
        print()
        sys.stdout.flush()

        while True:
            data, addr = sock.recvfrom(512)
            threading.Thread(target=self._handle, args=(sock, data, addr), daemon=True).start()

    def _handle(self, sock, data, addr):
        try:
            self.total += 1
            domain, q_end, qtype = parse_query(data)
            qt_name = QTYPE_NAMES.get(qtype, str(qtype))

            # Check if this domain needs overriding
            if domain in DNS_OVERRIDES and qtype in (1, 255):
                target_ip = DNS_OVERRIDES[domain]
                self.overrides += 1
                log(f"OVERRIDE {domain} ({qt_name}) -> {target_ip}  (#{self.overrides}/{self.total})")
                resp = build_A_response(data, q_end, target_ip)
            else:
                # Forward to upstream DNS
                resp = forward_to_upstream(data, self.upstream, UPSTREAM_PORT)
                if resp:
                    log(f"FORWARD {domain} ({qt_name}) -> upstream")
                else:
                    log(f"FORWARD {domain} ({qt_name}) -> upstream TIMEOUT")
                    return  # drop the query if upstream fails

            sock.sendto(resp, addr)
        except Exception as e:
            log(f"ERROR: {e}")


def main():
    p = argparse.ArgumentParser(
        description="Kodak DNS server v6 — overrides dead r3 domains, forwards everything else",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Points dead Kodak r3 domains to your laptop (where proxy_v1.py runs).
Forwards everything else to upstream (8.8.8.8 by default).

  sudo python3 dnsserver_v6.py --ip 192.168.1.100
""")
    p.add_argument("--ip", required=True,
                    help="Your laptop's LAN IP (where proxy_v1.py runs)")
    p.add_argument("--port", type=int, default=53)
    p.add_argument("--upstream", default=UPSTREAM_DNS,
                    help=f"Upstream DNS server (default: {UPSTREAM_DNS})")
    args = p.parse_args()

    # Set overrides to point at laptop
    DNS_OVERRIDES["api-t01-r3.perimetersafe.com"] = args.ip
    DNS_OVERRIDES["mqtt-t01-r3.perimetersafe.com"] = args.ip
    DNS_OVERRIDES["uapi-t01-r3.perimetersafe.com"] = args.ip
    DNS_OVERRIDES["mt-t01-r3.perimetersafe.com"] = args.ip
    DNS_OVERRIDES["rms-t01-r3.perimetersafe.com"] = args.ip
    DNS_OVERRIDES["stun-t01-r3.perimetersafe.com"] = args.ip

    if os.geteuid() != 0 and args.port == 53:
        print("ERROR: Port 53 requires sudo. Run with: sudo python3 dnsserver_v6.py --ip ...")
        sys.exit(1)

    DNSServer(args.port, args.upstream).start()


if __name__ == "__main__":
    main()
