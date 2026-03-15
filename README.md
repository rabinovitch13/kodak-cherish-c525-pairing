# How to Pair a Kodak Cherish C525 Without the Official App

The official Kodak Smart Home / Lucy Connect cloud servers (EU region) are dead.
This guide uses a laptop as a proxy to bridge the camera to the still-alive
Asia-Pacific servers (maintained by Oricom for AU/NZ customers).

## What You Need

- A **Kodak Cherish C525** camera
- A **laptop** (macOS or Linux) on the same WiFi network as the camera will join
- The laptop must have **Python 3.10+** and these packages:
  ```
  pip install requests pycryptodome
  ```
- The **RSA public key** file `public.pem` (included in this project)
- Your **home WiFi SSID and password**
- A **Kodak Smart Home account** (created in Step 1 below)

## Overview

The pairing process has two phases:

1. **AP mode** (Phase 1): The camera broadcasts its own WiFi AP. You connect to it
   and send configuration commands (WiFi credentials, server URLs, OAuth token).

2. **Cloud registration** (Phase 2): The camera reboots, joins your home WiFi, and
   contacts the Kodak cloud to register. Since the EU servers are dead, a DNS server
   on your laptop redirects the camera to your laptop, and an HTTPS proxy forwards
   the requests to the live Asia-Pacific servers.

```
Camera --WiFi--> Router --DNS--> Laptop (dnsserver_v6.py)
Camera --HTTPS--> Laptop (proxy_v1.py) --HTTPS--> Real Kodak Cloud (ap-southeast-1)
```

---

## Step 1: Create a Kodak Smart Home Account

If you already have a working account, skip to Step 2.

Run this command (replace the email and password with your own):

```bash
curl -sk "https://52.74.177.202/v1/users/account" \
  -H "Host: api-t01-r1.perimetersafe.com" \
  -H "Content-Type: application/json" \
  -X POST \
  -d '{
    "user_name": "your-username",
    "email": "you@example.com",
    "password": "YourPassword123!",
    "confirm_password": "YourPassword123!",
    "tandc_id": "4"
  }'
```

On success, the response includes an `access_token`. **Save this token** — you will
need it in Step 4. Example response:

```json
{
  "status": 200,
  "msg": "Account registration is successful. Please activate your account within 30 days",
  "data": {
    "user_name": "your-username",
    "access_token": "abcdef1234567890abcdef1234567890",
    "refresh_token": "..."
  }
}
```

> **Note:** The username must be 6-30 characters, using only letters, digits, and `-.@_`.
> The account expires after 30 days if you don't verify the email (check your inbox).

If you already have an account but forgot the password, you can get a fresh token
by logging in:

```bash
curl -sk "https://52.74.177.202/v1/oauth/token" \
  -H "Host: api-t01-r1.perimetersafe.com" \
  -u "f46a862657578608343b9fd386307995c56191301bbcf5c627716f2998e3fdd6:4f020e8b0e4edc9e76397fb8f34ff5071d4e2a3f929219158d942b114da7aa08" \
  -d "grant_type=password&username=you@example.com&password=YourPassword123!"
```

---

## Step 2: Start the DNS Server

The DNS server runs on your laptop and intercepts the camera's DNS queries. It
redirects the dead Kodak EU domains to your laptop's IP address, and forwards
all other queries (NTP, etc.) to Google DNS.

Open a terminal and run:

```bash
sudo python3 dnsserver_v6.py --ip YOUR_LAPTOP_IP
```

For example:
```bash
sudo python3 dnsserver_v6.py --ip 192.168.1.100
```

Leave this running. You should see:

```
============================================================
  DNS SERVER v6 on :53
  Upstream: 8.8.8.8
============================================================

  Overrides (dead r3 -> laptop proxy):
    api-t01-r3.perimetersafe.com -> 192.168.1.100
    mqtt-t01-r3.perimetersafe.com -> 192.168.1.100
    ...
```

**Important:** Configure your home router's DNS server to point to your laptop's IP.
This ensures the camera uses your DNS server after it joins the home WiFi.

---

## Step 3: Start the HTTPS Proxy

The proxy runs on your laptop port 443. It accepts the camera's HTTPS connections
(using a self-signed certificate) and forwards them to the real Kodak cloud servers
in Asia-Pacific.

Open a second terminal and run:

```bash
sudo python3 proxy_v1.py --ip YOUR_LAPTOP_IP
```

For example:
```bash
sudo python3 proxy_v1.py --ip 192.168.1.100
```

Leave this running. You should see:

```
============================================================
  HTTPS PROXY on :443
  Backend: api-t01-r1.perimetersafe.com (52.74.177.202)
============================================================

  Camera -> laptop (TLS) -> real cloud (HTTPS)
```

> On the first run, it generates a self-signed TLS certificate in `/tmp/cherish_certs/`.
> The camera does not validate certificates, so this is fine.

---

## Step 4: Configure the Camera

This step sends WiFi credentials and the OAuth token to the camera while it is in
AP (pairing) mode.

### 4a. Put the camera in pairing mode

Hold the **Pair** button on the camera for 3 seconds. The camera will announce
"Start Pairing Mode" and the LED will blink blue/red. The camera creates a WiFi
network named `KODAKCam-CXXXXXXXXX`.

### 4b. Run the configurator (while on home WiFi)

Open a third terminal and run — **while still connected to your home WiFi**:

```bash
python3 direct_config_v6.py \
  --ssid "YOUR_WIFI_SSID" \
  --password "YOUR_WIFI_PASSWORD" \
  --dns-ip YOUR_LAPTOP_IP \
  --email unused \
  --oauth-token "YOUR_ACCESS_TOKEN_FROM_STEP_1"
```

For example:
```bash
python3 direct_config_v6.py \
  --ssid "MyHomeWiFi" \
  --password "MyWiFiPass" \
  --dns-ip 192.168.1.100 \
  --email unused \
  --oauth-token "abcdef1234567890abcdef1234567890"
```

The script will display the token and then prompt:

```
  >>> Now connect to the camera's WiFi AP (KODAKCam-C...) <<<

  Press ENTER when connected to camera AP...
```

### 4c. Connect to the camera's AP

On your laptop, switch WiFi to the camera's network (`KODAKCam-CXXXXXXXXX`).
There is no password. Once connected, press **Enter** in the terminal.

The script will send the configuration commands to the camera:

```
  STEP: Get camera info
  STEP: Set URLs (url_set)
  STEP: Set security type (set_sec_type)
  STEP: Set reg token (set_reg_token)
  STEP: Set WiFi (set_nwk_info_v2)
  STEP: Restart system
```

### 4d. Switch back to home WiFi

After the script finishes, **immediately switch your laptop back to your home WiFi**.
The camera will reboot (takes about 60 seconds) and then connect to your home WiFi.

---

## Step 5: Watch the Pairing Complete

After the camera reboots and joins your WiFi, watch the proxy and DNS server logs:

- **DNS server** will show the camera resolving `api-t01-r3.perimetersafe.com`
  to your laptop IP.
- **HTTPS proxy** will show the camera's registration requests being forwarded
  to the real cloud and the cloud's responses.

The camera will make several requests:
1. `POST /v2/devices/{device_id}/register` — registers with the cloud
2. `GET /v1/devices/{device_id}/dst` — fetches daylight saving time data
3. Analytics/telemetry requests

When pairing succeeds, the camera LED will turn solid blue and the camera will
announce "Setup Completed".

---

## Step 6: Clean Up

Once pairing is complete:

1. Stop the DNS server and HTTPS proxy (Ctrl+C in each terminal).
2. **Restore your router's DNS** settings to automatic or your preferred DNS server.
3. The camera is now registered with the Kodak cloud and will work normally.

---

## Troubleshooting

### Camera says "Pairing Failed" or LED stays red

- Check that all three scripts are running (DNS, proxy, direct_config).
- Check that your router's DNS points to your laptop's IP.
- Check the proxy log (`proxy_requests.log`) — if there are no entries, the camera
  isn't reaching your laptop. Verify the DNS server log shows the camera's queries.
- Make sure your laptop is back on home WiFi before the camera finishes rebooting.

### OAuth token issues

- Tokens may expire. Create a fresh one by re-running the account creation or
  login curl command from Step 1.
- The 5-attempt lockout on login lasts 30 minutes. Wait it out if you hit it.

### DNS server won't start

- Port 53 requires `sudo`.
- On macOS, disable any existing DNS services: `sudo launchctl unload -w /System/Library/LaunchDaemons/com.apple.mDNSResponder.plist`
  (re-enable after pairing with `sudo launchctl load -w ...`).

### Proxy shows "TLS handshake failed"

- Delete `/tmp/cherish_certs/` and restart the proxy to regenerate the certificate.
- The camera uses TLSv1.0 — make sure your Python/OpenSSL build supports it.

---

## File Reference

| File | Purpose |
|------|---------|
| `direct_config_v6.py` | AP-mode configurator — sends WiFi + OAuth token to camera |
| `dnsserver_v6.py` | DNS server — redirects dead r3 domains to laptop |
| `proxy_v1.py` | HTTPS reverse proxy — forwards camera requests to real cloud |
| `public.pem` | RSA public key for AES key exchange with camera |

---

## How It Works (Technical)

The Kodak Cherish C525 camera firmware contacts `api-t01-r3.perimetersafe.com`
(EU region) for cloud registration. These EU servers (AWS ELBs in eu-central-1)
have been decommissioned. However, the identical API servers in the Asia-Pacific
region (`api-t01-r1.perimetersafe.com`, AWS ap-southeast-1) are still operational,
maintained by Oricom Holdings for Australian and New Zealand customers.

The camera cannot be pointed directly at the r1 servers because it cannot route
to external IPs without a working gateway (it only resolves DNS and connects to
the returned IP). The proxy solution works because:

1. The DNS server tells the camera that `api-t01-r3.perimetersafe.com` is at
   the laptop's LAN IP — which the camera can reach directly.
2. The HTTPS proxy on the laptop terminates the camera's TLS connection (the camera
   does not validate certificates) and forwards the HTTP request to the real r1
   server over the internet.
3. The real cloud server processes the registration (including the `secret_key`
   challenge that requires a factory AES key burned into the firmware) and returns
   a valid response.
4. The proxy relays the response back to the camera, completing registration.

The OAuth access token (obtained from the same r1 server) is sent to the camera
during AP-mode configuration via the `set_reg_token` command, AES-encrypted with
a session key exchanged via RSA.
