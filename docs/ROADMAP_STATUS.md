# NOVA roadmap status

Updated 2026-12-01 from the current project files and implemented verification runs.

## Current build

- **Phase 0 — Foundation: Complete.** Python project, virtual environment, modular layout, Ollama configuration (`qwen2.5:3b` + `qwen2.5vl`), silent Windows subprocess launchers, and documentation are present.
- **Phase 1 — Core brain: Complete.** Session chat, **live token streaming (`POST /chat/stream` + `Brain.think_stream`)**, instant **Stop Response** mid-stream cancellation, provider fallback (`ollama` / `gemini`), prompts, model/provider switching, deterministic intent routing, and review-only `/plan` are implemented.
- **Phase 2 — Skills: Mostly complete.** SkillManager is integrated into Brain with registered skills including time, date, calculator, system info, notes, memory, local reminders, file search, file editor, file share, projects, limited computer actions, system control (volume/media/lock/screenshots), vision, coding (`inspect`, `test`, `diagnose`, `plan`), clipboard, weather, SSRF-safe public web reader/verifier (`/read`, `/verify`), and hybrid local knowledge RAG. External email/calendar integrations remain future work.
- **Phase 3 — Memory: Complete (local offline tier).** Explicit memories, notes, named/auto-saved conversation transcripts, and **automatic semantic recall** (`LongTermMemory.recall_relevant` + `ConversationStore.search_turns` via offline TF-IDF/n-gram scoring) inject relevant past context cleanly while respecting presentation-mode isolation.
- **Phase 4 — Voice: Mostly complete.** Push-to-talk Vosk, local Whisper, silence-aware VAD capture, opt-in `"Hey NOVA"` / `"NOVA"` hands-free wake listener (`/handsfree on|off`), local spoken replies, and Web/Phone browser speech recognition + TTS (with interruptible Stop) are implemented.
- **Phase 5 — PC control: Mostly complete.** Allowlisted app/folder/website actions, workspace project discovery and VS Code launching, bounded file search/read, review-first `.bak`-backed file editing, and Windows volume/media/lock/screenshot controls exist.
- **Phase 6 — Internet intelligence: Complete (core safe tier).** Explicit Gemini grounded search (`/web search <query>`) AND **SSRF-safe public webpage reading (`/read <url>`) & multi-source verification (`/verify <urls>`)** blocking loopback/private/link-local IPs are implemented (`app/skills/web_reader_skill.py` and `POST /web/read`).
- **Phase 7 — Phone integration: Mostly complete.** Authenticated HTTPS companion PWA (`app/api/server.py`) and React/FastAPI bridge (`app/api/fastapi_app.py`, `web/`) support streaming chat, voice, bidirectional laptop ↔ phone file sharing, remote VS Code/YouTube/video playback, **browser push notification alerts** (Notification API toggle for due reminders), **Connect Phone (QR)** single-use `#phone_pair=` auto-login over LAN HTTPS, and **automatic Tailscale IP/DNS SAN + QR switcher** (`https://<tailscale-ip>:8443`) once Tailscale is signed in.
- **Phase 8 — Agents: Mostly complete.** `/plan <goal>`, `/agent <goal>` (including `coding.diagnose`, `web.read`, `web.verify`, `file_edit.*`, `coding.test`), and `/code fix <goal>` stage allowlisted multi-step plans for explicit user confirmation (`/approve`, `/approve step`, `/skip`, `/cancel`). Destructive unconfirmed deletes and arbitrary shell actions remain blocked.
- **Phase 9 — NOVA UI: Complete.** 2026 Obsidian-Glass NOVA Studio interface (`web/`, collapsible sidebar with **Chat History**, animated voice orb, Bento grid, `Ctrl+K` palette, slash commands, **live streaming replies**, **Stop Response** (`Esc` / inline/circle), **Live Camera Vision**, **Push Alerts toggle & Runtime Health**, Connect Phone **Wi-Fi / Tailscale QR switcher**, clickable file matches, and Settings → **Agents** model switcher) runs inside native Windows WebView2 + tray daemon (`app/utils/tray_app.py`).
- **Phase 10 — Vision AI: Complete.** Screenshot capture + analysis (`/see`, `"what's on my screen"`), approved image analysis (`/vision`), phone/web upload image Q&A, and **Live Camera Vision** (`getUserMedia` camera snapshot capture & ask) backed by local `OLLAMA_VISION_MODEL` (`qwen2.5vl`) or `GeminiProvider.analyze_image`.
- **Phase 11 — Coding agent: Mostly complete.** `/code inspect`, `/code test`, `/code diagnose` (traceback extraction), `/code plan`, and approval-gated **self-repair planning (`/code fix <goal>`)** stage `.bak`-backed fixes + verification steps into `TaskExecutor`.
- **Phase 12 — Productivity: Mostly complete.** Notes, reminders with desktop tray + Web Push Notification alerts, PC/media controls, and review-first file editing exist; third-party calendar/email sync remain future work.
- **Phase 13 — Knowledge and RAG: Complete (local offline hybrid tier).** Local SQLite FTS5 + **offline TF-IDF/n-gram hybrid semantic re-ranking** (`app/memory/semantic.py`), shared **PDF (`pypdf`) and Word (`.docx`) extraction** (`app/utils/doc_extract.py`) inside `KnowledgeBase` & `FileSearchSkill`, and citation-backed Q&A (`/ask <question>`).
- **Phase 14 — Smart home: Not started.**
- **Phase 15 — Personalization: Partial.** Persistent memory, auto-saved threads, themes, and desktop prefs exist.
- **Phase 16 — Security: Ongoing.** Token-authenticated API, TLS enforcement (`_require_secure_transport`), single-use pair/phone-pair codes, SSRF-blocked web reader (`validate_public_url`), `.bak`-backed confirm-first edits, and presentation sandbox isolation.
- **Phase 17 — Reliability: Mostly complete.** Provider fallback, dual loopback/LAN/Tailscale bridge, **`GET /desktop/health`**, **`POST /desktop/health/recover`**, and background Ollama watchdog self-recovery (`NovaZeroClickRuntime._poll_reminders_loop`) exist.
- **Phase 18 — Testing: Active.** Automated unit tests cover core brain streaming, semantic memory, PDF/DOCX RAG, SSRF-safe web reader/verifier, self-repair coding diagnostics, Tailscale/health telemetry, voice, and FastAPI companion security.
- **Phase 19 — Deployment: Mostly complete.** Compiled standalone Windows desktop executable (`dist\NOVA\NOVA.exe`), native WebView2 window, system tray + single-instance daemon, silent background launchers (`Startup\NOVA.lnk` without duplicate `Ollama.lnk`), and signed installer (MSI/MSIX) remaining optional.
- **Phase 20 — Advanced intelligence: Not started.**

## Next sequence

1. Perform real-world validation on your PC & Pixel: test **Connect Phone (QR)** on home Wi-Fi (including phone-initiated YouTube/local video playback), `/handsfree on`, `/see`, and `read` extension-free PDFs/code files.
2. Add optional live camera streaming (Phase 10) or signed MSI/MSIX distribution (Phase 19) as desired.

## Free-first behavior

The `/plan` and `/agent` commands use Ollama only. Local notes, memories, voice processing, and skills do not require paid APIs. Gemini generation and grounded search may use Google account quotas or billing; grounded search stays disabled by default.
