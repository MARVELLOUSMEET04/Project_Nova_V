# Remote Phone Access Guide

NOVA connects your mobile device and Windows PC over encrypted, token-authenticated HTTPS. Choose the setup that matches where you are using NOVA.

## 1. Home Wi-Fi (Local LAN TLS)

1. Generate and configure local TLS certificates (PowerShell 7):
   ```powershell
   pwsh -File scripts/setup_phone_tls.ps1
   ```
2. Install `.certs/phone-root.cer` on your Android/Pixel phone as a CA certificate (**Settings → Security & privacy → More security & privacy → Encryption & credentials → Install a certificate → CA certificate**).
3. Launch either:
   - **Built-in Phone Companion PWA:** run `.\.venv\Scripts\python.exe main.py` and enter `/server start`, then open `https://<PC-WI-FI-IP>:8765` on your phone and install it to your Home screen.
   - **React Q&A Workbench:** run in two terminals:
     ```powershell
     $env:NOVA_API_HOST = "0.0.0.0"
     .\.venv\Scripts\python.exe scripts\run_api.py
     ```
     ```powershell
     npm --prefix web run dev
     ```
     Open `http://<PC-WI-FI-IP>:5173` on your phone, set the Backend URL in Settings to `https://<PC-WI-FI-IP>:8000`, and enter `NOVA_REMOTE_TOKEN` from `.env`.

## 2. Anywhere Access (Mobile Data / Outside Home Wi-Fi)

To control your desktop and share files from anywhere **without** exposing your PC to the public internet:

1. Install **Tailscale** on both your Windows PC (`winget install --id Tailscale.Tailscale -e`) and your phone (Google Play / App Store), then sign into the same Tailscale account on both devices.
2. In the **NOVA Desktop App**, click **Connect Phone** — NOVA automatically detects your Tailscale IPv4 (`100.x.x.x`), includes it inside the local TLS certificate (`certs/nova-cert.pem`), and enables the **Tailscale (Anywhere)** QR toggle right alongside the **Wi-Fi (Local)** QR code.
3. Scan the **Tailscale (Anywhere)** QR code on your phone while signed into Tailscale; on first visit over HTTPS tap **Advanced → Proceed** once. All streaming replies, live camera vision, voice commands, file bridge transfers, push reminder alerts, and desktop project launches work seamlessly over mobile data.
