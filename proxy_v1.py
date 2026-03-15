#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
proxy_v1.py — HTTPS reverse proxy for Kodak Cherish C525 cloud pairing

Sits on the laptop, terminates the camera's TLS connection (self-signed cert,
TLSv1.0 compatible), and forwards requests to the live r1 Kodak servers.

The camera can only reach the laptop on the LAN. This proxy bridges that
to the real cloud servers over the internet.

Proxied services:
  - api-t01-r3.perimetersafe.com:443  -> api-t01-r1 (52.74.177.202)
  - mqtt-t01-r3.perimetersafe.com:8894 -> mqtt-t01-r1 (52.220.235.253)

Use with dnsserver_v6.py pointing all r3 domains to the laptop IP.

REQUIRES: pip install requests
RUN AS:   sudo python3 proxy_v1.py
"""

import argparse
import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime

import requests
import urllib3

urllib3.disable_warnings()

# ===================================================================
# CONFIG
# ===================================================================

# r1 backend servers (live, ap-southeast-1)
BACKENDS = {
    "api": ("api-t01-r1.perimetersafe.com", "52.74.177.202"),
    "mqtt": ("mqtt-t01-r1.perimetersafe.com", "52.220.235.253"),
}

LISTEN_PORT = 443
CERT_DIR = "/tmp/cherish_certs"
CERT_FILE = os.path.join(CERT_DIR, "server.crt")
KEY_FILE = os.path.join(CERT_DIR, "server.key")

LOG_FILE = "proxy_requests.log"

# ===================================================================
# LOGGING
# ===================================================================

LOG_FORMAT = "%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s"
LOG_DATEFMT = "%H:%M:%S"

logging.basicConfig(level=logging.DEBUG, format=LOG_FORMAT, datefmt=LOG_DATEFMT)
log = logging.getLogger("proxy")

_fh = logging.FileHandler(LOG_FILE, mode="a", encoding="utf-8")
_fh.setLevel(logging.DEBUG)
_fh.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATEFMT))
log.addHandler(_fh)

# ===================================================================
# TLS CERT
# ===================================================================

def ensure_self_signed_cert(my_ip):
    os.makedirs(CERT_DIR, exist_ok=True)
    if os.path.exists(CERT_FILE) and os.path.exists(KEY_FILE):
        log.info("TLS cert exists at %s", CERT_DIR)
        return
    log.info("Generating self-signed TLS certificate...")
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048",
        "-keyout", KEY_FILE, "-out", CERT_FILE,
        "-days", "365", "-nodes",
        "-subj", "/CN=api-t01-r3.perimetersafe.com",
        "-addext", f"subjectAltName=DNS:*.perimetersafe.com,DNS:*.lucyconnect.com,IP:{my_ip}",
    ], check=True, capture_output=True)
    log.info("TLS cert generated")

# ===================================================================
# HTTP PARSING (minimal, handles camera's simple requests)
# ===================================================================

def read_http_request(conn):
    """Read a full HTTP request from a socket. Returns (method, path, headers, body)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            return None, None, {}, b""
        buf += chunk

    header_end = buf.index(b"\r\n\r\n")
    header_block = buf[:header_end].decode("latin-1")
    body = buf[header_end + 4:]

    lines = header_block.split("\r\n")
    request_line = lines[0]
    parts = request_line.split(" ", 2)
    if len(parts) < 2:
        return None, None, {}, b""
    method, path = parts[0], parts[1]

    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    # Read remaining body if Content-Length specified
    content_length = int(headers.get("content-length", 0))
    while len(body) < content_length:
        chunk = conn.recv(4096)
        if not chunk:
            break
        body += chunk

    return method, path, headers, body[:content_length]

# ===================================================================
# PROXY HANDLER
# ===================================================================

request_counter = 0

def handle_connection(conn, addr):
    """Handle one TLS connection from the camera."""
    global request_counter
    request_counter += 1
    req_id = request_counter

    try:
        method, path, headers, body = read_http_request(conn)
        if not method:
            log.warning("[#%d] Empty request from %s", req_id, addr[0])
            conn.close()
            return

        log.info("=" * 60)
        log.info("[#%d] %s %s from %s", req_id, method, path, addr[0])
        for k, v in headers.items():
            log.info("[#%d]   %s: %s", req_id, k, v)
        if body:
            log.info("[#%d]   Body (%d bytes): %s", req_id, len(body), body[:500])

        # Forward to real r1 server
        backend_host, backend_ip = BACKENDS["api"]
        url = f"https://{backend_ip}{path}"

        # Build headers for upstream, replacing Host
        upstream_headers = {}
        for k, v in headers.items():
            if k in ("host",):
                continue
            upstream_headers[k] = v
        upstream_headers["Host"] = backend_host

        log.info("[#%d] -> Forwarding to %s (%s)", req_id, backend_host, backend_ip)

        try:
            resp = requests.request(
                method=method,
                url=url,
                headers=upstream_headers,
                data=body if body else None,
                timeout=15,
                verify=False,
                allow_redirects=False,
            )

            log.info("[#%d] <- Response: HTTP %d (%d bytes)", req_id, resp.status_code, len(resp.content))
            log.info("[#%d] <- Body: %s", req_id, resp.content[:500])

            # Build HTTP response for camera
            status_line = f"HTTP/1.1 {resp.status_code} {resp.reason}\r\n"
            resp_headers = ""
            for k, v in resp.headers.items():
                # Skip hop-by-hop headers
                if k.lower() in ("transfer-encoding", "connection", "keep-alive"):
                    continue
                resp_headers += f"{k}: {v}\r\n"
            resp_headers += f"Content-Length: {len(resp.content)}\r\n"
            resp_headers += "Connection: close\r\n"

            response = status_line.encode() + resp_headers.encode() + b"\r\n" + resp.content
            conn.sendall(response)

        except Exception as e:
            log.error("[#%d] Upstream error: %s", req_id, e)
            error_body = b'{"status":"502","msg":"Proxy upstream error"}'
            hdr = (
                f"HTTP/1.1 502 Bad Gateway\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(error_body)}\r\n"
                f"Connection: close\r\n"
                f"\r\n"
            )
            response = hdr.encode() + error_body
            conn.sendall(response)

    except Exception as e:
        log.error("[#%d] Handler error: %s", req_id, e)
    finally:
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        conn.close()

# ===================================================================
# MAIN
# ===================================================================

def main():
    p = argparse.ArgumentParser(
        description="HTTPS reverse proxy for Kodak C525 cloud pairing",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Run alongside dnsserver_v6.py (which points r3 domains to your laptop):

  # Terminal 1: DNS server (points camera to laptop)
  sudo python3 dnsserver_v6.py

  # Terminal 2: HTTPS proxy (forwards camera requests to real cloud)
  sudo python3 proxy_v1.py --ip 192.168.1.100

  # Terminal 3: Configure camera
  python3 direct_config_v6.py --ssid ... --password ... \\
    --dns-ip 192.168.1.100 --email unused \\
    --oauth-token "YOUR_ACCESS_TOKEN"
""")
    p.add_argument("--ip", required=True, help="Your laptop's LAN IP")
    p.add_argument("--port", type=int, default=443)
    args = p.parse_args()

    if os.geteuid() != 0 and args.port < 1024:
        print("ERROR: Port 443 requires sudo.")
        sys.exit(1)

    ensure_self_signed_cert(args.ip)

    # Create TLS context (camera uses TLSv1.0, no cert validation)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT_FILE, KEY_FILE)
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1
    except AttributeError:
        ctx.options &= ~ssl.OP_NO_TLSv1
        ctx.options &= ~ssl.OP_NO_TLSv1_1

    # Listen
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", args.port))
    sock.listen(10)

    print("=" * 60)
    print(f"  HTTPS PROXY on :{args.port}")
    print(f"  Backend: {BACKENDS['api'][0]} ({BACKENDS['api'][1]})")
    print(f"  Log: {os.path.abspath(LOG_FILE)}")
    print("=" * 60)
    print()
    print("  Camera -> laptop (TLS) -> real cloud (HTTPS)")
    print()
    sys.stdout.flush()

    while True:
        try:
            raw_conn, addr = sock.accept()
            log.info("Connection from %s:%d", addr[0], addr[1])
            try:
                tls_conn = ctx.wrap_socket(raw_conn, server_side=True)
                threading.Thread(
                    target=handle_connection,
                    args=(tls_conn, addr),
                    daemon=True,
                ).start()
            except ssl.SSLError as e:
                log.warning("TLS handshake failed from %s: %s", addr[0], e)
                raw_conn.close()
        except Exception as e:
            log.error("Accept error: %s", e)


if __name__ == "__main__":
    main()
