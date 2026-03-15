#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
direct_config_v6.py — Kodak Cherish C525 AP-mode configurator (cloud pairing)

Pairs the camera through the LIVE Kodak SmartHome cloud (r1 servers) instead
of a local fake server. Uses a real OAuth token from your Kodak SmartHome
account so the camera registers against the real cloud.

Flow:
  1. Get OAuth token from api-t01-r1.perimetersafe.com using your credentials
  2. Connect to camera AP and send configuration commands
  3. Send real OAuth token via set_reg_token (AES-encrypted)
  4. Camera reboots, joins WiFi, registers with real cloud via DNS redirect (r3->r1)

REQUIRES: pip install requests pycryptodome
"""

from __future__ import annotations
import argparse
import base64
import getpass
import json
import os
import socket
import sys
import time
from typing import Dict, Optional, Tuple
import requests
from requests.adapters import HTTPAdapter
from Crypto.Cipher import AES
from Crypto.Cipher import PKCS1_v1_5 as RSA_PKCS1_v1_5
from Crypto.PublicKey import RSA
import urllib3

urllib3.disable_warnings()

REQ_TIMEOUT = 8.0

# OAuth credentials from Kodak SmartHome APK (PerimeterSafe brand)
OAUTH_CLIENT_ID = "f46a862657578608343b9fd386307995c56191301bbcf5c627716f2998e3fdd6"
OAUTH_CLIENT_SECRET = "4f020e8b0e4edc9e76397fb8f34ff5071d4e2a3f929219158d942b114da7aa08"

# Live r1 API server (ap-southeast-1, maintained by Oricom for AU/NZ)
API_HOST = "api-t01-r1.perimetersafe.com"
API_IP = "52.74.177.202"
OAUTH_URL = f"https://{API_IP}/v1/oauth/token"

# ===================================================================
# OAUTH
# ===================================================================

def get_oauth_token(username: str, password: str) -> str:
    """Get OAuth access token from Kodak SmartHome cloud."""
    print(f"\n{'~'*60}")
    print(f"  OAUTH: Authenticating as {username}")
    print(f"  Server: {OAUTH_URL}")
    print(f"{'~'*60}")

    resp = requests.post(
        OAUTH_URL,
        auth=(OAUTH_CLIENT_ID, OAUTH_CLIENT_SECRET),
        data={
            "grant_type": "password",
            "username": username,
            "password": password,
        },
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Host": API_HOST,
        },
        timeout=15,
        verify=False,
    )

    if resp.status_code != 200:
        print(f"  OAUTH FAILED: HTTP {resp.status_code}")
        print(f"  Response: {resp.text}")
        sys.exit(1)

    data = resp.json()
    token = data.get("access_token")
    if not token:
        print(f"  OAUTH FAILED: No access_token in response")
        print(f"  Response: {json.dumps(data, indent=2)}")
        sys.exit(1)

    token_type = data.get("token_type", "?")
    expires_in = data.get("expires_in", "?")
    print(f"  OK: Got {token_type} token (expires in {expires_in}s)")
    print(f"  Token: {token[:20]}...{token[-10:]}")
    return token

# ===================================================================
# HTTP — talk to camera's AP web server
# ===================================================================

def http_get(ap_ip: str, command: str, params: Optional[Dict[str, str]] = None) -> Tuple[bool, str]:
    """Send a command to the camera's setup HTTP server on port 80."""
    url = f"http://{ap_ip}/?req={command}"
    if params:
        for k, v in params.items():
            url += f"&{k}={requests.utils.quote(str(v), safe='')}"

    print(f"    [URL] {url}")
    try:
        r = requests.get(url, timeout=REQ_TIMEOUT, auth=('', ''))
        txt = (r.text or "").strip()
        print(f"    [RSP] [{r.status_code}] {txt}")
        return r.ok, txt
    except Exception as e:
        print(f"    [ERR] {e}")
        return False, f"EXC:{e}"

# ===================================================================
# CRYPTO
# ===================================================================

def rsa_encrypt_secret_hex(pem_public: str, aes_key_16: bytes) -> str:
    """RSA/ECB/PKCS1Padding encrypt of AES key, output as hex string."""
    pub = RSA.import_key(pem_public)
    enc = RSA_PKCS1_v1_5.new(pub).encrypt(aes_key_16)
    return enc.hex()


def aes_cbc_hex_zero_pad(aes_key: bytes, plaintext_utf8: str) -> str:
    """AES-CBC with 'cinatic_2018' IV + zero-padding (matches Java KodakSecret)."""
    iv = ("cinatic_2018" + "\x00" * 4).encode("latin1")  # 16 bytes
    data = plaintext_utf8.encode("utf-8")
    rem = len(data) % 16
    if rem:
        data += b"\x00" * (16 - rem)
    cipher = AES.new(aes_key, AES.MODE_CBC, iv)
    return cipher.encrypt(data).hex()

# ===================================================================
# WIFI PAYLOAD
# ===================================================================

def build_setup_core(ssid: str, password: str) -> str:
    """Build the set_nwk_info_v2 payload BEFORE AES encryption."""
    ssid_b64 = base64.b64encode(ssid.encode("utf-8")).decode("ascii")
    pass_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    core = (
        "1"
        + "00"
        + "2"     # WPA/WPA2
        + "0"
        + "0"
        + f"{len(ssid_b64):03d}"
        + f"{len(pass_b64):02d}"
        + "00" + "00" + "00" + "0"
        + "00" + "00"
        + ssid_b64
        + pass_b64
    )
    print(f"    [SETUP_CORE] {core}")
    return core

# ===================================================================
# CONFIGURATOR
# ===================================================================

class CherishConfigurator:
    def __init__(self, ap_ip: str, pem_path: str, aes_key_16: bytes):
        self.ap_ip = ap_ip
        with open(pem_path, "r", encoding="utf-8") as f:
            self.public_pem = f.read()
        self.aes_key = aes_key_16
        self.udid = None

    def step(self, label: str, command: str,
             params: Optional[Dict[str, str]] = None,
             accept=None) -> bool:
        if accept is None:
            def accept(t):
                tl = (t or "").lower()
                return ("0" in tl) or ("ok" in tl) or ("success" in tl) or ("done" in tl)

        print(f"\n{'~'*60}")
        print(f"  STEP: {label} (cmd={command})")
        print(f"{'~'*60}")
        ok, txt = http_get(self.ap_ip, command, params)
        self._last_response = txt
        if ok and accept(txt):
            print(f"  OK: {label} -- accepted")
            return True
        print(f"  WARN: {label} -- response not accepted: {txt[:240]}")
        return False

    def run(self, ssid, password, oauth_token, dns_ip, mqtt_port, tz, hz=50):
        # Camera firmware uses r3 domains. DNS sinkhole redirects to live r1 servers.
        api_host = "api-t01-r3.perimetersafe.com"
        mqtt_url = f"mqtt-t01-r3.perimetersafe.com:{mqtt_port}"
        ntp_url = "pool.ntp.org"
        rms_url = "rms-t01-r3.perimetersafe.com"
        stun_url = "stun-t01-r3.perimetersafe.com"
        ana_url = f"mt-t01-r3.perimetersafe.com:9100"

        print("=" * 72)
        print("  KODAK CHERISH C525 -- direct_config v6 (cloud pairing)")
        print("=" * 72)
        print(f"  Camera AP IP : {self.ap_ip}")
        print(f"  Router SSID  : {ssid}")
        print(f"  DNS sink     : {dns_ip}")
        print(f"  MQTT port    : {mqtt_port}")
        print(f"  OAuth token  : {oauth_token[:20]}...{oauth_token[-10:]}")
        print(f"  API host     : {api_host} (DNS redirected to r1)")
        print("=" * 72)

        # -- Info gathering --
        self.step("Get camera info", "get_caminfo", accept=lambda _: True)
        self.step("Get UDID", "get_udid", accept=lambda _: True)
        if hasattr(self, '_last_response') and self._last_response:
            print(f"    [UDID response] {self._last_response}")

        # -- Step 1: url_set (6 params) --
        url_set_params = {
            "api_url": api_host,
            "mqtt_url": mqtt_url,
            "ntp_url": ntp_url,
            "rms_url": rms_url,
            "stun_url": stun_url,
            "ana_url": ana_url,
        }
        if not self.step("Set URLs (url_set)", "url_set", url_set_params):
            print("  WARNING: url_set not accepted, continuing anyway...")

        # -- Step 1b: set_url (5 params, legacy) --
        set_url_params = {
            "api_url": api_host,
            "mqtt_url": mqtt_url,
            "ntp_url": ntp_url,
            "rms_url": rms_url,
            "stun_url": stun_url,
        }
        if not self.step("Set URLs (set_url)", "set_url", set_url_params):
            print("  WARNING: set_url not accepted, continuing anyway...")

        # -- Step 2: set_flicker --
        self.step("Set flicker", "set_flicker", {"value": str(hz)})

        # -- Step 3: dns_config --
        dns_params = {"value": "3", "main": dns_ip, "sub": dns_ip}
        self.step("Set DNS", "dns_config", dns_params, accept=lambda t: True)

        # -- Step 4: set_city_timezone --
        self.step("Set timezone", "set_city_timezone", {"value": tz})

        # -- Step 5: set_sec_type (RSA-encrypted AES key) --
        secret_hex = rsa_encrypt_secret_hex(self.public_pem, self.aes_key)
        print(f"    [RSA secret first 64 hex] {secret_hex[:64]}...")
        if not self.step("Set security type", "set_sec_type", {"value": secret_hex}):
            print("  CRITICAL: set_sec_type failed! Camera may not decrypt WiFi creds.")
            return False

        # -- Step 6: set_reg_token (AES-encrypted OAuth token + timezone) --
        # The REAL OAuth token from Kodak SmartHome cloud
        enc_token = aes_cbc_hex_zero_pad(self.aes_key, oauth_token)
        # Compute timezone raw offset
        tz_raw = "+00.00"
        import datetime as _dt
        try:
            import zoneinfo
            zi = zoneinfo.ZoneInfo(tz)
            raw_offset_sec = zi.utcoffset(_dt.datetime(2026, 1, 1)).total_seconds()
            hrs = int(abs(raw_offset_sec) // 3600)
            mins = int((abs(raw_offset_sec) % 3600) // 60)
            sign = "+" if raw_offset_sec >= 0 else "-"
            tz_raw = f"{sign}{hrs:02d}.{mins:02d}"
        except Exception:
            pass
        print(f"    [REG_TOKEN] oauth_token={oauth_token[:20]}... tz_raw={tz_raw}")
        if not self.step("Set reg token", "set_reg_token",
                         {"value": enc_token, "timezone": tz_raw}):
            print("  WARNING: set_reg_token not accepted, continuing anyway...")

        # -- Step 7: set_nwk_info_v2 (encrypted WiFi credentials) --
        core = build_setup_core(ssid, password)
        enc_hex = aes_cbc_hex_zero_pad(self.aes_key, core)
        print(f"    [ENC] core_len={len(core)} enc_hex_len={len(enc_hex)}")
        if not self.step("Set WiFi (set_nwk_info_v2)", "set_nwk_info_v2", {"setup": enc_hex}):
            print("  CRITICAL: set_nwk_info_v2 failed!")
            return False

        # -- Step 8: restart_system --
        self.step("Restart system", "restart_system", accept=lambda _: True)

        print("\n" + "=" * 72)
        print("  DONE — camera rebooting, will join WiFi and register with cloud.")
        print()
        print("  Make sure dnsserver_v6.py is running to redirect r3 -> r1!")
        print("  The camera will contact the REAL Kodak servers (via r1).")
        print("  Check your Kodak SmartHome app — camera should appear online.")
        print("=" * 72)
        return True


# ===================================================================
# CLI
# ===================================================================

def main():
    p = argparse.ArgumentParser(
        description="Kodak Cherish C525 AP config v6 (cloud pairing via live r1 servers)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
EXAMPLE:
  # First, start the DNS redirector:
  sudo python3 dnsserver_v6.py

  # Then, configure the camera (while connected to its AP):
  python3 direct_config_v6.py \\
    --ssid "MyWiFi" --password "MyPass123" \\
    --dns-ip 192.168.1.100 \\
    --email "you@example.com" \\
    --account-password "YourKodakPassword"
""")
    p.add_argument("--ap-ip", default="192.168.222.1",
                    help="Camera AP IP (default: 192.168.222.1)")
    p.add_argument("--ssid", required=True, help="Your router WiFi SSID")
    p.add_argument("--password", required=True, help="Your router WiFi password")
    p.add_argument("--dns-ip", required=True,
                    help="IP of machine running dnsserver_v6.py")
    p.add_argument("--email", required=True,
                    help="Kodak SmartHome account email")
    p.add_argument("--account-password",
                    help="Kodak SmartHome account password (prompted if not given)")
    p.add_argument("--oauth-token",
                    help="Skip OAuth login, use this token directly")
    p.add_argument("--mqtt-port", type=int, default=8894)
    p.add_argument("--timezone", default="Europe/London")
    p.add_argument("--public-key", default="public.pem",
                    help="Path to RSA public key PEM")
    p.add_argument("--hertz", type=int, default=50)
    args = p.parse_args()

    # Get OAuth token (requires internet — do this BEFORE connecting to camera AP)
    if args.oauth_token:
        oauth_token = args.oauth_token
        print(f"  Using provided OAuth token: {oauth_token[:20]}...")
    else:
        acct_pass = args.account_password or getpass.getpass("Kodak SmartHome password: ")
        oauth_token = get_oauth_token(args.email, acct_pass)

    # Generate random AES session key for set_sec_type
    aes_key_16 = os.urandom(16)

    print()
    print("=" * 65)
    print(f"  AES session key: {aes_key_16.hex()}")
    print(f"  OAuth token:     {oauth_token[:20]}...{oauth_token[-10:]}")
    print("=" * 65)
    print()
    print("  >>> Now connect to the camera's WiFi AP (KODAKCam-C...) <<<")
    print()
    input("  Press ENTER when connected to camera AP...")
    print()

    # Find public key
    pem_path = args.public_key
    if not os.path.exists(pem_path):
        pem_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public.pem")
    if not os.path.exists(pem_path):
        print(f"Public key not found: {args.public_key}")
        sys.exit(2)

    cfg = CherishConfigurator(args.ap_ip, pem_path, aes_key_16)
    ok = cfg.run(
        args.ssid, args.password, oauth_token,
        args.dns_ip, args.mqtt_port, args.timezone, args.hertz,
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
