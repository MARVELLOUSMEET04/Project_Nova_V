# Project NOVA

NOVA is a local-first personal assistant prototype. It uses Ollama for general
chat and Python skills for date, time, and basic arithmetic. It also supports
explicitly saved local memories and notes. Conversation context lasts only while
the terminal app is running.

## Requirements

- Python 3.11 or newer
- [Ollama](https://ollama.com/download)
- A model installed in Ollama (the default is `qwen2.5:3b`)
- A Gemini API key for cloud fallback

## Setup on Windows

Open PowerShell in this project folder and run:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull qwen2.5:3b
```

The project reads provider settings from `.env`. Copy `.env.example` to `.env`
for a fresh setup, then add your Gemini key to `GEMINI_API_KEY`. Keep `.env`
private; Git ignores it.

If PowerShell blocks virtual environment activation, use the environment's
Python directly instead:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Start the Ollama app or service, then launch NOVA:

```powershell
.\.venv\Scripts\python.exe main.py
```

## Desktop App & Phone QR Connect (No Terminal Required)

Build the standalone Windows desktop app (`dist\NOVA\NOVA.exe`) and create/update Desktop, Start Menu, and Windows Startup shortcuts:

```powershell
.\scripts\build_exe.ps1
```

Or run `.\scripts\install_desktop_app.ps1` for the `.venv` + `.pyw` launcher setup.

After setup:
- **Native Windows App:** Double-click **NOVA** on your Desktop or system tray icon to launch the standalone WebView2 desktop app (`dist\NOVA\NOVA.exe` running locally at `http://127.0.0.1:8000` with zero-click `#pair=` authentication, minimizing cleanly to your Windows system tray when closed). Windows Startup runs `NOVA.exe --tray` silently in the background. (`nova_app.pyw --classic` remains available for the fallback Tk panel.)
- **Phone Connect (QR Auto-Pairing):** Click **Connect Phone (QR)** in the NOVA sidebar to start the dedicated LAN HTTPS listener (`https://<your-pc-ip>:8443`, self-signed TLS cert auto-created in `certs/`) and display a single-use QR code (`#phone_pair=`). Scan it on your phone (Pixel/Android/iOS) to open NOVA and pair automatically without pasting URLs or tokens. From your phone you can also search/open/read extension-free laptop files or trigger YouTube and local video playback on your PC.

## Chat commands

To open the Windows chat window, run `\.venv\Scripts\python.exe desktop.py` from the project folder. The terminal interface remains available with `\.venv\Scripts\python.exe main.py`.

- Ask for the current time, for example `What time is it?`.
- Ask for today's date, for example `What's today's date?`.
- Enter arithmetic, for example `Calculate 18 * (4 + 2)`.
- Open an approved desktop app with `open calculator`, `open notepad`, or `open file explorer`.
- Open a website in the PC browser with `open website example.com`.
- Open the NOVA workspace with `open project folder`.
- Open the NOVA workspace in VS Code with `open my NOVA project in VS Code`, or launch any detected/saved workspace project with `start working on <project> on my desktop` and list projects with `list projects` / `save project <name> at <path>`.
- Share approved files from your laptop to your phone with `share file <name> to my phone`, list queued shares with `/shares`, or upload files from your phone to `Downloads/NOVA_Inbox` via the Web UI / Phone Companion.
- Create, append, replace text, or organize folders with diff previews and automatic `.bak` backups using `/file create <path>: <content>`, `/file append <path>: <content>`, `/file replace <path> | <old> => <new>`, `/file organize <folder>`, then confirm with `/file apply` or `/file cancel`.
- Control Windows volume, screen brightness, open windows, media, Settings pages, lock screen, and screenshots with `volume up/down`, `mute`, `set brightness to 60`, `brightness up/down`, `what windows are open`, `switch to Chrome`, `minimize all windows`, `open wifi settings`, `battery level`, `play/pause`, `lock pc`, `take a screenshot`, or `take a screenshot and share to phone`.
- Check Gmail, Google Calendar / offline schedule, and NOVA's proactive Morning Briefing with `/briefing`, `/email unread|inbox|search <term>|draft <to> | <subject> | <body>|send confirm|cancel`, and `/calendar today|upcoming|free|add <title> | <YYYY-MM-DD HH:MM> [| 30m]`, or connect Google Workspace OAuth2 in **Settings -> Gmail, Calendar & Briefing**.
- Analyze your screen or approved images with `/see <question>`, `what's on my screen`, or `/vision <image_path> | <question>` (or attach an image in the Web UI; uses `OLLAMA_VISION_MODEL` locally or Gemini fallback).
- Inspect projects, run project unit tests safely, or draft coding plans with `/code inspect [project]`, `/code test [project]`, and `/code plan <goal>`. See [docs/REMOTE_ACCESS.md](docs/REMOTE_ACCESS.md) for home Wi-Fi and anywhere-access Tailscale setup.
- Show local PC details with `system info` or `show my computer specs`.
- Search filenames with `find files named roadmap` or `search files for budget`.
- Open one unique supported file with `open file named roadmap.pdf`.
- If NOVA finds multiple files, paste the full path of the one you want to open.
- Read a unique `.txt`, `.md`, or `.csv` file with `read file named notes.md`; use `read file <full path>` if names are ambiguous.
- Save a fact with `Remember that I prefer Python`.
- Search saved facts with `recall Python` or `what do you remember`.
- Remove a saved fact with `forget memory <id>` using an ID from the list.
- Save a note with `save note titled Shopping: milk, eggs, rice`.
- List notes with `list notes`; search with `search notes for milk`.
- Read a note with `read note <id>` and delete it with `delete note <id>`.
- Create a local reminder with `/remind add YYYY-MM-DD HH:MM <task>`; list with `/reminders list`, check due items with `/reminders due`, complete with `/remind done <id>`, or delete with `/remind delete <id>`.
- Switch models with `/model qwen2.5:3b`.
- Show the active model with `/model`.
- Switch the primary AI with `/provider gemini` or `/provider ollama`.
- Show the primary and fallback AIs with `/provider`.
- Start, check, or stop the companion API with `/server start`, `/server`, and `/server stop`.
- Show configured providers, skills, and local feature readiness with `/status`.
- Draft a local, review-only task breakdown with `/plan <goal>`; it uses Ollama only, proposes steps, and does not execute them.
- Stage a constrained, allowlisted skill plan with `/agent <goal>` (Ollama only, nothing runs automatically), then review and confirm with `/approve`, `/approve step` (`/step`), `/skip`, `/cancel`, or `/agent status`.
- Read, copy, or clear your clipboard with `read clipboard`, `copy to clipboard: <text>`, or `clear clipboard`.
- Check weather forecasts (no API key required) with `weather in <city>` or `/weather <city>`.
- Index local documents for RAG Q&A with `/kb index project` or `/kb index <path>`, list with `/kb list`, search with `/kb search <query>`, clear with `/kb clear`, and ask grounded questions with `/ask <question>`.
- Save and resume conversation transcripts locally with `/session save <name>`, `/session list`, `/session load <name|id>`, `/session delete <name|id>`, and `/session new`.
- Search online with `/web search <query>` (requires `NOVA_WEB_SEARCH_ENABLED=true`).
- Capture one spoken request with `/listen`; toggle continuous `'Hey NOVA'` / `'NOVA'` hands-free wake-word listening with `/handsfree on` and `/handsfree off` (off by default).
- List microphones with `/microphones`; select one with `/microphone <ID>` or reset with `/microphone default`.
- Use the optional local Whisper engine for transcription with `NOVA_STT_ENGINE=whisper`.
- Enable or disable spoken replies with `/voice on` and `/voice off`.
- Enter `quit` or `exit` to close NOVA.

General questions go to the configured primary provider. If it fails, NOVA
tries the other provider and reports both errors only if both fail. The default
order is Ollama, then Gemini; set `NOVA_PRIMARY_PROVIDER=gemini` in `.env` to
reverse it. Install a model before switching Ollama models.
Only explicit memory and note commands save personal information. Memories and
notes are stored locally in `data/nova_memory.sqlite3` and
`data/nova_notes.sqlite3`; normal conversation turns are not saved there.
Requests and the current chat history are sent to Gemini only when Gemini is
the primary or fallback provider. Gemini usage follows the limits and billing
terms attached to your Google AI account.
Google Search grounding is disabled by default. To enable it, set
`NOVA_WEB_SEARCH_ENABLED=true` in `.env`; grounded queries use Gemini and return
source links when provided by the API. Searches use stateless requests, so the
Interactions API does not retain them server-side. Google documents grounding in the
[Gemini API Search guide](https://ai.google.dev/gemini-api/docs/google-search).
Review the [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing)
before enabling it because grounding usage may incur charges.

## Companion API

Start the API from NOVA's terminal with `/server start`, check it with `/server`,
and stop it with `/server stop`. The responsive browser companion is served at
`/`. The authenticated API exposes `GET /v1/health` and `POST /v1/chat`. Chat
requests use JSON such as `{"message":"What time is it?"}` and require an
`Authorization: Bearer <token>` header. Set `NOVA_REMOTE_TOKEN` to a random
secret of at least 32 characters in `.env`; generate one with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

The server binds to `127.0.0.1` by default. On a Windows PC connected to the
same Wi-Fi as your phone, run `pwsh -File scripts/setup_phone_tls.ps1`. The
script requires PowerShell 7 and selects the PC's private LAN IPv4 address,
creates local TLS files under the Git-ignored `.certs` folder, and configures
`.env`. Install `.certs/phone-root.cer` on the Pixel as a CA certificate, restart
NOVA, start the server, then open the printed HTTPS address on the phone and
enter the private token. If Windows Firewall prompts, allow Python on your
private network only. If the PC has multiple network adapters, pass the Wi-Fi
address explicitly with `-HostIPv4`. The server refuses non-loopback HTTP.
Once the trusted TLS certificate is installed and the HTTPS companion opens in
Chrome on the Pixel, use Chrome's menu and choose **Install app** or **Add to Home
screen**. The installed companion caches only its static interface for offline
startup; chat and health API responses are never cached.

## Current project status

The project has a terminal chat loop, a basic Windows desktop chat window, and a React/Vite development client, with a system prompt and in-session conversation
context, Ollama and Gemini fallback, runtime provider/model switching, registered
time, date, calculator, explicit memory, notes, and reminder skills, offline PC system
information, allowlisted desktop app and project-folder opening, bounded filename
search, safe local file opening and text reading, local push-to-talk voice input,
optional speech replies, and a responsive
browser companion behind an authenticated API. `/status` summarizes runtime
configuration without printing secrets. Phone
access uses a trusted local TLS certificate and still requires a Wi-Fi
network that permits the phone and PC to communicate.

## React web app (development)

The separate `web/` React + Vite client uses the optional FastAPI bridge and
does not replace `main.py`, the desktop app, or the existing authenticated
companion. Backend dependencies are in `requirements.txt`. Start NOVA's API in
one PowerShell window:

```powershell
.\.venv\Scripts\python.exe scripts\run_api.py
```

In a second PowerShell window:

```powershell
Set-Location "C:\Users\Asus\Downloads\Project_Nova_V\web"
npm install
npm run dev
```

Open `http://localhost:5173` on the PC. In Settings, enter the NOVA bearer token
from your private `.env` file; the UI keeps it in session storage only. On the
Pixel, open `http://<PC-WI-FI-IP>:5173`; Settings defaults the API URL to
`https://<PC-WI-FI-IP>:8000`. The phone must trust the local CA certificate,
and the API must be started with TLS and bound to the LAN. To enable that API
listener, start it from PowerShell with `$env:NOVA_API_HOST="0.0.0.0"` in that
window before `scripts\run_api.py`; it will refuse remote HTTP if TLS is missing.
Allow TCP ports 5173 and 8000 from the local subnet in Windows Firewall if asked.
Do not forward these development ports to the public internet.

The API requires `NOVA_REMOTE_TOKEN` for both `/health` and `/chat`, caps
messages at 2,000 characters, and requires HTTPS for non-loopback clients. The
React app's URL and token settings can be changed without exposing Gemini keys;
Gemini remains server-side and follows NOVA's configured provider fallback.

## Firebase presentation deployment

### Free demo on Firebase Spark

For a no-billing presentation, Firebase Hosting serves the web client while
NOVA runs on your Windows PC using local Ollama. A Cloudflare Quick Tunnel
provides a temporary HTTPS URL to the local API; keep both the NOVA API and
tunnel terminals open, and keep the PC awake during the presentation. The URL
changes when the tunnel restarts, so rebuild and redeploy the client with the
new URL. Quick Tunnels are for temporary/demo use, not production availability.

The shared demo verifies Firebase ID tokens and by default allows anonymous
guest sessions, so presenters do not need to sign in. Enable the Anonymous
provider in Firebase Authentication. To restrict the demo to specific Google
accounts, pass an optional email allowlist to the run_firebase_demo_api script. It disables local PC, file, memory,
notes, and reminder actions for presenters. The local model is Ollama; Gemini
and grounded web search are disabled in this mode, so it needs no Gemini API
key or Google Cloud billing.

After registering the Firebase Web App, enabling Google sign-in, and adding
nova-ai-04.web.app as an authorized domain, install cloudflared from the
[official Windows downloads](https://developers.cloudflare.com/tunnel/downloads/).
Install Python requirements if needed, then open three PowerShell windows.

In the first window, start the NOVA API for guest sessions:

    Set-Location "C:\Users\Asus\Downloads\Project_Nova_V"
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\scripts\run_firebase_demo_api.ps1

In the second window, start a temporary public HTTPS tunnel:

    cloudflared tunnel --url http://127.0.0.1:8000

Copy the https://....trycloudflare.com URL printed by cloudflared. In the
third window, build and deploy only the static Hosting site on Spark:

    Set-Location "C:\Users\Asus\Downloads\Project_Nova_V"
    .\scripts\deploy_firebase_spark.ps1 -ApiUrl "https://YOUR-TUNNEL.trycloudflare.com"

Presenters visit https://nova-ai-04.web.app without signing in. To limit access, start the API with
`-AllowedEmails "presenter1@example.com;presenter2@example.com"`. Firebase Hosting has no-cost quotas on Spark; traffic remains
subject to those quotas and limits. See
[Firebase Hosting quotas](https://firebase.google.com/docs/hosting/usage-quotas-pricing)
and [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

### Cloud Run deployment (billing-linked)

The Firebase presentation uses Firebase Hosting for the React app, Cloud Run
for the FastAPI bridge, Google sign-in, and the Gemini Developer API as the
cloud model. It is separate from the local Ollama/PC-control setup. Hosting
rewrites `/health` and `/chat` to the Cloud Run service; the API verifies Firebase
ID tokens and only accepts verified Google accounts listed in
`FIREBASE_ALLOWED_EMAILS`. Chat sessions and local notes/memories are isolated
per signed-in user on the running container; Cloud Run's local storage is
ephemeral, so this demo is not a permanent records store.

In Firebase Console, create or select a project, register a Web App, enable
Google as an Authentication provider, and add the project's `web.app` domain to
authorized domains. Copy the Web App config into `web/.env.local` using
`web/.env.example` as a template. The Firebase Web API key is client config; the
Gemini API key is a server secret and must never go in that file.

Create a Secret Manager secret named `nova-gemini-api-key` and add your Gemini
Developer API key as its value. Sign in to both CLIs with the accounts that own
the Firebase/Google Cloud project (`firebase login` and `gcloud auth login`),
then deploy with an explicit allowlist of presenter Google accounts:

```powershell
.\scripts\deploy_firebase.ps1 -ProjectId "your-firebase-project-id" -AllowedEmails "you@example.com;manager@example.com"
```

The script builds React, deploys the authenticated API to Cloud Run in
`asia-south1`, and publishes Firebase Hosting. Then share
`https://nova-ai-04.web.app` with those invited accounts. Cloud Run requires a
Cloud Billing account and Firebase Blaze plan; Cloud Run has a monthly free
quota, but usage beyond it can incur charges. Gemini API usage has its own
separate quota/billing from a Google AI Pro chat subscription. Check the live
[Cloud Run pricing](https://cloud.google.com/run/pricing) and
[Gemini Developer API pricing](https://ai.google.dev/gemini-api/docs/pricing)
before deploying or adding billing.
Conversation history is not saved after exit, while explicit memories and notes persist.
Wake-word voice activation and broader PC control remain future roadmap work.
The first planning milestone is review-only: `/plan` drafts steps and leaves every action to you.
Reminders are saved locally and checked automatically in the background while `main.py` or `desktop.py` is running (emitting a one-time alert per due item); phone push notifications remain future work.

### Local voice input and output

From the project folder, run `.\scripts\setup_voice.ps1` in Windows PowerShell
to install the optional voice packages and download the approximately 40 MB
small English model. It
uses the project's `.venv` and the official Vosk model archive. Alternatively,
install the packages with `.\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt`
and download a small model from the [Vosk model list](https://alphacephei.com/vosk/models)
manually.
For more accurate local transcription, run `./scripts/setup_voice.ps1 -Engine whisper`.
This installs `faster-whisper`, downloads the English `base.en` model once, and
selects Whisper for `/listen`. It runs locally on the CPU in int8 mode, with no
paid speech API. Vosk remains selectable with `NOVA_STT_ENGINE=vosk`.
Extract the archive to `models/vosk-model-small-en-us-0.15`, or set
`NOVA_VOSK_MODEL_PATH` to the extracted model folder. `/listen` records a single
clip for up to eight seconds by default, transcribes it locally, then sends the
text to NOVA. Set `NOVA_VOICE_RECORD_SECONDS` from 1 to 30 to change that limit.
`/voice on` speaks NOVA's replies using the local Windows speech engine;
`/voice off` disables spoken output. The microphone stays off by default; use
`/handsfree on` (or the Desktop/Web UI toggle) to enable local `"Hey NOVA"` / `"NOVA"`
wake-word listening with silence-based VAD capture, and `/handsfree off` to stop it.
The small English Vosk model is approximately 40 MB.

File search checks filenames only in the NOVA project, Documents, Desktop, and
Downloads folders. It skips hidden, cache, virtual-environment, and system
folders, caps each scan for responsiveness, and never reads or changes file
contents.

Run the automated checks with:

```powershell
python -m unittest discover -s tests -v
```

`python test_skills.py` runs the standalone skill demonstration.
