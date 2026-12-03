import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  auth,
  firebaseConfigured,
  onAuthStateChanged,
  signOut,
  startAnonymousSession,
} from "./firebaseClient.js";

const STARTER_PROMPTS = [
  {
    label: "See Screen",
    badge: "Vision",
    prompt: "/see Describe what is on my screen right now",
  },
  {
    label: "Share to Phone",
    badge: "Bridge",
    prompt: "share file README.md to my phone",
  },
  {
    label: "Start Project",
    badge: "Desktop",
    prompt: "start working on Project_Nova_V on my desktop",
  },
  {
    label: "Ask Project Docs",
    badge: "RAG",
    prompt: "/ask how do reminders and background alerts work?",
  },
  {
    label: "Code Inspect",
    badge: "Coding",
    prompt: "/code inspect",
  },
  {
    label: "Agent Plan",
    badge: "Agent",
    prompt: "/agent check due reminders and today's date",
  },
  {
    label: "Index Knowledge",
    badge: "RAG",
    prompt: "/kb index project",
  },
  {
    label: "Weather",
    badge: "Skill",
    prompt: "/weather Mumbai",
  },
  {
    label: "Clipboard",
    badge: "PC",
    prompt: "read clipboard",
  },
  {
    label: "Morning Briefing",
    badge: "Jarvis",
    prompt: "/briefing",
  },
  {
    label: "Unread Emails",
    badge: "Gmail",
    prompt: "/email unread",
  },
  {
    label: "Today's Schedule",
    badge: "Calendar",
    prompt: "/calendar today",
  },
  {
    label: "Saved Sessions",
    badge: "Memory",
    prompt: "/session list",
  },
  {
    label: "Review Plan",
    badge: "Planner",
    prompt: "/plan organize my weekly study schedule",
  },
  {
    label: "Quick Math",
    badge: "Local",
    prompt: "Calculate 18 * (4 + 2)",
  },
];

const SLASH_COMMANDS = [
  { cmd: "/briefing", desc: "Morning weather, calendar, due reminders & Gmail inbox" },
  { cmd: "/email ", desc: "Check Gmail (/email unread, search, draft, send confirm)" },
  { cmd: "/calendar ", desc: "Schedule & free slots (/calendar today, upcoming, free, add)" },
  { cmd: "/see ", desc: "Capture screen and ask Vision AI" },
  { cmd: "/agent ", desc: "Stage an approval-gated multi-step plan" },
  { cmd: "/plan ", desc: "Draft a structured local plan" },
  { cmd: "/kb index project", desc: "Index workspace docs for local RAG" },
  { cmd: "/ask ", desc: "Ask grounded questions over indexed docs" },
  { cmd: "/code inspect", desc: "Inspect project files & structure safely" },
  { cmd: "/code test", desc: "Run project unit tests safely" },
  { cmd: "/reminders list", desc: "List upcoming and due reminders" },
  { cmd: "/session list", desc: "List saved SQLite conversation sessions" },
  { cmd: "/weather ", desc: "Check current weather via Open-Meteo" },
  { cmd: "/file create ", desc: "Stage a review-first file edit" },
];

function isLoopbackHost(hostname) {
  return ["localhost", "127.0.0.1", "::1"].includes(hostname);
}

function readStoredItem(key) {
  if (typeof window === "undefined") return "";
  try {
    if (isLoopbackHost(window.location.hostname || "localhost")) {
      return localStorage.getItem(key) || sessionStorage.getItem(key) || "";
    }
    return sessionStorage.getItem(key) || localStorage.getItem(key) || "";
  } catch {
    return "";
  }
}

function writeStoredToken(value, persistLocal) {
  if (typeof window === "undefined") return;
  try {
    sessionStorage.setItem("nova-api-token", value);
    if (persistLocal) {
      localStorage.setItem("nova-api-token", value);
    } else {
      localStorage.removeItem("nova-api-token");
    }
  } catch {}
}

function defaultBackendUrl() {
  const configured = import.meta.env.VITE_NOVA_API_URL?.trim();
  if (configured) return configured.replace(/\/+$/, "");
  if (import.meta.env.PROD) return window.location.origin;
  const host = window.location.hostname || "localhost";
  const remoteHost = !["localhost", "127.0.0.1"].includes(host);
  return `${remoteHost ? "https" : "http"}://${host}:8000`;
}

function defaultAuthMode() {
  const saved = sessionStorage.getItem("nova-auth-mode");
  if (saved === "token" || (saved === "firebase" && firebaseConfigured)) return saved;
  const host = typeof window !== "undefined" ? window.location.hostname : "";
  const firebaseHosted = host.endsWith(".web.app") || host.endsWith(".firebaseapp.com");
  if (firebaseConfigured && (Boolean(import.meta.env.VITE_NOVA_API_URL?.trim()) || firebaseHosted)) {
    return "firebase";
  }
  return "token";
}

function newSessionId() {
  return globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function timestamp() {
  return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(new Date());
}

const SpeechRecognitionApi =
  typeof window !== "undefined"
    ? window.SpeechRecognition || window.webkitSpeechRecognition || null
    : null;

const speechSynthesisSupported =
  typeof window !== "undefined" &&
  "speechSynthesis" in window &&
  typeof window.SpeechSynthesisUtterance === "function";

function extractWakeCommand(transcript) {
  const cleaned = String(transcript || "").trim().replace(/\s+/g, " ");
  if (!cleaned) return null;
  const phrases = [
    "hey nova",
    "ok nova",
    "okay nova",
    "hey noah",
    "ok noah",
    "hi nova",
    "hello nova",
    "nova",
  ];
  for (const phrase of phrases) {
    const escaped = phrase.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const match = cleaned.match(new RegExp(`^${escaped}(?:[\\s,.:;!?]+(.*))?$`, "i"));
    if (match) {
      return (match[1] || "").trim().replace(/^[,.:;!?\s]+/, "");
    }
  }
  return null;
}

function isSleepPhrase(transcript) {
  const norm = String(transcript || "")
    .toLowerCase()
    .replace(/[^a-z\s']/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return new Set([
    "go to sleep",
    "sleep",
    "sleep nova",
    "nova sleep",
    "hey nova sleep",
    "hey nova go to sleep",
    "ok nova go to sleep",
    "stop listening",
    "dismiss",
    "that's all",
    "thats all",
    "never mind",
    "nevermind",
    "goodnight nova",
    "bye nova",
  ]).has(norm);
}

function cleanTextForSpeech(text) {
  return String(text || "")
    .replace(/```[\s\S]*?```/g, " Code snippet omitted. ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]+\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/^#{1,6}\s*/gm, "")
    .replace(/^\s*[-*•]\s+/gm, "")
    .replace(/\*\*|__/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function splitSpeakableSentences(buffer, flush = false) {
  if (!buffer) return { sentences: [], rest: "" };
  const sentences = [];
  let rest = buffer;
  const regex = /^([\s\S]{12,}?(?:[.!?]+(?:\s+|$)|(?:\r?\n)+))/;
  while (true) {
    const match = rest.match(regex);
    if (!match) break;
    const cleaned = cleanTextForSpeech(match[1]);
    if (cleaned) sentences.push(cleaned);
    rest = rest.slice(match[1].length);
  }
  if (flush) {
    const tail = cleanTextForSpeech(rest);
    if (tail) sentences.push(tail);
    rest = "";
  }
  return { sentences, rest };
}

function isBargeInStopPhrase(transcript) {
  const norm = String(transcript || "")
    .toLowerCase()
    .replace(/[^a-z\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return new Set([
    "stop",
    "stop talking",
    "stop speaking",
    "quiet",
    "be quiet",
    "cancel",
    "pause",
    "nova stop",
    "hey nova stop",
    "ok nova stop",
  ]).has(norm);
}

function isLikelyEcho(transcript, spokenText) {
  const tWords = String(transcript || "").toLowerCase().replace(/[^a-z0-9\s]/g, " ").trim().split(/\s+/).filter(Boolean);
  const sNorm = String(spokenText || "").toLowerCase().replace(/[^a-z0-9\s]/g, " ").replace(/\s+/g, " ").trim();
  if (!sNorm || tWords.length < 3) return false;
  return sNorm.includes(tWords.slice(0, 3).join(" "));
}

function formatFileSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

function describeFetchError(cause, targetUrl) {
  const raw = cause?.message || "";
  const networkFailure =
    cause instanceof TypeError || /failed to fetch|networkerror|load failed/i.test(raw);
  if (!networkFailure) return raw || `Could not reach ${targetUrl}.`;

  const pageHost = window.location.hostname || "localhost";
  const pagePort = window.location.port ? `:${window.location.port}` : "";
  if (!isLoopbackHost(pageHost) && window.location.protocol === "http:") {
    return `Could not reach ${targetUrl} from http://${pageHost}${pagePort}. Open http://localhost${pagePort} on this PC.`;
  }
  return `Could not reach ${targetUrl}. Make sure the NOVA Desktop app or API server is running.`;
}

function renderInlineText(text, keyPrefix) {
  const parts = text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      return <code className="inline-code" key={`${keyPrefix}-${idx}`}>{part.slice(1, -1)}</code>;
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      return <strong key={`${keyPrefix}-${idx}`}>{part.slice(2, -2)}</strong>;
    }
    return <span key={`${keyPrefix}-${idx}`}>{part}</span>;
  });
}

function CodeBlock({ lang, content }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="code-block">
      <div className="code-header">
        <span>{lang || "code"}</span>
        <button
          type="button"
          className="msg-action-btn"
          onClick={() => {
            navigator.clipboard?.writeText(content).then(() => {
              setCopied(true);
              setTimeout(() => setCopied(false), 1400);
            }).catch(() => {});
          }}
        >
          {copied ? "Copied" : "Copy code"}
        </button>
      </div>
      <pre><code>{content}</code></pre>
    </div>
  );
}

function formatHistoryTime(isoString) {
  if (!isoString) return "";
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return String(isoString);
  const now = new Date();
  const sameDay =
    parsed.getFullYear() === now.getFullYear() &&
    parsed.getMonth() === now.getMonth() &&
    parsed.getDate() === now.getDate();
  return sameDay
    ? new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(parsed)
    : new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(parsed);
}

function renderPathOrText(blockText, keyPrefix, onQuickSend) {
  const lines = blockText.split("\n");
  return (
    <div className="reply-paragraph">
      {lines.map((line, lineIdx) => {
        const fileMatch = line.match(/^(?:(\d+)\.|[-*])\s+([A-Za-z]:[\\/][^\r\n<>|?*]+)$/);
        if (fileMatch && typeof onQuickSend === "function") {
          const filePath = fileMatch[2].trim();
          const baseName = filePath.split(/[\\/]/).pop() || filePath;
          return (
            <div className="file-match-row" key={`${keyPrefix}-line-${lineIdx}`}>
              <div className="file-match-info">
                <strong>{baseName}</strong>
                <span title={filePath}>{filePath}</span>
              </div>
              <div className="file-match-actions">
                <button
                  type="button"
                  className="btn-glass small"
                  onClick={() => onQuickSend(filePath)}
                >
                  Open
                </button>
                <button
                  type="button"
                  className="btn-glass small"
                  onClick={() => onQuickSend(`read file ${filePath}`)}
                >
                  Read
                </button>
              </div>
            </div>
          );
        }
        return (
          <p key={`${keyPrefix}-line-${lineIdx}`}>
            {renderInlineText(line, `${keyPrefix}-${lineIdx}`)}
          </p>
        );
      })}
    </div>
  );
}

function FormattedReply({ text, onQuickSend }) {
  const segments = [];
  const fencePattern = /```([A-Za-z0-9_-]*)\n([\s\S]*?)```/g;
  let lastIndex = 0;
  let match;
  while ((match = fencePattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ type: "text", content: text.slice(lastIndex, match.index) });
    }
    segments.push({ type: "code", lang: match[1] || "text", content: match[2].replace(/\n$/, "") });
    lastIndex = fencePattern.lastIndex;
  }
  if (lastIndex < text.length) {
    segments.push({ type: "text", content: text.slice(lastIndex) });
  }

  return (
    <div className="reply-body">
      {segments.map((seg, idx) =>
        seg.type === "code" ? (
          <CodeBlock key={`seg-${idx}`} lang={seg.lang} content={seg.content} />
        ) : (
          <div key={`seg-${idx}`}>{renderPathOrText(seg.content, `seg-${idx}`, onQuickSend)}</div>
        ),
      )}
    </div>
  );
}

function QrCodeSvg({ rows }) {
  if (!Array.isArray(rows) || rows.length === 0) return null;
  const size = rows.length;
  return (
    <div className="qr-frame">
      <svg
        viewBox={`0 0 ${size} ${size}`}
        width="200"
        height="200"
        role="img"
        aria-label="QR code to pair your phone with NOVA"
        shapeRendering="crispEdges"
      >
        <rect width={size} height={size} fill="#ffffff" />
        {rows.map((row, y) =>
          [...row].map((cell, x) =>
            cell === "1" ? <rect key={`${x}-${y}`} x={x} y={y} width={1} height={1} fill="#0b1220" /> : null,
          ),
        )}
      </svg>
    </div>
  );
}

function initialBackendUrl() {
  if (typeof window !== "undefined" && import.meta.env.PROD && !import.meta.env.VITE_NOVA_API_URL?.trim()) {
    const host = window.location.hostname || "localhost";
    const firebaseHosted = host.endsWith(".web.app") || host.endsWith(".firebaseapp.com");
    if (!firebaseHosted) {
      return window.location.origin;
    }
  }
  return readStoredItem("nova-backend-url") || defaultBackendUrl();
}

export default function NovaApp() {
  const [authMode, setAuthMode] = useState(defaultAuthMode);
  const [backendUrl, setBackendUrl] = useState(initialBackendUrl);
  const [rememberToken, setRememberToken] = useState(() =>
    isLoopbackHost(typeof window !== "undefined" ? window.location.hostname || "localhost" : "localhost"),
  );
  const [token, setToken] = useState(() => readStoredItem("nova-api-token"));
  const [pairing, setPairing] = useState(false);
  const [sessionId, setSessionId] = useState(() => {
    const existing = sessionStorage.getItem("nova-chat-session");
    if (existing) return existing;
    const created = newSessionId();
    sessionStorage.setItem("nova-chat-session", created);
    return created;
  });

  const [firebaseUser, setFirebaseUser] = useState(null);
  const [authReady, setAuthReady] = useState(() => defaultAuthMode() !== "firebase");
  const [connection, setConnection] = useState("Checking");
  const [sessionInfo, setSessionInfo] = useState(null);
  const [desktopStatus, setDesktopStatus] = useState(null);
  const [desktopAlerts, setDesktopAlerts] = useState([]);
  const [model, setModel] = useState("");
  const [modelDraft, setModelDraft] = useState("");
  const [theme, setTheme] = useState(() => localStorage.getItem("nova-theme") || "dark");
  const [sidebarOpen, setSidebarOpen] = useState(
    () => (typeof window === "undefined" ? true : window.innerWidth > 900),
  );

  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [thinking, setThinking] = useState(false);
  const [activeDrawer, setActiveDrawer] = useState("");
  const [uploadingFile, setUploadingFile] = useState(false);
  const [uploadStatus, setUploadStatus] = useState("");
  const [pendingImage, setPendingImage] = useState(null);
  const [copiedIndex, setCopiedIndex] = useState(-1);
  const [copiedNotice, setCopiedNotice] = useState("");

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [agentsOpen, setAgentsOpen] = useState(false);
  const [historySessions, setHistorySessions] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [phoneConnectOpen, setPhoneConnectOpen] = useState(false);
  const [phoneQr, setPhoneQr] = useState(null);
  const [phoneQrMode, setPhoneQrMode] = useState("lan");
  const [phoneLoading, setPhoneLoading] = useState(false);
  const [cameraOpen, setCameraOpen] = useState(false);
  const [cameraReady, setCameraReady] = useState(false);
  const [cameraError, setCameraError] = useState("");
  const [cameraPrompt, setCameraPrompt] = useState("What is in front of the camera right now?");
  const [visionFastMode, setVisionFastMode] = useState(
    () => localStorage.getItem("nova-vision-fast") !== "false",
  );
  const [healthInfo, setHealthInfo] = useState(null);
  const [healthLoading, setHealthLoading] = useState(false);
  const [integrationsInfo, setIntegrationsInfo] = useState(null);
  const [integrationsLoading, setIntegrationsLoading] = useState(false);
  const [briefingLoading, setBriefingLoading] = useState(false);
  const [micsInfo, setMicsInfo] = useState(null);
  const [notificationsEnabled, setNotificationsEnabled] = useState(
    () => localStorage.getItem("nova-push-alerts") === "true",
  );
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteQuery, setPaletteQuery] = useState("");
  const [settingsUrl, setSettingsUrl] = useState(backendUrl);
  const [settingsToken, setSettingsToken] = useState(token);
  const [settingsAuthMode, setSettingsAuthMode] = useState(authMode);
  const [inlineToken, setInlineToken] = useState(token);
  const [inlineUrl, setInlineUrl] = useState(backendUrl);
  const [error, setError] = useState("");
  const [reconnectTick, setReconnectTick] = useState(0);

  const [speakReplies, setSpeakReplies] = useState(
    () => sessionStorage.getItem("nova-speak-replies") === "true",
  );
  const [voiceStyle, setVoiceStyle] = useState(
    () => localStorage.getItem("nova-voice-style") || "en-GB-RyanNeural",
  );
  const [speaking, setSpeaking] = useState(false);
  const [listening, setListening] = useState(false);
  const [handsFree, setHandsFree] = useState(false);
  const [browserAwake, setBrowserAwake] = useState(false);
  const [wakeCaption, setWakeCaption] = useState("What's on your mind?");

  const endRef = useRef(null);
  const textareaRef = useRef(null);
  const paletteInputRef = useRef(null);
  const anonymousSignInStarted = useRef(false);
  const pttRecognitionRef = useRef(null);
  const handsFreeRecognitionRef = useRef(null);
  const awaitingWakeUntilRef = useRef(0);
  const sendTextRef = useRef(null);
  const speakingRef = useRef(false);
  const thinkingRef = useRef(false);
  const requestAbortRef = useRef(null);
  const cancelNonceRef = useRef(0);
  const stopResponseRef = useRef(null);
  const hydratedOnBootRef = useRef(false);
  const skipHydrateRef = useRef(false);
  const videoRef = useRef(null);
  const cameraStreamRef = useRef(null);
  const streamMsgIdRef = useRef(null);
  const audioElementRef = useRef(null);
  const speechQueueRef = useRef([]);
  const speechLoopActiveRef = useRef(false);
  const speechGenerationRef = useRef(0);
  const lastSpokenTextRef = useRef("");

  const normalizedUrl = useMemo(() => backendUrl.replace(/\/+$/, ""), [backendUrl]);
  const usingFirebase = authMode === "firebase" && firebaseConfigured;
  const readyToChat = usingFirebase ? Boolean(firebaseUser) : Boolean(token);
  const pendingPlan = sessionInfo?.pending_plan;
  const presentationMode = Boolean(sessionInfo?.presentation_mode);
  const sharedFiles = sessionInfo?.shared_files || [];

  const slashSuggestions = useMemo(() => {
    if (!draft.startsWith("/") || draft.includes("\n")) return [];
    const q = draft.toLowerCase();
    return SLASH_COMMANDS.filter((item) => item.cmd.toLowerCase().startsWith(q)).slice(0, 6);
  }, [draft]);

  useEffect(() => {
    thinkingRef.current = thinking;
  }, [thinking]);

  useEffect(() => {
    speakingRef.current = speaking;
  }, [speaking]);

  useEffect(() => {
    sessionStorage.setItem("nova-speak-replies", String(speakReplies));
  }, [speakReplies]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("nova-theme", theme);
  }, [theme]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, thinking]);

  useEffect(() => {
    return () => {
      if (cameraStreamRef.current) {
        cameraStreamRef.current.getTracks().forEach((track) => track.stop());
        cameraStreamRef.current = null;
      }
    };
  }, []);

  // Global Ctrl+K / Cmd+K shortcut for 2026 Command Palette.
  useEffect(() => {
    function onKeyDown(event) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteQuery("");
        setPaletteOpen((prev) => !prev);
      } else if (event.key === "Escape") {
        setPaletteOpen(false);
        setSettingsOpen(false);
        setAgentsOpen(false);
        setPhoneConnectOpen(false);
        if (cameraStreamRef.current) {
          cameraStreamRef.current.getTracks().forEach((track) => track.stop());
          cameraStreamRef.current = null;
        }
        setCameraOpen(false);
        if (thinkingRef.current) {
          stopResponseRef.current?.();
        }
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (paletteOpen) {
      setTimeout(() => paletteInputRef.current?.focus(), 20);
    }
  }, [paletteOpen]);

  // Zero-click pairing via #pair=<code> (desktop) or #phone_pair=<code> (Pixel QR).
  useEffect(() => {
    const hash = window.location.hash || "";
    const match = hash.match(/#(phone_pair|pair)=([^&]+)/);
    if (!match) return;
    const isPhonePair = match[1] === "phone_pair";
    const pairCode = decodeURIComponent(match[2]);
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    setPairing(true);
    const targetBase = isPhonePair ? window.location.origin : normalizedUrl;
    const endpoint = isPhonePair ? `${targetBase}/auth/phone-pair` : `${targetBase}/auth/pair`;
    fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: pairCode }),
    })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.token) {
          throw new Error(data.detail || "Automatic pairing code expired.");
        }
        setAuthMode("token");
        sessionStorage.setItem("nova-auth-mode", "token");
        setBackendUrl(targetBase);
        setInlineUrl(targetBase);
        setToken(data.token);
        setInlineToken(data.token);
        writeStoredToken(data.token, Boolean(data.remember ?? true));
        localStorage.setItem("nova-backend-url", targetBase);
        setError("");
        setReconnectTick((t) => t + 1);
      })
      .catch((cause) => {
        setError(cause.message || "Could not auto-pair with your NOVA PC.");
      })
      .finally(() => {
        setPairing(false);
      });
  }, [normalizedUrl]);

  const getBearerToken = useCallback(async () => {
    if (usingFirebase) {
      if (!firebaseUser) return "";
      return firebaseUser.getIdToken();
    }
    return token;
  }, [firebaseUser, token, usingFirebase]);

  const stopSpeaking = useCallback(() => {
    speechGenerationRef.current += 1;
    speechQueueRef.current.forEach((item) => {
      try {
        item.abortCtrl?.abort();
      } catch {}
    });
    speechQueueRef.current = [];
    speechLoopActiveRef.current = false;
    lastSpokenTextRef.current = "";
    if (audioElementRef.current) {
      try {
        audioElementRef.current.pause();
        audioElementRef.current.src = "";
      } catch {}
      audioElementRef.current = null;
    }
    if (speechSynthesisSupported) window.speechSynthesis.cancel();
    setSpeaking(false);
  }, []);

  const pickNaturalBrowserVoice = useCallback(() => {
    if (!speechSynthesisSupported) return null;
    const voices = window.speechSynthesis.getVoices?.() || [];
    return (
      voices.find((v) => /natural|neural/i.test(v.name) && /^en/i.test(v.lang)) ||
      voices.find((v) => /google/i.test(v.name) && /^en/i.test(v.lang)) ||
      voices.find((v) => /en-(gb|us|in)/i.test(v.lang)) ||
      null
    );
  }, []);

  const speakViaBrowser = useCallback((sentence, gen) => new Promise((resolve) => {
    if (!speechSynthesisSupported || gen !== speechGenerationRef.current) {
      resolve();
      return;
    }
    const utterance = new window.SpeechSynthesisUtterance(sentence);
    const chosen = pickNaturalBrowserVoice();
    if (chosen) utterance.voice = chosen;
    utterance.rate = 1.04;
    utterance.onend = () => resolve();
    utterance.onerror = () => resolve();
    window.speechSynthesis.speak(utterance);
  }), [pickNaturalBrowserVoice]);

  const runSpeechQueue = useCallback(async (gen) => {
    if (speechLoopActiveRef.current) return;
    speechLoopActiveRef.current = true;
    setSpeaking(true);
    try {
      while (speechQueueRef.current.length > 0) {
        if (gen !== speechGenerationRef.current) break;
        const item = speechQueueRef.current.shift();
        if (!item?.text) continue;
        lastSpokenTextRef.current = item.text;
        let playedAudio = false;
        if (item.audioPromise) {
          let objectUrl = "";
          try {
            objectUrl = await item.audioPromise;
            if (gen !== speechGenerationRef.current) break;
            if (objectUrl) {
              await new Promise((resolve) => {
                const audio = new Audio(objectUrl);
                audioElementRef.current = audio;
                const finish = () => {
                  if (audioElementRef.current === audio) audioElementRef.current = null;
                  URL.revokeObjectURL(objectUrl);
                  resolve();
                };
                audio.onended = finish;
                audio.onerror = finish;
                audio.play().catch(finish);
              });
              playedAudio = true;
            }
          } catch {
            if (objectUrl) URL.revokeObjectURL(objectUrl);
          }
        }
        if (!playedAudio && gen === speechGenerationRef.current) {
          await speakViaBrowser(item.text, gen);
        }
      }
    } finally {
      speechLoopActiveRef.current = false;
      if (gen === speechGenerationRef.current) {
        lastSpokenTextRef.current = "";
        setSpeaking(false);
      }
    }
  }, [speakViaBrowser]);

  const enqueueSpeech = useCallback((rawText, { reset = false } = {}) => {
    if (reset) stopSpeaking();
    const cleaned = cleanTextForSpeech(rawText);
    if (!cleaned) return;
    const gen = speechGenerationRef.current;
    const { sentences } = splitSpeakableSentences(cleaned, true);
    const chunks = sentences.length ? sentences : [cleaned];

    chunks.forEach((sentence) => {
      let audioPromise = null;
      let abortCtrl = null;
      if (voiceStyle && voiceStyle !== "browser") {
        abortCtrl = new AbortController();
        audioPromise = (async () => {
          const bearer = await getBearerToken();
          if (!bearer || gen !== speechGenerationRef.current) return "";
          const resp = await fetch(`${normalizedUrl}/voice/tts`, {
            method: "POST",
            headers: {
              Authorization: `Bearer ${bearer}`,
              "Content-Type": "application/json",
            },
            body: JSON.stringify({ text: sentence, voice: voiceStyle }),
            signal: abortCtrl.signal,
          });
          if (!resp.ok) return "";
          const blob = await resp.blob();
          if (!blob.size || gen !== speechGenerationRef.current) return "";
          return URL.createObjectURL(blob);
        })().catch(() => "");
      }
      speechQueueRef.current.push({ text: sentence, audioPromise, abortCtrl });
    });

    runSpeechQueue(gen);
  }, [getBearerToken, normalizedUrl, runSpeechQueue, stopSpeaking, voiceStyle]);

  const speakText = useCallback((rawText) => {
    enqueueSpeech(rawText, { reset: true });
  }, [enqueueSpeech]);

  useEffect(() => () => stopSpeaking(), [stopSpeaking]);

  useEffect(() => {
    if (!firebaseConfigured || sessionStorage.getItem("nova-auth-mode")) return undefined;
    let cancelled = false;
    fetch(`${normalizedUrl}/auth-mode`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((payload) => {
        if (!cancelled && (payload?.auth_mode === "token" || payload?.auth_mode === "firebase")) {
          setAuthMode(payload.auth_mode);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [normalizedUrl]);

  useEffect(() => {
    if (!usingFirebase) {
      setAuthReady(true);
      return undefined;
    }
    setAuthReady(false);
    return onAuthStateChanged(auth, (user) => {
      setFirebaseUser(user);
      if (user) {
        setAuthReady(true);
        return;
      }
      if (anonymousSignInStarted.current) return;
      anonymousSignInStarted.current = true;
      setConnection("Starting guest session");
      startAnonymousSession().catch((cause) => {
        const message = cause.code === "auth/operation-not-allowed"
          ? "Guest access is not enabled yet in Firebase Authentication."
          : cause.message || "Could not start a guest session.";
        setError(message);
        setConnection("Unavailable");
        setAuthReady(true);
      });
    });
  }, [usingFirebase]);

  const pushBrowserNotification = useCallback((title, body) => {
    if (!notificationsEnabled || typeof window === "undefined" || !("Notification" in window)) return;
    if (Notification.permission !== "granted") return;
    try {
      new Notification(title, { body: String(body || "").slice(0, 200), tag: "nova-alert" });
    } catch {}
  }, [notificationsEnabled]);

  const refreshDesktopStatus = useCallback(async (bearer) => {
    if (!bearer || usingFirebase) return;
    try {
      const response = await fetch(`${normalizedUrl}/desktop/status`, {
        headers: { Authorization: `Bearer ${bearer}` },
        cache: "no-store",
      });
      if (!response.ok) return;
      const status = await response.json();
      setDesktopStatus(status);
      if (Array.isArray(status.alerts) && status.alerts.length) {
        setDesktopAlerts((prev) => [...prev, ...status.alerts].slice(-5));
        status.alerts.forEach((alertText) => pushBrowserNotification("NOVA Alert", alertText));
      }
    } catch {
      // Desktop runtime endpoints are disabled in cloud/presentation builds.
    }
  }, [normalizedUrl, usingFirebase, pushBrowserNotification]);

  const refreshHealthInfo = useCallback(async (bearerOverride = "") => {
    if (usingFirebase) return;
    try {
      const bearer = bearerOverride || (await getBearerToken());
      if (!bearer) return;
      setHealthLoading(true);
      const response = await fetch(`${normalizedUrl}/desktop/health`, {
        headers: { Authorization: `Bearer ${bearer}` },
        cache: "no-store",
      });
      if (!response.ok) return;
      const payload = await response.json();
      setHealthInfo(payload);
    } catch {
      // Optional desktop endpoint
    } finally {
      setHealthLoading(false);
    }
  }, [normalizedUrl, usingFirebase, getBearerToken]);

  const refreshIntegrations = useCallback(async (bearerOverride = "") => {
    if (usingFirebase) return;
    try {
      const bearer = bearerOverride || (await getBearerToken());
      if (!bearer) return;
      setIntegrationsLoading(true);
      const response = await fetch(`${normalizedUrl}/desktop/integrations`, {
        headers: { Authorization: `Bearer ${bearer}` },
        cache: "no-store",
      });
      if (!response.ok) return;
      const payload = await response.json();
      setIntegrationsInfo(payload);
    } catch {
      // Optional desktop endpoint
    } finally {
      setIntegrationsLoading(false);
    }
  }, [normalizedUrl, usingFirebase, getBearerToken]);

  const refreshMics = useCallback(async (bearerOverride = "") => {
    if (usingFirebase) return;
    try {
      const bearer = bearerOverride || (await getBearerToken());
      if (!bearer) return;
      const response = await fetch(`${normalizedUrl}/desktop/mics`, {
        headers: { Authorization: `Bearer ${bearer}` },
        cache: "no-store",
      });
      if (!response.ok) return;
      const payload = await response.json();
      setMicsInfo(payload);
    } catch {
      // Optional desktop endpoint
    }
  }, [normalizedUrl, usingFirebase, getBearerToken]);

  const refreshSessionInfo = useCallback(async (bearer) => {
    if (!bearer) return;
    try {
      const response = await fetch(
        `${normalizedUrl}/session?session_id=${encodeURIComponent(sessionId)}`,
        { headers: { Authorization: `Bearer ${bearer}` }, cache: "no-store" },
      );
      if (!response.ok) return;
      const info = await response.json();
      setSessionInfo(info);
      if (info.model) setModel(info.model);
      if (info.primary_provider === "gemini" && info.gemini_model) {
        setModelDraft(info.gemini_model);
      } else if (info.ollama_model) {
        setModelDraft(info.ollama_model);
      }
    } catch {}
  }, [normalizedUrl, sessionId]);

  const loadHistorySession = useCallback(async (item, { closeMobileSidebar = true } = {}) => {
    if (thinkingRef.current || !item) return;
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      setHistoryLoading(true);
      const target = item.thread_key || item.id;
      const response = await fetch(
        `${normalizedUrl}/history/${encodeURIComponent(target)}/load?session_id=${encodeURIComponent(sessionId)}`,
        {
          method: "POST",
          headers: { Authorization: `Bearer ${bearer}` },
        },
      );
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load conversation.");
      const nextThreadKey = payload.thread_key || String(payload.id);
      const formattedTime = formatHistoryTime(payload.updated_at) || timestamp();
      const restored = (payload.messages || []).map((msg) => ({
        role: msg.role === "assistant" ? "nova" : "user",
        text: msg.content,
        time: formattedTime,
      }));
      skipHydrateRef.current = true;
      sessionStorage.setItem("nova-chat-session", nextThreadKey);
      setSessionId(nextThreadKey);
      setMessages(restored);
      setError("");
      if (closeMobileSidebar && window.innerWidth <= 900) setSidebarOpen(false);
    } catch (cause) {
      setError(cause.message || "Could not open previous conversation.");
    } finally {
      setHistoryLoading(false);
    }
  }, [getBearerToken, normalizedUrl, sessionId]);

  const refreshHistory = useCallback(async (bearer) => {
    if (!bearer || usingFirebase) return;
    try {
      const response = await fetch(
        `${normalizedUrl}/history?session_id=${encodeURIComponent(sessionId)}`,
        { headers: { Authorization: `Bearer ${bearer}` }, cache: "no-store" },
      );
      if (!response.ok) return;
      const payload = await response.json();
      const items = Array.isArray(payload.sessions) ? payload.sessions : [];
      setHistorySessions(items);
      if (!hydratedOnBootRef.current && !skipHydrateRef.current) {
        hydratedOnBootRef.current = true;
        const matching = items.find((item) => item.thread_key === sessionId);
        if (matching) {
          loadHistorySession(matching, { closeMobileSidebar: false });
        }
      }
    } catch {}
  }, [loadHistorySession, normalizedUrl, sessionId, usingFirebase]);

  async function deleteHistorySession(event, item) {
    event.stopPropagation();
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      const response = await fetch(
        `${normalizedUrl}/history/${encodeURIComponent(item.id)}?session_id=${encodeURIComponent(sessionId)}`,
        {
          method: "DELETE",
          headers: { Authorization: `Bearer ${bearer}` },
        },
      );
      if (!response.ok) return;
      if (item.thread_key && item.thread_key === sessionId) {
        const fresh = newSessionId();
        skipHydrateRef.current = true;
        sessionStorage.setItem("nova-chat-session", fresh);
        setSessionId(fresh);
        setMessages([]);
      }
      refreshHistory(bearer);
    } catch (cause) {
      setError(cause.message || "Could not delete conversation.");
    }
  }

  useEffect(() => {
    if (pairing) return undefined;
    let cancelled = false;
    const controller = new AbortController();
    async function checkConnection() {
      if (!authReady) return;
      const bearer = await getBearerToken();
      if (usingFirebase && !firebaseUser) {
        setConnection("Sign in required");
        return;
      }
      if (!bearer) {
        setConnection("Needs token");
        setSessionInfo(null);
        return;
      }
      setConnection("Connecting");
      try {
        const response = await fetch(`${normalizedUrl}/health`, {
          headers: { Authorization: `Bearer ${bearer}` },
          signal: controller.signal,
          cache: "no-store",
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.detail || `API returned ${response.status}`);
        if (!cancelled) {
          setConnection(payload.status === "ok" ? "Connected" : "Degraded");
          setError("");
          refreshSessionInfo(bearer);
          refreshDesktopStatus(bearer);
          refreshMics(bearer);
          refreshHistory(bearer);
        }
      } catch (cause) {
        if (!cancelled && cause.name !== "AbortError") {
          setConnection(
            cause.message?.includes("sign in") || cause.message?.includes("unauthorized")
              ? "Unauthorized"
              : "Offline",
          );
          setError(describeFetchError(cause, normalizedUrl));
        }
      }
    }
    checkConnection();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [
    authReady,
    firebaseUser,
    getBearerToken,
    normalizedUrl,
    pairing,
    reconnectTick,
    refreshDesktopStatus,
    refreshHistory,
    refreshMics,
    refreshSessionInfo,
    usingFirebase,
  ]);

  useEffect(() => {
    if (connection !== "Connected" || presentationMode) return undefined;
    const timer = setInterval(() => {
      getBearerToken().then((bearer) => {
        if (!bearer) return;
        refreshSessionInfo(bearer);
        refreshDesktopStatus(bearer);
        refreshHistory(bearer);
      }).catch(() => {});
    }, 6000);
    return () => clearInterval(timer);
  }, [connection, getBearerToken, presentationMode, refreshDesktopStatus, refreshHistory, refreshSessionInfo]);

  useEffect(() => {
    if (!settingsOpen || connection !== "Connected" || presentationMode) return undefined;
    refreshMics();
    const timer = setInterval(() => {
      refreshMics();
    }, 1200);
    return () => clearInterval(timer);
  }, [settingsOpen, connection, presentationMode, refreshMics]);

  function validateBackendUrl(rawUrl) {
    const url = rawUrl.trim().replace(/\/+$/, "");
    const parsed = new URL(url);
    if (!["http:", "https:"].includes(parsed.protocol)) throw new Error("Use an HTTP or HTTPS URL.");
    if (!["localhost", "127.0.0.1"].includes(parsed.hostname) && parsed.protocol !== "https:") {
      throw new Error("LAN connections require HTTPS.");
    }
    return url;
  }

  function applyConnection(urlInput, tokenInput, modeInput, persist = rememberToken) {
    const url = validateBackendUrl(urlInput);
    const cleanedToken = tokenInput.trim();
    setBackendUrl(url);
    setInlineUrl(url);
    sessionStorage.setItem("nova-backend-url", url);
    if (persist) localStorage.setItem("nova-backend-url", url);
    setAuthMode(modeInput);
    sessionStorage.setItem("nova-auth-mode", modeInput);
    if (modeInput === "token") {
      setToken(cleanedToken);
      setInlineToken(cleanedToken);
      writeStoredToken(cleanedToken, persist);
    }
    setError("");
  }

  async function toggleNotificationsPref() {
    if (typeof window === "undefined" || !("Notification" in window)) {
      showNotice("Browser notifications are unavailable here.");
      return;
    }
    if (!notificationsEnabled) {
      let permission = Notification.permission;
      if (permission === "default") {
        permission = await Notification.requestPermission();
      }
      if (permission !== "granted") {
        setNotificationsEnabled(false);
        localStorage.setItem("nova-push-alerts", "false");
        setError("Enable notifications in browser permissions to receive reminder alerts.");
        return;
      }
      setNotificationsEnabled(true);
      localStorage.setItem("nova-push-alerts", "true");
      showNotice("Reminder & alert notifications enabled!");
    } else {
      setNotificationsEnabled(false);
      localStorage.setItem("nova-push-alerts", "false");
      showNotice("Browser alert notifications muted.");
    }
  }

  async function triggerHealthRecover() {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      setHealthLoading(true);
      const response = await fetch(`${normalizedUrl}/desktop/health/recover`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}` },
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Health recovery failed.");
      setHealthInfo(payload);
      refreshDesktopStatus(bearer);
      showNotice((payload.actions || ["Runtime checked."])[0]);
    } catch (cause) {
      setError(cause.message || "Health check failed.");
    } finally {
      setHealthLoading(false);
    }
  }

  function closeCameraModal() {
    if (cameraStreamRef.current) {
      cameraStreamRef.current.getTracks().forEach((track) => track.stop());
      cameraStreamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    setCameraReady(false);
    setCameraError("");
    setCameraOpen(false);
  }

  async function openCameraModal() {
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("Camera access is not supported on this browser or insecure origin.");
      return;
    }
    setCameraError("");
    setCameraReady(false);
    setCameraOpen(true);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment", width: { ideal: 800 }, height: { ideal: 450 } },
        audio: false,
      });
      cameraStreamRef.current = stream;
      requestAnimationFrame(() => {
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          videoRef.current.play().catch(() => {});
          setCameraReady(true);
        }
      });
    } catch (cause) {
      setCameraError(cause?.message || "Camera permission was denied.");
    }
  }

  async function captureCameraAndSend() {
    const video = videoRef.current;
    if (!video || !video.videoWidth || !video.videoHeight) {
      setCameraError("Camera feed is still warming up.");
      return;
    }
    const maxEdge = 768;
    const scale = Math.min(1, maxEdge / Math.max(video.videoWidth, video.videoHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
    canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    const dataUrl = canvas.toDataURL("image/jpeg", 0.78);
    const base64 = dataUrl.split(",")[1] || "";
    const promptText = cameraPrompt.trim() || "Describe what is visible in this camera snapshot.";
    closeCameraModal();
    await sendText(promptText, {
      filename: `camera-${Date.now()}.jpg`,
      contentBase64: base64,
      previewUrl: dataUrl,
    });
  }

  function openSettings() {
    setSettingsUrl(backendUrl);
    setSettingsToken(token);
    setSettingsAuthMode(authMode);
    setAgentsOpen(false);
    setSettingsOpen(true);
    refreshHealthInfo();
    refreshIntegrations();
    refreshMics();
  }

  function closeSettings() {
    setSettingsOpen(false);
    setAgentsOpen(false);
  }

  function saveSettings(event) {
    event.preventDefault();
    try {
      applyConnection(settingsUrl, settingsToken, settingsAuthMode, rememberToken);
      closeSettings();
    } catch (cause) {
      setError(cause.message || "Enter a valid backend URL.");
    }
  }

  function connectInline(event) {
    event.preventDefault();
    try {
      applyConnection(inlineUrl, inlineToken, "token", rememberToken);
    } catch (cause) {
      setError(cause.message || "Enter a valid backend URL.");
    }
  }

  async function updateDesktopSetting(patch) {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      const response = await fetch(`${normalizedUrl}/desktop/settings`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not update desktop setting.");
      setDesktopStatus(payload);
      setError("");
      if (payload.reconnect_url && isLoopbackHost(window.location.hostname || "localhost")) {
        setCopiedNotice("Switching bridge protocol cleanly...");
        setTimeout(() => {
          window.location.assign(payload.reconnect_url);
        }, 700);
      }
    } catch (cause) {
      setError(cause.message || "Desktop setting update failed.");
    }
  }

  async function selectDesktopMic(rawValue) {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      const deviceId = rawValue === "" ? null : Number(rawValue);
      const response = await fetch(`${normalizedUrl}/desktop/mics`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
        body: JSON.stringify({ device_id: Number.isNaN(deviceId) ? null : deviceId }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not switch microphone.");
      setMicsInfo(payload);
      refreshDesktopStatus(bearer);
      showNotice("Microphone updated for NOVA voice wake.");
      setError("");
    } catch (cause) {
      setError(cause.message || "Microphone switch failed.");
    }
  }

  async function wakeDesktopOrb() {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      const response = await fetch(`${normalizedUrl}/desktop/orb/wake`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}` },
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.detail || "Could not open NOVA Orb.");
      refreshDesktopStatus(bearer);
      showNotice("NOVA Orb listening — speak now!");
    } catch (cause) {
      setError(cause.message || "Could not wake NOVA Orb.");
    }
  }

  async function startOllamaFromUi() {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      const response = await fetch(`${normalizedUrl}/desktop/ollama/start`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}` },
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not start Ollama.");
      setDesktopStatus(payload);
      if (payload.message) showNotice(payload.message);
    } catch (cause) {
      setError(cause.message || "Failed to launch Ollama.");
    }
  }

  async function openPhoneConnect() {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      setPhoneLoading(true);
      setPhoneConnectOpen(true);
      const response = await fetch(`${normalizedUrl}/desktop/phone-connect`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}` },
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not prepare Phone Connect.");
      setPhoneQr(payload);
      setPhoneQrMode("lan");
      refreshDesktopStatus(bearer);
    } catch (cause) {
      setError(cause.message || "Could not generate phone QR code.");
      setPhoneConnectOpen(false);
    } finally {
      setPhoneLoading(false);
    }
  }

  async function triggerMorningBriefing() {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      setBriefingLoading(true);
      const response = await fetch(`${normalizedUrl}/desktop/briefing`, {
        headers: { Authorization: `Bearer ${bearer}` },
        cache: "no-store",
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load morning briefing.");
      const briefingText = String(payload.briefing || "").trim();
      if (briefingText) {
        setMessages((prev) => [
          ...prev,
          { role: "user", text: "/briefing", time: timestamp() },
          { role: "nova", text: briefingText, time: timestamp() },
        ]);
        if (speakReplies) speakText(briefingText);
        setSettingsOpen(false);
      }
      setError("");
    } catch (cause) {
      setError(cause.message || "Could not run morning briefing.");
    } finally {
      setBriefingLoading(false);
    }
  }

  async function connectGoogleWorkspace() {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      setIntegrationsLoading(true);
      const response = await fetch(`${normalizedUrl}/desktop/integrations/google-connect`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}` },
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not connect Google account.");
      setIntegrationsInfo(payload);
      setError("");
      showNotice("Google Gmail & Calendar connected.");
    } catch (cause) {
      setError(cause.message || "Google connection failed.");
    } finally {
      setIntegrationsLoading(false);
    }
  }

  function showNotice(text) {
    setCopiedNotice(text);
    setTimeout(() => setCopiedNotice(""), 2400);
  }

  async function runControl(action, value = "") {
    if (thinking) return;
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      const response = await fetch(`${normalizedUrl}/control`, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
        body: JSON.stringify({ action, value, session_id: sessionId }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || `Control returned ${response.status}`);
      setSessionInfo(payload);
      if (payload.model) setModel(payload.model);
      if (payload.primary_provider === "gemini" && payload.gemini_model) {
        setModelDraft(payload.gemini_model);
      } else if (payload.ollama_model) {
        setModelDraft(payload.ollama_model);
      }
      setError("");
    } catch (cause) {
      setError(cause.message || "Could not update NOVA session.");
    }
  }

  async function startNewChat() {
    if (thinking) return;
    skipHydrateRef.current = true;
    setMessages([]);
    setError("");
    const previousSessionId = sessionId;
    const created = newSessionId();
    sessionStorage.setItem("nova-chat-session", created);
    setSessionId(created);
    if (sessionInfo) {
      try {
        const bearer = await getBearerToken();
        if (bearer) {
          await fetch(`${normalizedUrl}/control`, {
            method: "POST",
            headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
            body: JSON.stringify({ action: "reset_chat", value: "", session_id: previousSessionId }),
          });
          refreshHistory(bearer);
        }
      } catch {}
    }
    textareaRef.current?.focus();
  }

  async function logout() {
    try {
      anonymousSignInStarted.current = false;
      setAuthReady(false);
      await signOut(auth);
      setMessages([]);
      setModel("");
      setSessionInfo(null);
    } catch (cause) {
      setError(cause.message || "Sign-out failed.");
    }
  }

  async function handleImagePick(event) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) {
      setError("Images must be 10 MB or smaller.");
      return;
    }
    try {
      const buffer = await file.arrayBuffer();
      const base64 = arrayBufferToBase64(buffer);
      const previewUrl = `data:${file.type || "image/png"};base64,${base64}`;
      setPendingImage({ filename: file.name, contentBase64: base64, previewUrl });
      setError("");
      textareaRef.current?.focus();
    } catch {
      setError("Could not read that image.");
    }
  }

  function stopResponse() {
    if (!thinkingRef.current && !requestAbortRef.current) return;
    cancelNonceRef.current += 1;
    if (requestAbortRef.current) {
      requestAbortRef.current.abort();
      requestAbortRef.current = null;
    }
    stopSpeaking();
    thinkingRef.current = false;
    setThinking(false);
    const activeStreamId = streamMsgIdRef.current;
    streamMsgIdRef.current = null;
    setMessages((items) => {
      if (activeStreamId) {
        let updated = false;
        const mapped = items.map((entry) => {
          if (entry.streamId !== activeStreamId) return entry;
          updated = true;
          const partial = (entry.text || "").trim();
          return {
            ...entry,
            text: partial ? `${partial}\n\n_(Stopped)_` : "Response stopped.",
            streaming: false,
          };
        });
        if (updated) return mapped;
      }
      return [
        ...items,
        {
          role: "nova",
          text: "Response stopped.",
          time: timestamp(),
        },
      ];
    });
    getBearerToken()
      .then((bearer) => {
        if (!bearer) return;
        fetch(`${normalizedUrl}/control`, {
          method: "POST",
          headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
          body: JSON.stringify({ action: "stop", value: "", session_id: sessionId }),
        }).catch(() => {});
      })
      .catch(() => {});
    setTimeout(() => textareaRef.current?.focus(), 0);
  }

  stopResponseRef.current = stopResponse;

  async function sendText(rawText, overrideImage = null) {
    const message = rawText.trim();
    const image = overrideImage || pendingImage;
    if ((!message && !image) || thinking) return;
    const startedAt = performance.now();
    const myNonce = cancelNonceRef.current;
    let abortController = null;
    const streamId = `stream-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    try {
      const bearer = await getBearerToken();
      if (usingFirebase && !firebaseUser) {
        setError("NOVA is starting a guest session. Try again in a moment.");
        return;
      }
      if (!bearer) {
        setError("Add your NOVA access token to connect first.");
        openSettings();
        return;
      }
      setError("");
      setPaletteOpen(false);
      if (window.innerWidth <= 900) setSidebarOpen(false);
      const displayMessage = image
        ? message || `Analyze image: ${image.filename}`
        : message;
      setMessages((items) => [
        ...items,
        {
          role: "user",
          text: displayMessage,
          time: timestamp(),
          imagePreview: image?.previewUrl || "",
          imageName: image?.filename || "",
        },
      ]);
      setDraft("");
      if (!overrideImage && image) setPendingImage(null);
      abortController = new AbortController();
      requestAbortRef.current = abortController;
      thinkingRef.current = true;
      setThinking(true);

      streamMsgIdRef.current = streamId;
      setMessages((items) => [
        ...items,
        {
          role: "nova",
          text: "",
          time: timestamp(),
          streamId,
          streaming: true,
        },
      ]);
      const endpoint = image ? `${normalizedUrl}/vision/stream` : `${normalizedUrl}/chat/stream`;
      const payloadBody = image
        ? {
            filename: image.filename,
            content_base64: image.contentBase64,
            prompt: message || "Describe what is in this image.",
            session_id: sessionId,
            prefer_local: !visionFastMode,
          }
        : { message, session_id: sessionId };
      const response = await fetch(endpoint, {
        method: "POST",
        headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
        body: JSON.stringify(payloadBody),
        signal: abortController.signal,
      });
      if (!response.ok) {
        let detail = `API returned ${response.status}`;
        try {
          const errPayload = await response.json();
          detail = errPayload.detail || detail;
        } catch {}
        throw new Error(detail);
      }

      let streamedText = "";
      let spokenCursor = "";
      let finalReply = "";
      let doneModel = "";
      let doneStopped = false;
      if (speakReplies) stopSpeaking();
      const reader = response.body?.getReader?.();
      if (reader) {
        const decoder = new TextDecoder();
        let buffer = "";
        while (true) {
          const { value, done } = await reader.read();
          if (abortController.signal.aborted || myNonce !== cancelNonceRef.current) break;
          if (value) {
            buffer += decoder.decode(value, { stream: !done });
            let nl = buffer.indexOf("\n");
            while (nl !== -1) {
              const line = buffer.slice(0, nl).trim();
              buffer = buffer.slice(nl + 1);
              if (line) {
                try {
                  const evt = JSON.parse(line);
                  if (evt.type === "token" && typeof evt.text === "string" && evt.text) {
                    streamedText += evt.text;
                    if (speakReplies) {
                      spokenCursor += evt.text;
                      const ready = splitSpeakableSentences(spokenCursor, false);
                      spokenCursor = ready.rest;
                      ready.sentences.forEach((sentence) => enqueueSpeech(sentence));
                    }
                    const snapshot = streamedText;
                    setMessages((items) =>
                      items.map((entry) =>
                        entry.streamId === streamId ? { ...entry, text: snapshot } : entry,
                      ),
                    );
                  } else if (evt.type === "done") {
                    finalReply = typeof evt.reply === "string" ? evt.reply : streamedText;
                    doneModel = evt.model || "";
                    doneStopped = Boolean(evt.stopped);
                  }
                } catch {}
              }
              nl = buffer.indexOf("\n");
            }
          }
          if (done) break;
        }
        const leftover = buffer.trim();
        if (leftover) {
          try {
            const evt = JSON.parse(leftover);
            if (evt.type === "done") {
              finalReply = typeof evt.reply === "string" ? evt.reply : streamedText;
              doneModel = evt.model || "";
              doneStopped = Boolean(evt.stopped);
            }
          } catch {}
        }
      } else {
        const textBody = await response.text();
        textBody.split("\n").forEach((rawLine) => {
          const cleanLine = rawLine.trim();
          if (!cleanLine) return;
          try {
            const evt = JSON.parse(cleanLine);
            if (evt.type === "token" && evt.text) streamedText += evt.text;
            if (evt.type === "done") {
              finalReply = evt.reply || streamedText;
              doneModel = evt.model || "";
              doneStopped = Boolean(evt.stopped);
            }
          } catch {}
        });
      }

      if (abortController.signal.aborted || myNonce !== cancelNonceRef.current) return;
      const resolvedReply = (finalReply || streamedText || "Response stopped.").trim();
      const elapsedSeconds = ((performance.now() - startedAt) / 1000).toFixed(2);
      if (doneModel) setModel(doneModel);
      setMessages((items) =>
        items.map((entry) =>
          entry.streamId === streamId
            ? {
                ...entry,
                text: doneStopped && !streamedText ? "Response stopped." : resolvedReply,
                latency: `${elapsedSeconds}s`,
                streaming: false,
              }
            : entry,
        ),
      );
      if (speakReplies && !doneStopped) {
        if (streamedText) {
          const remaining = splitSpeakableSentences(spokenCursor, true);
          remaining.sentences.forEach((sentence) => enqueueSpeech(sentence));
        } else {
          speakText(resolvedReply);
        }
      }

      refreshSessionInfo(bearer);
      refreshHistory(bearer);
    } catch (cause) {
      if (
        cause?.name === "AbortError" ||
        abortController?.signal.aborted ||
        myNonce !== cancelNonceRef.current
      ) {
        return;
      }
      setMessages((items) => items.filter((entry) => entry.streamId !== streamId || Boolean(entry.text)));
      setError(describeFetchError(cause, normalizedUrl));
      if (cause.message?.includes("sign in") || cause.message?.includes("not invited")) {
        setConnection("Sign in required");
      } else if (cause instanceof TypeError || /failed to fetch/i.test(cause.message || "")) {
        setConnection("Offline");
      }
    } finally {
      if (streamMsgIdRef.current === streamId) {
        streamMsgIdRef.current = null;
      }
      if (abortController && requestAbortRef.current === abortController) {
        requestAbortRef.current = null;
      }
      if (myNonce === cancelNonceRef.current) {
        thinkingRef.current = false;
        setThinking(false);
        textareaRef.current?.focus();
      }
    }
  }

  sendTextRef.current = sendText;

  async function togglePushToTalk() {
    const canUseBackendVoice = Boolean(
      desktopStatus?.desktop_runtime || isLoopbackHost(window.location.hostname || "localhost"),
    );
    if (canUseBackendVoice && !usingFirebase) {
      if (listening) return;
      stopSpeaking();
      setError("");
      setListening(true);
      try {
        const bearer = await getBearerToken();
        if (!bearer) {
          throw new Error("Connect to NOVA before using voice input.");
        }
        const response = await fetch(`${normalizedUrl}/voice/listen`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${bearer}`,
          },
          body: JSON.stringify({ max_seconds: 8, silence_seconds: 1.1 }),
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(payload.detail || "Could not recognize speech.");
        }
        const spoken = String(payload.transcript || "").trim();
        if (spoken) {
          setDraft(spoken);
          sendTextRef.current?.(spoken);
        } else {
          setError("Didn't catch clear speech — try speaking closer to your mic.");
        }
      } catch (cause) {
        setError(cause?.message || "Offline speech recognition failed.");
      } finally {
        setListening(false);
      }
      return;
    }

    if (!SpeechRecognitionApi) {
      setError("Voice input requires Edge or Chrome speech recognition support.");
      return;
    }
    if (listening) {
      try {
        pttRecognitionRef.current?.stop();
      } catch {}
      setListening(false);
      return;
    }
    if (handsFree) setHandsFree(false);
    stopSpeaking();
    setError("");
    const recognition = new SpeechRecognitionApi();
    recognition.lang = navigator.language || "en-US";
    recognition.interimResults = true;
    recognition.continuous = false;
    let finalText = "";
    recognition.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const piece = event.results[i][0]?.transcript || "";
        if (event.results[i].isFinal) {
          finalText += (finalText ? " " : "") + piece;
        } else {
          interim += piece;
        }
      }
      setDraft((finalText || interim).trim());
    };
    recognition.onerror = (event) => {
      setListening(false);
      if (event.error !== "aborted" && event.error !== "no-speech") {
        setError(`Voice input error: ${event.error}`);
      }
    };
    recognition.onend = () => {
      setListening(false);
      pttRecognitionRef.current = null;
      const spoken = finalText.trim();
      if (spoken) sendTextRef.current?.(spoken);
    };
    pttRecognitionRef.current = recognition;
    setListening(true);
    recognition.start();
  }

  useEffect(() => {
      if (!handsFree || !SpeechRecognitionApi || !readyToChat) {
        setBrowserAwake(false);
      try {
        handsFreeRecognitionRef.current?.stop();
      } catch {}
      handsFreeRecognitionRef.current = null;
      return undefined;
    }

    let active = true;
    const recognition = new SpeechRecognitionApi();
    recognition.lang = navigator.language || "en-US";
    recognition.interimResults = true;
    recognition.continuous = true;

    const sleepTimer = setInterval(() => {
      if (awaitingWakeUntilRef.current > 0 && Date.now() > awaitingWakeUntilRef.current) {
        awaitingWakeUntilRef.current = 0;
        setBrowserAwake(false);
        setWakeCaption("What's on your mind?");
      }
    }, 500);

    recognition.onresult = (event) => {
      if (!active) return;
      const latest = event.results[event.results.length - 1];
      const transcript = (latest?.[0]?.transcript || "").trim();
      if (!transcript) return;

      // True barge-in: stop speaking/thinking immediately on stop phrase or fresh wake command
      if (speakingRef.current || thinkingRef.current) {
        if (isBargeInStopPhrase(transcript)) {
          stopSpeaking();
          if (thinkingRef.current) stopResponseRef.current?.();
          showNotice("Interrupted voice playback.");
          return;
        }
        if (latest?.isFinal && !isLikelyEcho(transcript, lastSpokenTextRef.current)) {
          const interruptWake = extractWakeCommand(transcript);
          if (interruptWake) {
            stopSpeaking();
            if (thinkingRef.current) stopResponseRef.current?.();
            awaitingWakeUntilRef.current = Date.now() + 14_000;
            setBrowserAwake(true);
            setWakeCaption(interruptWake);
            setTimeout(() => {
              if (active) sendTextRef.current?.(interruptWake);
            }, 90);
          }
        }
        return;
      }

      if (!latest?.isFinal) {
        if (Date.now() <= awaitingWakeUntilRef.current) {
          setWakeCaption(`"${transcript}"`);
        }
        return;
      }
      const wakeCommand = extractWakeCommand(transcript);
      if (wakeCommand !== null) {
        if (isSleepPhrase(wakeCommand)) {
          awaitingWakeUntilRef.current = 0;
          setBrowserAwake(false);
          setWakeCaption("What's on your mind?");
          return;
        }
        awaitingWakeUntilRef.current = Date.now() + 14_000;
        setBrowserAwake(true);
        if (wakeCommand) {
          setWakeCaption(wakeCommand);
          sendTextRef.current?.(wakeCommand);
        } else {
          setWakeCaption("What's on your mind?");
          if (speakReplies) speakText("Yes?");
        }
        return;
      }
      if (Date.now() <= awaitingWakeUntilRef.current) {
        if (isSleepPhrase(transcript)) {
          awaitingWakeUntilRef.current = 0;
          setBrowserAwake(false);
          setWakeCaption("What's on your mind?");
          return;
        }
        awaitingWakeUntilRef.current = Date.now() + 14_000;
        setWakeCaption(transcript);
        sendTextRef.current?.(transcript);
      }
    };

    recognition.onerror = (event) => {
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        active = false;
        setHandsFree(false);
        setBrowserAwake(false);
        setError("Microphone permission was denied for hands-free mode.");
      }
    };

    recognition.onend = () => {
      if (!active) return;
      setTimeout(() => {
        if (!active) return;
        try {
          recognition.start();
        } catch {}
      }, 250);
    };

    handsFreeRecognitionRef.current = recognition;
    try {
      recognition.start();
    } catch {}

    return () => {
      active = false;
      clearInterval(sleepTimer);
      setBrowserAwake(false);
      try {
        recognition.stop();
      } catch {}
      handsFreeRecognitionRef.current = null;
    };
  }, [handsFree, readyToChat, speakReplies, speakText, stopSpeaking]);

  function handleComposerKeyDown(event) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!thinking) sendText(draft);
    }
  }

  async function copyReply(text, index) {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedIndex(index);
      setTimeout(() => setCopiedIndex((cur) => (cur === index ? -1 : cur)), 1400);
    } catch {
      setError("Could not copy to clipboard.");
    }
  }

  async function downloadSharedFile(share) {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      const response = await fetch(
        `${normalizedUrl}/shares/${encodeURIComponent(share.share_id)}/download?session_id=${encodeURIComponent(sessionId)}`,
        { headers: { Authorization: `Bearer ${bearer}` } },
      );
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload.detail || `Download failed (${response.status})`);
      }
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = share.filename;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (cause) {
      setError(cause.message || "Could not download shared file.");
    }
  }

  async function dismissSharedFile(shareId) {
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      await fetch(
        `${normalizedUrl}/shares/${encodeURIComponent(shareId)}?session_id=${encodeURIComponent(sessionId)}`,
        { method: "DELETE", headers: { Authorization: `Bearer ${bearer}` } },
      );
      refreshSessionInfo(bearer);
    } catch (cause) {
      setError(cause.message || "Could not remove shared file.");
    }
  }

  async function handleFileUpload(event) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || uploadingFile) return;
    if (file.size > 10 * 1024 * 1024) {
      setError("Uploads are capped at 10 MB.");
      return;
    }
    try {
      const bearer = await getBearerToken();
      if (!bearer) return;
      setUploadingFile(true);
      setUploadStatus("");
      setError("");
      const buffer = await file.arrayBuffer();
      const response = await fetch(
        `${normalizedUrl}/files/upload?session_id=${encodeURIComponent(sessionId)}`,
        {
          method: "POST",
          headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
          body: JSON.stringify({
            filename: file.name,
            content_base64: arrayBufferToBase64(buffer),
          }),
        },
      );
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || `Upload failed (${response.status})`);
      setUploadStatus(`Sent '${payload.filename}' to laptop (${payload.path}).`);
    } catch (cause) {
      setError(cause.message || "File upload failed.");
    } finally {
      setUploadingFile(false);
    }
  }

  const paletteActions = (() => {
    const items = [
      ...STARTER_PROMPTS.map((item) => ({
        title: item.label,
        hint: item.prompt,
        run: () => sendText(item.prompt),
      })),
      {
        title: "Take Screenshot & Share to Phone",
        hint: "screenshot and share to phone",
        run: () => sendText("take a screenshot and share to phone"),
      },
      {
        title: "Diagnose Codebase & Tests",
        hint: "/code diagnose",
        run: () => sendText("/code diagnose"),
      },
      {
        title: "Open Live Camera Vision",
        hint: "Capture snapshot with webcam/phone camera",
        run: () => openCameraModal(),
      },
      {
        title: "List Due Reminders",
        hint: "/reminders list",
        run: () => sendText("/reminders list"),
      },
      {
        title: "New Chat Thread",
        hint: "Reset current session",
        run: () => startNewChat(),
      },
      {
        title: `Switch Theme (${theme === "dark" ? "Light" : "Dark"})`,
        hint: "Appearance",
        run: () => setTheme((t) => (t === "dark" ? "light" : "dark")),
      },
      {
        title: "Toggle Laptop <-> Phone Files Drawer",
        hint: "Share & upload files",
        run: () => setActiveDrawer((d) => (d === "files" ? "" : "files")),
      },
      {
        title: "Agents & Settings",
        hint: "Settings & agent model controls",
        run: () => openSettings(),
      },
    ];
    if (desktopStatus && !presentationMode) {
      items.push({
        title: "Morning Briefing",
        hint: "Weather, today's schedule, due reminders & Gmail",
        run: () => triggerMorningBriefing(),
      });
      items.push({
        title: desktopStatus.ollama_running ? "Local AI Engine Running" : "Start Local AI Engine",
        hint: "Local AI daemon",
        run: () => startOllamaFromUi(),
      });
    }
    const q = paletteQuery.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (i) => i.title.toLowerCase().includes(q) || i.hint.toLowerCase().includes(q),
    );
  })();

  const rootState = thinking ? "thinking" : listening || handsFree ? "listening" : "idle";
  const statusDotClass =
    connection === "Connected" ? "good" : connection === "Connecting" || pairing ? "" : "bad";

  return (
    <div className="studio-root" data-state={rootState}>
      <div className="ambient-backdrop" aria-hidden="true">
        <div className="ambient-glow ambient-glow-1" />
        <div className="ambient-glow ambient-glow-2" />
      </div>

      <div
        className={`sidebar-backdrop ${sidebarOpen ? "open" : ""}`}
        onClick={() => setSidebarOpen(false)}
      />

      <aside className={`sidebar ${sidebarOpen ? "" : "collapsed"}`} aria-label="NOVA Studio Sidebar">
        <div className="brand-row">
          <div className="brand-identity">
            <span className="brand-orb-mini" aria-hidden="true" />
            <div className="brand-text">
              <div className="brand-title">
                <span>NOVA</span>
                <span className="studio-tag">STUDIO</span>
              </div>
              <span className="conn-line">
                <i className={`status-dot ${statusDotClass}`} />
                {pairing ? "Pairing..." : connection}
              </span>
            </div>
          </div>
          <button
            type="button"
            className="btn-icon"
            aria-label="Hide sidebar"
            onClick={() => setSidebarOpen(false)}
          >
            ✕
          </button>
        </div>

        <div className="sidebar-actions-top">
          <button
            type="button"
            className="btn-primary-pill"
            onClick={startNewChat}
            disabled={thinking || !messages.length}
          >
            + New Thread
          </button>
          <button
            type="button"
            className="btn-glass cmd-k-trigger"
            onClick={() => {
              setPaletteQuery("");
              setPaletteOpen(true);
            }}
            title="Open Command Palette (Ctrl+K)"
          >
            ⌘K
          </button>
        </div>

        {!presentationMode && (
          <section className="side-card" aria-label="Conversation History">
            <div className="side-card-head">
              <span>Chat History</span>
              {historyLoading ? (
                <span>Loading...</span>
              ) : (
                <span>{historySessions.length} saved</span>
              )}
            </div>
            {historySessions.length === 0 ? (
              <span className="history-empty">
                Conversations auto-save here so you can reopen older chats anytime.
              </span>
            ) : (
              <div className="history-list">
                {historySessions.map((item) => {
                  const isActive = item.thread_key && item.thread_key === sessionId;
                  return (
                    <div
                      key={item.id}
                      className={`history-row ${isActive ? "active" : ""}`}
                    >
                      <button
                        type="button"
                        className="history-select-btn"
                        onClick={() => loadHistorySession(item)}
                        title={item.preview || item.name}
                      >
                        <span className="history-title">{item.name}</span>
                        <span className="history-meta">
                          {item.turn_count} msgs · {formatHistoryTime(item.updated_at)}
                        </span>
                      </button>
                      <button
                        type="button"
                        className="history-del-btn"
                        aria-label={`Delete conversation ${item.name}`}
                        title="Delete chat"
                        onClick={(e) => deleteHistorySession(e, item)}
                      >
                        ✕
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        )}

        {desktopStatus && !presentationMode && (
          <section className="side-card" aria-label="Zero-Click PC Controls">
            <div className="side-card-head">
              <span>Zero-Click PC</span>
            </div>
            <div className="toggle-list">
              <div className="toggle-row">
                <div>
                  Start with Windows
                  <span className="toggle-row-sub">Tray daemon on login</span>
                </div>
                <button
                  type="button"
                  aria-label="Toggle start with Windows"
                  className={`pill-switch ${desktopStatus.auto_start_windows ? "on" : ""}`}
                  onClick={() =>
                    updateDesktopSetting({ auto_start_windows: !desktopStatus.auto_start_windows })
                  }
                />
              </div>
              <div className="toggle-row">
                <div>
                  Auto-Start Local AI
                  <span className="toggle-row-sub">Boot local engine quietly</span>
                </div>
                <button
                  type="button"
                  aria-label="Toggle auto-start Ollama"
                  className={`pill-switch ${desktopStatus.auto_start_ollama ? "on" : ""}`}
                  onClick={() =>
                    updateDesktopSetting({ auto_start_ollama: !desktopStatus.auto_start_ollama })
                  }
                />
              </div>
              {desktopStatus.desktop_runtime && (
                <>
                  <div className="toggle-row">
                    <div>
                      PC "Hey NOVA" Wake
                      <span className="toggle-row-sub">
                        {desktopStatus.hands_free_running
                          ? `Listening · Mic level ${desktopStatus.live_mic_level ?? 0}%`
                          : "Idle"}
                      </span>
                    </div>
                    <button
                      type="button"
                      aria-label="Toggle PC Hey NOVA wake"
                      className={`pill-switch ${desktopStatus.auto_start_hands_free ? "on" : ""}`}
                      onClick={() =>
                        updateDesktopSetting({
                          auto_start_hands_free: !desktopStatus.auto_start_hands_free,
                        })
                      }
                    />
                  </div>
                  <div style={{ display: "flex", gap: "6px", alignItems: "center" }}>
                    <button
                      type="button"
                      className="btn-glass small"
                      style={{ flex: 1 }}
                      onClick={wakeDesktopOrb}
                    >
                      Wake Orb Now
                    </button>
                    <button
                      type="button"
                      className="btn-glass small"
                      onClick={() => {
                        refreshMics();
                        openSettings();
                      }}
                    >
                      Pick Mic
                    </button>
                  </div>
                </>
              )}
              <div className="toggle-row">
                <div>
                  LAN + Phone HTTPS
                  <span className="toggle-row-sub">Open on Pixel over Wi-Fi</span>
                </div>
                <button
                  type="button"
                  aria-label="Toggle LAN Phone HTTPS"
                  className={`pill-switch ${desktopStatus.lan_mode ? "on" : ""}`}
                  onClick={() => updateDesktopSetting({ lan_mode: !desktopStatus.lan_mode })}
                />
              </div>
              {desktopStatus.lan_mode && desktopStatus.lan_url && (
                <div className="lan-badge-box">
                  <code title={desktopStatus.lan_url}>{desktopStatus.lan_url}</code>
                  <button
                    type="button"
                    className="btn-glass small"
                    onClick={() => {
                      navigator.clipboard?.writeText(desktopStatus.lan_url);
                      showNotice("Copied Phone LAN URL!");
                    }}
                  >
                    Copy
                  </button>
                </div>
              )}
              {isLoopbackHost(window.location.hostname || "localhost") && (
                <button
                  type="button"
                  className="btn-primary-pill"
                  style={{ marginTop: "4px", height: "34px", fontSize: "0.8rem" }}
                  onClick={openPhoneConnect}
                >
                  Connect Phone (QR)
                </button>
              )}
            </div>
          </section>
        )}

        <section className="side-card" aria-label="Browser Voice">
          <div className="side-card-head">
            <span>Voice &amp; Audio</span>
            {speaking && (
              <button type="button" className="btn-glass small active" onClick={stopSpeaking}>
                Stop Audio
              </button>
            )}
          </div>
          <div className="toggle-list">
            {speechSynthesisSupported && (
              <div className="toggle-row">
                <span>Speak Replies Aloud</span>
                <button
                  type="button"
                  aria-label="Toggle speak replies aloud"
                  className={`pill-switch ${speakReplies ? "on" : ""}`}
                  onClick={() => {
                    if (speakReplies) stopSpeaking();
                    setSpeakReplies((v) => !v);
                  }}
                />
              </div>
            )}
            {SpeechRecognitionApi && !desktopStatus?.desktop_runtime && (
              <div className="toggle-row">
                <span>Browser "Hey NOVA"</span>
                <button
                  type="button"
                  aria-label="Toggle browser Hey NOVA"
                  className={`pill-switch ${handsFree ? "on" : ""}`}
                  onClick={() => {
                    if (!readyToChat) {
                      setError("Connect to NOVA before enabling voice wake.");
                      return;
                    }
                    setHandsFree((v) => !v);
                  }}
                />
              </div>
            )}
          </div>
        </section>

        <section className="side-card" aria-label="Quick Actions">
          <div className="side-card-head">
            <span>Quick Tools</span>
          </div>
          <div className="quick-grid">
            <button
              type="button"
              className="quick-tile"
              disabled={!readyToChat || thinking || presentationMode}
              onClick={() => sendText("/see Describe what is on my screen right now")}
            >
              Screen Vision
              <span>/see</span>
            </button>
            <button
              type="button"
              className="quick-tile"
              disabled={!readyToChat || thinking || presentationMode}
              onClick={() => sendText("take a screenshot and share to phone")}
            >
              Screenshot
              <span>Share to phone</span>
            </button>
            <button
              type="button"
              className="quick-tile"
              disabled={!readyToChat || thinking || presentationMode}
              onClick={() => sendText("read clipboard")}
            >
              Clipboard
              <span>Read PC clip</span>
            </button>
            <button
              type="button"
              className="quick-tile"
              disabled={!readyToChat || thinking || presentationMode}
              onClick={() => sendText("/reminders list")}
            >
              Reminders
              <span>Check schedule</span>
            </button>
            {!presentationMode && (
              <button
                type="button"
                className={`quick-tile ${sharedFiles.length ? "has-badge" : ""}`}
                onClick={() => setActiveDrawer((d) => (d === "files" ? "" : "files"))}
              >
                Phone Bridge
                <span>{sharedFiles.length} queued</span>
              </button>
            )}
            <button
              type="button"
              className="quick-tile"
              onClick={() => setActiveDrawer((d) => (d === "skills" ? "" : "skills"))}
            >
              Skills
              <span>{sessionInfo?.skills?.length || 18} active</span>
            </button>
            <button
              type="button"
              className="quick-tile"
              onClick={openSettings}
            >
              Settings
              <span>Agents &amp; link</span>
            </button>
          </div>
        </section>
      </aside>

      <main className="workspace">
        <header className="hud-bar">
          <div className="hud-left">
            {!sidebarOpen && (
              <button
                type="button"
                className="btn-icon"
                aria-label="Open sidebar"
                onClick={() => setSidebarOpen(true)}
              >
                ☰
              </button>
            )}
            <span className="hud-pill">
              <i className={`status-dot ${statusDotClass}`} />
              <strong>NOVA</strong>
              <span className="hide-sm">· {pairing ? "Pairing..." : connection}</span>
            </span>
            {(listening || handsFree || desktopStatus?.hands_free_running) && (
              <span className="hud-pill hud-orb-pill hide-sm">
                ● {listening ? "Listening..." : '"Hey NOVA" Ready'}
              </span>
            )}
            {copiedNotice && <span className="hud-pill hide-sm">{copiedNotice}</span>}
          </div>

          <div className="hud-right">
            <button
              type="button"
              className="btn-glass small hide-sm"
              onClick={() => {
                setPaletteQuery("");
                setPaletteOpen(true);
              }}
            >
              ⌘K Actions
            </button>
            <button
              type="button"
              className="btn-icon"
              aria-label="Toggle theme"
              onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
              title="Toggle Dark / Light theme"
            >
              {theme === "dark" ? "☀" : "☾"}
            </button>
            {usingFirebase && firebaseUser && (
              <button type="button" className="btn-glass small" onClick={logout}>
                Reset guest
              </button>
            )}
            <button
              type="button"
              className="btn-icon"
              aria-label="Settings and Agents"
              onClick={openSettings}
              title="Settings & Agents"
            >
              ⚙
            </button>
          </div>
        </header>

        {desktopAlerts.map((alertText, i) => (
          <div className="workspace-banner alert" role="status" key={`alert-${i}`}>
            <span>{alertText}</span>
            <button
              type="button"
              className="btn-glass small"
              onClick={() => setDesktopAlerts((list) => list.filter((_, idx) => idx !== i))}
            >
              Dismiss
            </button>
          </div>
        ))}

        {error && (
          <div className="workspace-banner error" role="alert">
            <span>{error}</span>
            <div style={{ display: "flex", gap: "8px" }}>
              {connection === "Offline" && (
                <button
                  type="button"
                  className="btn-glass small"
                  onClick={() => setReconnectTick((t) => t + 1)}
                >
                  Reconnect
                </button>
              )}
              <button type="button" className="btn-glass small" onClick={() => setError("")}>
                Dismiss
              </button>
            </div>
          </div>
        )}

        {activeDrawer === "files" && !presentationMode && (
          <section className="drawer-card" aria-label="Laptop and Phone File Bridge">
            <div className="drawer-header">
              <strong>Laptop ↔ Phone File Bridge</strong>
              <div style={{ display: "flex", gap: "8px" }}>
                <label className="btn-glass small" style={{ cursor: "pointer" }}>
                  {uploadingFile ? "Sending..." : "Upload File to Laptop"}
                  <input type="file" hidden disabled={uploadingFile} onChange={handleFileUpload} />
                </label>
                <button type="button" className="btn-glass small" onClick={() => setActiveDrawer("")}>
                  Close
                </button>
              </div>
            </div>
            {uploadStatus && <p style={{ margin: "0 0 8px", color: "var(--good)" }}>{uploadStatus}</p>}
            {sharedFiles.length === 0 ? (
              <p style={{ margin: 0, fontSize: "0.84rem", color: "var(--text-soft)" }}>
                No files queued yet. Ask NOVA: <code>share file README.md to my phone</code>
              </p>
            ) : (
              <ul className="shares-list">
                {sharedFiles.map((share) => (
                  <li className="share-row" key={share.share_id}>
                    <span>
                      <strong>{share.filename}</strong>{" "}
                      <small style={{ color: "var(--text-faint)" }}>
                        ({formatFileSize(share.size_bytes)})
                      </small>
                    </span>
                    <div style={{ display: "flex", gap: "6px" }}>
                      <button
                        type="button"
                        className="btn-glass small"
                        onClick={() => downloadSharedFile(share)}
                      >
                        Download
                      </button>
                      <button
                        type="button"
                        className="btn-glass small"
                        onClick={() => dismissSharedFile(share.share_id)}
                      >
                        Dismiss
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}

        {activeDrawer === "skills" && sessionInfo?.skills && (
          <section className="drawer-card" aria-label="Registered Skills">
            <div className="drawer-header">
              <strong>Active Local &amp; System Skills ({sessionInfo.skills.length})</strong>
              <button type="button" className="btn-glass small" onClick={() => setActiveDrawer("")}>
                Close
              </button>
            </div>
            <div className="skills-wrap">
              {sessionInfo.skills.map((skill) => (
                <span className="skill-chip" key={skill}>{skill}</span>
              ))}
            </div>
          </section>
        )}

        <div className="stream-scroll">
          <div className="stream-column" aria-live="polite">
            {!messages.length && (
              <section className="welcome-hero">
                <div className="nova-orb" aria-hidden="true" />
                <h1>How can NOVA help today?</h1>
                <p>
                  {usingFirebase
                    ? "Public NOVA demo running on your host PC."
                    : "Local-first voice, screen vision, laptop-phone file bridge, RAG docs, and approval-gated agents."}
                </p>

                {!readyToChat && !usingFirebase && !pairing && (
                  <form className="pair-card" onSubmit={connectInline}>
                    <strong style={{ fontSize: "0.9rem" }}>Connect once to your NOVA PC</strong>
                    <input
                      aria-label="Backend URL"
                      className="glass-input"
                      value={inlineUrl}
                      onChange={(e) => setInlineUrl(e.target.value)}
                      placeholder="http://127.0.0.1:8000"
                      required
                    />
                    <input
                      aria-label="NOVA access token"
                      className="glass-input"
                      type="password"
                      autoComplete="off"
                      value={inlineToken}
                      onChange={(e) => setInlineToken(e.target.value)}
                      placeholder="Paste NOVA_REMOTE_TOKEN from .env"
                      required
                    />
                    <label
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: "8px",
                        fontSize: "0.78rem",
                        color: "var(--text-soft)",
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={rememberToken}
                        onChange={(e) => setRememberToken(e.target.checked)}
                      />
                      Remember token on this device (zero-click next time)
                    </label>
                    <button type="submit" className="btn-primary-pill" style={{ flex: "none" }}>
                      Connect NOVA
                    </button>
                  </form>
                )}

                {readyToChat && (
                  <div className="bento-grid">
                    {STARTER_PROMPTS.slice(0, 6).map((item) => (
                      <button
                        key={item.label}
                        type="button"
                        className="bento-card"
                        onClick={() => sendText(item.prompt)}
                        disabled={thinking}
                      >
                        <span className="studio-tag">{item.badge}</span>
                        <span className="bento-title">{item.label}</span>
                        <span className="bento-desc">{item.prompt}</span>
                      </button>
                    ))}
                  </div>
                )}
              </section>
            )}

            {messages.map((item, index) => (
              <article className={`msg-row ${item.role}`} key={`${item.streamId || index}-${item.time}`}>
                <div className="msg-bubble">
                  <div className="msg-head">
                    <span className="msg-avatar-dot" aria-hidden="true" />
                    <strong>{item.role === "user" ? "You" : "NOVA"}</strong>
                    <span>{item.time}</span>
                    {item.latency && <span className="meta-chip">{item.latency}</span>}
                    <span className="msg-spacer" />
                    {item.streaming ? (
                      <button
                        type="button"
                        className="btn-glass small stop-inline-btn"
                        onClick={stopResponse}
                        aria-label="Stop generating response"
                      >
                        ■ Stop
                      </button>
                    ) : item.role === "nova" ? (
                      <button
                        type="button"
                        className="msg-action-btn"
                        onClick={() => copyReply(item.text, index)}
                      >
                        {copiedIndex === index ? "Copied" : "Copy"}
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="msg-action-btn"
                        onClick={() => setDraft(item.text)}
                      >
                        Reuse
                      </button>
                    )}
                  </div>
                  {item.imagePreview && (
                    <div className="msg-image-chip">
                      <img src={item.imagePreview} alt={item.imageName || "Attached image"} />
                      <span>{item.imageName}</span>
                    </div>
                  )}
                  {item.role === "nova" ? (
                    item.streaming && !item.text ? (
                      <p style={{ margin: 0, color: "var(--text-soft)" }}>
                        <span className="dots">Thinking<span>.</span><span>.</span><span>.</span></span>
                      </p>
                    ) : (
                      <FormattedReply text={item.text} onQuickSend={sendText} />
                    )
                  ) : (
                    <div className="reply-body"><p>{item.text}</p></div>
                  )}
                </div>
              </article>
            ))}

            {thinking && !messages.some((entry) => entry.streaming) && (
              <article className="msg-row nova">
                <div className="msg-bubble">
                  <div className="msg-head">
                    <span className="msg-avatar-dot" aria-hidden="true" />
                    <strong>NOVA</strong>
                    <span className="msg-spacer" />
                    <button
                      type="button"
                      className="btn-glass small stop-inline-btn"
                      onClick={stopResponse}
                      aria-label="Stop generating response"
                    >
                      ■ Stop
                    </button>
                  </div>
                  <p style={{ margin: 0, color: "var(--text-soft)" }}>
                    <span className="dots">Thinking<span>.</span><span>.</span><span>.</span></span>
                  </p>
                </div>
              </article>
            )}
            <div ref={endRef} />
          </div>
        </div>

        {pendingPlan && (
          <div className="workspace-banner alert" role="region" aria-label="Pending agent plan">
            <span>
              <strong>Agent Plan:</strong> {pendingPlan.goal} ({pendingPlan.remaining} step
              {pendingPlan.remaining === 1 ? "" : "s"} left)
            </span>
            <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn-glass small active"
                disabled={thinking}
                onClick={() => sendText("/approve")}
              >
                Approve All
              </button>
              <button
                type="button"
                className="btn-glass small"
                disabled={thinking}
                onClick={() => sendText("/approve step")}
              >
                Next Step
              </button>
              <button
                type="button"
                className="btn-glass small"
                disabled={thinking}
                onClick={() => sendText("/skip")}
              >
                Skip
              </button>
              <button
                type="button"
                className="btn-glass small"
                disabled={thinking}
                onClick={() => sendText("/cancel")}
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        <div className="composer-dock">
          {slashSuggestions.length > 0 && (
            <div className="slash-menu" role="listbox" aria-label="Slash commands">
              {slashSuggestions.map((item) => (
                <button
                  key={item.cmd}
                  type="button"
                  className="btn-glass small"
                  title={item.desc}
                  onClick={() => {
                    setDraft(item.cmd);
                    textareaRef.current?.focus();
                  }}
                >
                  <code>{item.cmd}</code>
                </button>
              ))}
            </div>
          )}

          <form
            className="composer-glass"
            onSubmit={(e) => {
              e.preventDefault();
              sendText(draft);
            }}
          >
            {pendingImage && (
              <div className="attached-preview">
                {pendingImage.previewUrl && (
                  <img src={pendingImage.previewUrl} alt={pendingImage.filename} />
                )}
                <span>{pendingImage.filename}</span>
                <button
                  type="button"
                  className="btn-glass small"
                  onClick={() => setPendingImage(null)}
                >
                  Remove
                </button>
              </div>
            )}

            <textarea
              ref={textareaRef}
              aria-label="Message NOVA"
              rows={2}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={handleComposerKeyDown}
              placeholder={
                readyToChat
                  ? pendingImage
                    ? "Ask a question about this image..."
                    : 'Ask NOVA anything or type "/" for commands (Enter to send)...'
                  : "Connecting to NOVA..."
              }
              maxLength={2000}
              disabled={!readyToChat}
            />

            <div className="composer-toolbar">
              <div className="composer-left">
                {!presentationMode && (
                  <>
                    <label className="btn-glass small" style={{ cursor: "pointer" }}>
                      + Image
                      <input
                        type="file"
                        accept="image/png,image/jpeg,image/webp,image/gif"
                        hidden
                        disabled={thinking || !readyToChat}
                        onChange={handleImagePick}
                      />
                    </label>
                    <button
                      type="button"
                      className="btn-glass small"
                      onClick={openCameraModal}
                      disabled={thinking || !readyToChat}
                      title="Live camera vision snapshot"
                    >
                      Camera
                    </button>
                  </>
                )}
                {(SpeechRecognitionApi || desktopStatus?.desktop_runtime || isLoopbackHost(window.location.hostname || "localhost")) && (
                  <button
                    type="button"
                    className={`btn-glass small ${listening ? "mic-pulse" : ""}`}
                    onClick={togglePushToTalk}
                    disabled={thinking || !readyToChat}
                    title="Offline voice command (local mic)"
                  >
                    {listening ? "Listening..." : "Mic"}
                  </button>
                )}
              </div>

              <div className="composer-right">
                <span style={{ fontSize: "0.72rem", color: "var(--text-faint)" }}>
                  {draft.length}/2000
                </span>
                {thinking ? (
                  <button
                    type="button"
                    className="send-circle stop-circle"
                    aria-label="Stop response"
                    title="Stop response (Esc)"
                    onClick={stopResponse}
                  >
                    ■
                  </button>
                ) : (
                  <button
                    type="submit"
                    className="send-circle"
                    aria-label="Send message"
                    disabled={(!draft.trim() && !pendingImage) || !readyToChat}
                  >
                    ↑
                  </button>
                )}
              </div>
            </div>
          </form>

          <p className="footer-hint">
            Local-first execution · Press <code>Ctrl+K</code> for Quick Actions ·{" "}
            {usingFirebase ? "Presentation sandbox active" : "Authenticated PC bridge"}
          </p>
        </div>
      </main>

      {cameraOpen && (
        <div
          className="modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeCameraModal();
          }}
        >
          <section className="glass-modal" role="dialog" aria-modal="true" aria-labelledby="camera-modal-title">
            <div className="drawer-header" style={{ marginBottom: 0 }}>
              <strong id="camera-modal-title">Live Camera Vision</strong>
              <div style={{ display: "flex", gap: "6px" }}>
                <button
                  type="button"
                  className="btn-glass small"
                  onClick={() => {
                    setVisionFastMode((prev) => {
                      const next = !prev;
                      localStorage.setItem("nova-vision-fast", String(next));
                      return next;
                    });
                  }}
                  title="Switch between Fast Cloud (~2-3s, auto-fallback offline) and Offline Local vision"
                >
                  {visionFastMode ? "Speed: Fast (~2s)" : "Mode: Offline"}
                </button>
                <button type="button" className="btn-glass small" onClick={closeCameraModal}>
                  Close
                </button>
              </div>
            </div>
            {cameraError ? (
              <p style={{ margin: "8px 0", color: "var(--danger)", fontSize: "0.86rem" }}>{cameraError}</p>
            ) : (
              <video
                ref={videoRef}
                className="camera-preview-frame"
                autoPlay
                playsInline
                muted
              />
            )}
            <label htmlFor="camera-prompt-input" style={{ fontSize: "0.78rem", color: "var(--text-soft)" }}>
              Question for NOVA
            </label>
            <input
              id="camera-prompt-input"
              className="glass-input"
              value={cameraPrompt}
              onChange={(e) => setCameraPrompt(e.target.value)}
              placeholder="What do you see?"
              maxLength={400}
            />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px" }}>
              <button type="button" className="btn-glass small" onClick={closeCameraModal}>
                Cancel
              </button>
              <button
                type="button"
                className="btn-primary-pill"
                style={{ flex: "none" }}
                disabled={!cameraReady || Boolean(cameraError)}
                onClick={captureCameraAndSend}
              >
                Capture &amp; Ask NOVA
              </button>
            </div>
          </section>
        </div>
      )}

      {phoneConnectOpen && (
        <div
          className="modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setPhoneConnectOpen(false);
          }}
        >
          <section className="glass-modal" role="dialog" aria-modal="true" aria-labelledby="phone-qr-title">
            <div className="drawer-header" style={{ marginBottom: 0 }}>
              <strong id="phone-qr-title">Connect Your Phone</strong>
              <button type="button" className="btn-glass small" onClick={() => setPhoneConnectOpen(false)}>
                Close
              </button>
            </div>
            {phoneLoading && !phoneQr ? (
              <p style={{ margin: "12px 0", color: "var(--text-soft)" }}>Starting encrypted Wi-Fi bridge...</p>
            ) : (
              phoneQr && (() => {
                const usingTailscaleQr = phoneQrMode === "tailscale" && Boolean(phoneQr.tailscale_qr_rows);
                const activeUrl = usingTailscaleQr ? phoneQr.tailscale_url : phoneQr.lan_url;
                const activePairUrl = usingTailscaleQr ? phoneQr.tailscale_pair_url : phoneQr.pair_url;
                const activeRows = usingTailscaleQr ? phoneQr.tailscale_qr_rows : phoneQr.qr_rows;
                const tsState = phoneQr.tailscale;
                return (
                  <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "12px" }}>
                    <div className="segmented" style={{ width: "100%" }} role="group" aria-label="Phone link network">
                      <button
                        type="button"
                        className={!usingTailscaleQr ? "selected" : ""}
                        onClick={() => setPhoneQrMode("lan")}
                      >
                        Wi-Fi (Local)
                      </button>
                      <button
                        type="button"
                        className={usingTailscaleQr ? "selected" : ""}
                        disabled={!phoneQr.tailscale_qr_rows}
                        onClick={() => setPhoneQrMode("tailscale")}
                        title={
                          phoneQr.tailscale_qr_rows
                            ? "Reach NOVA over cellular / anywhere via Tailscale"
                            : tsState?.installed
                              ? `Tailscale status: ${tsState.backend_state || "Sign in required"}`
                              : "Tailscale not ready on PC yet"
                        }
                      >
                        {phoneQr.tailscale_qr_rows ? "Tailscale (Anywhere)" : "Tailscale (Setup)"}
                      </button>
                    </div>
                    <QrCodeSvg rows={activeRows} />
                    <p style={{ margin: 0, textAlign: "center", fontSize: "0.82rem", color: "var(--text-soft)", lineHeight: 1.45 }}>
                      {usingTailscaleQr
                        ? "Scan while signed into Tailscale on your phone to access NOVA from cellular or any Wi-Fi."
                        : "Scan this QR code with your phone camera on the same Wi-Fi — no token pasting needed."}
                      <br />
                      <small style={{ color: "var(--text-faint)" }}>
                        First time on HTTPS, tap <strong>Advanced → Proceed</strong> once. QR expires in {phoneQr.expires_in}s.
                      </small>
                    </p>
                    {!phoneQr.tailscale_qr_rows && tsState && (
                      <p style={{ margin: 0, textAlign: "center", fontSize: "0.76rem", color: "var(--text-faint)" }}>
                        {tsState.installed
                          ? `Tailscale installed (${tsState.backend_state || "Signed out"}) — sign in on PC for mobile-data access.`
                          : "For mobile-data access away from home Wi-Fi, install & sign into Tailscale on PC and phone."}
                      </p>
                    )}
                    <div className="lan-badge-box" style={{ width: "100%" }}>
                      <code title={activeUrl}>{activeUrl}</code>
                      <button
                        type="button"
                        className="btn-glass small"
                        onClick={() => {
                          navigator.clipboard?.writeText(activePairUrl || activeUrl);
                          showNotice("Copied 1-tap Phone Pair link!");
                        }}
                      >
                        Copy Pair Link
                      </button>
                    </div>
                    <div style={{ display: "flex", gap: "8px", width: "100%", justifyContent: "space-between" }}>
                      <button
                        type="button"
                        className="btn-glass small"
                        onClick={openPhoneConnect}
                        disabled={phoneLoading}
                      >
                        {phoneLoading ? "Refreshing..." : "Refresh QR"}
                      </button>
                      <button
                        type="button"
                        className="btn-glass small"
                        onClick={() => {
                          updateDesktopSetting({ lan_mode: false });
                          setPhoneConnectOpen(false);
                        }}
                      >
                        Turn Off LAN
                      </button>
                    </div>
                  </div>
                );
              })()
            )}
          </section>
        </div>
      )}

      {paletteOpen && (
        <div
          className="modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setPaletteOpen(false);
          }}
        >
          <section className="glass-modal palette-modal" role="dialog" aria-modal="true" aria-label="Quick Command Palette">
            <input
              ref={paletteInputRef}
              className="glass-input"
              placeholder="Type a command, skill, or action..."
              value={paletteQuery}
              onChange={(e) => setPaletteQuery(e.target.value)}
            />
            <div className="palette-list">
              {paletteActions.map((act) => (
                <button
                  key={act.title}
                  type="button"
                  className="palette-item"
                  onClick={() => {
                    setPaletteOpen(false);
                    act.run();
                  }}
                >
                  <strong>{act.title}</strong>
                  <small>{act.hint}</small>
                </button>
              ))}
              {!paletteActions.length && (
                <span style={{ padding: "10px", fontSize: "0.82rem", color: "var(--text-faint)" }}>
                  No matching commands.
                </span>
              )}
            </div>
          </section>
        </div>
      )}

      {settingsOpen && (
        <div
          className="modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeSettings();
          }}
        >
          <section className="glass-modal" role="dialog" aria-modal="true" aria-labelledby="settings-title">
            <div className="drawer-header" style={{ marginBottom: 0 }}>
              <strong id="settings-title">Settings</strong>
              <button type="button" className="btn-glass small" onClick={closeSettings}>
                Close
              </button>
            </div>

            {sessionInfo && (
              <div className="agents-panel">
                <button
                  type="button"
                  className="agents-toggle-btn"
                  aria-expanded={agentsOpen}
                  onClick={() => {
                    setAgentsOpen((prev) => {
                      const next = !prev;
                      if (next) {
                        const active = sessionInfo.primary_provider === "gemini"
                          ? (sessionInfo.gemini_model || model)
                          : (sessionInfo.ollama_model || model);
                        if (active) setModelDraft(active);
                      }
                      return next;
                    });
                  }}
                >
                  <div>
                    <strong>Agents</strong>
                    <span>
                      {agentsOpen
                        ? "Hide AI model details"
                        : "Click to view active AI model & switch"}
                    </span>
                  </div>
                  <span className="agents-chevron" aria-hidden="true">
                    {agentsOpen ? "▾" : "▸"}
                  </span>
                </button>

                {agentsOpen && (
                  <div className="agents-body">
                    <div className="agent-current-row">
                      <span className="agent-label">AI Model in Use</span>
                      <code className="agent-model-value">
                        {model || sessionInfo.model || "Not loaded"}
                      </code>
                    </div>
                    <div className="agent-current-row">
                      <span className="agent-label">Active Engine</span>
                      <span className="agent-engine-value">
                        {sessionInfo.primary_provider === "gemini" ? "Gemini Cloud" : "Ollama Local"}
                        {desktopStatus && sessionInfo.primary_provider === "ollama" && (
                          <> · {desktopStatus.ollama_running ? "Running" : "Stopped"}</>
                        )}
                      </span>
                    </div>

                    {!presentationMode ? (
                      <>
                        <div className="segmented" role="group" aria-label="Primary agent">
                          <button
                            type="button"
                            className={sessionInfo.primary_provider === "ollama" ? "selected" : ""}
                            onClick={() => {
                              if (sessionInfo.ollama_model) setModelDraft(sessionInfo.ollama_model);
                              runControl("set_provider", "ollama");
                            }}
                            disabled={thinking}
                          >
                            Local Agent
                          </button>
                          <button
                            type="button"
                            className={sessionInfo.primary_provider === "gemini" ? "selected" : ""}
                            onClick={() => {
                              if (sessionInfo.gemini_model) setModelDraft(sessionInfo.gemini_model);
                              runControl("set_provider", "gemini");
                            }}
                            disabled={thinking}
                          >
                            Cloud Agent
                          </button>
                        </div>

                        <form
                          className="model-inline-form"
                          onSubmit={(e) => {
                            e.preventDefault();
                            if (modelDraft.trim()) runControl("set_model", modelDraft.trim());
                          }}
                        >
                          <input
                            aria-label="Change AI model"
                            className="glass-input"
                            value={modelDraft}
                            onChange={(e) => setModelDraft(e.target.value)}
                            placeholder={
                              sessionInfo.primary_provider === "gemini"
                                ? "gemini-2.5-flash"
                                : "qwen2.5:3b"
                            }
                            disabled={thinking}
                          />
                          <button
                            type="submit"
                            className="btn-glass small"
                            disabled={thinking || !modelDraft.trim()}
                          >
                            Change Model
                          </button>
                        </form>

                        {desktopStatus &&
                          !desktopStatus.ollama_running &&
                          sessionInfo.primary_provider === "ollama" && (
                            <button type="button" className="btn-glass small" onClick={startOllamaFromUi}>
                              Start Local Runtime
                            </button>
                          )}
                      </>
                    ) : (
                      <span style={{ fontSize: "0.78rem", color: "var(--text-soft)" }}>
                        Agent switching is disabled in presentation sandbox.
                      </span>
                    )}
                  </div>
                )}
              </div>
            )}

            {!presentationMode && (
              <div className="health-card">
                <div className="drawer-header" style={{ marginBottom: 0 }}>
                  <strong style={{ fontSize: "0.86rem" }}>Alerts &amp; System Health</strong>
                  <div style={{ display: "flex", gap: "6px" }}>
                    <button
                      type="button"
                      className="btn-glass small"
                      onClick={toggleNotificationsPref}
                    >
                      {notificationsEnabled ? "Push Alerts: On" : "Enable Push Alerts"}
                    </button>
                    <button
                      type="button"
                      className="btn-glass small"
                      disabled={healthLoading}
                      onClick={triggerHealthRecover}
                    >
                      {healthLoading ? "Checking..." : "Recover"}
                    </button>
                  </div>
                </div>
                {healthInfo && (
                  <div className="health-grid">
                    <div className={`health-pill ${healthInfo.ollama_running ? "ok" : "warn"}`}>
                      <strong>Local Runtime</strong>
                      <span>{healthInfo.ollama_running ? "Running" : "Stopped"}</span>
                    </div>
                    <div className={`health-pill ${healthInfo.vision_model_ready ? "ok" : "warn"}`}>
                      <strong>Offline Vision</strong>
                      <span>
                        {healthInfo.vision_model_ready
                          ? `Ready (${healthInfo.vision_model})`
                          : `Pending (${healthInfo.vision_model || "qwen2.5vl"})`}
                      </span>
                    </div>
                    <div className={`health-pill ${healthInfo.tailscale?.running ? "ok" : "warn"}`}>
                      <strong>Tailscale Mesh</strong>
                      <span>
                        {healthInfo.tailscale?.running
                          ? healthInfo.tailscale.ip
                          : healthInfo.tailscale?.installed
                            ? healthInfo.tailscale.backend_state || "Sign in needed"
                            : "Not installed"}
                      </span>
                    </div>
                    <div className="health-pill ok">
                      <strong>Watchdog</strong>
                      <span>Recoveries: {healthInfo.auto_recoveries ?? 0}</span>
                    </div>
                  </div>
                )}
              </div>
            )}

            <div className="health-card">
              <div className="drawer-header" style={{ marginBottom: 0 }}>
                <strong style={{ fontSize: "0.86rem" }}>Voice, Microphone &amp; Neural Speech</strong>
                <div style={{ display: "flex", gap: "6px" }}>
                  {desktopStatus?.desktop_runtime && (
                    <button type="button" className="btn-glass small" onClick={wakeDesktopOrb}>
                      Wake Orb
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-glass small"
                    onClick={() => speakText("Hello! All NOVA neural voice systems are online and ready.")}
                  >
                    Test Voice
                  </button>
                </div>
              </div>
              {desktopStatus?.desktop_runtime && micsInfo && (
                <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
                  <label htmlFor="mic-device-select" style={{ fontSize: "0.78rem", color: "var(--text-soft)" }}>
                    Mic
                  </label>
                  <select
                    id="mic-device-select"
                    className="glass-input"
                    style={{ flex: 1, minWidth: "180px" }}
                    value={micsInfo.selected_device ?? ""}
                    onChange={(e) => selectDesktopMic(e.target.value)}
                  >
                    <option value="">Windows Default Microphone</option>
                    {(micsInfo.devices || []).map((dev) => (
                      <option key={dev.id} value={String(dev.id)}>
                        {dev.name}
                      </option>
                    ))}
                  </select>
                  <span style={{ fontSize: "0.74rem", color: "var(--text-soft)" }}>
                    Level: {micsInfo.live_level ?? desktopStatus.live_mic_level ?? 0}%
                    {micsInfo.last_heard ? ` · "${micsInfo.last_heard}"` : ""}
                  </span>
                  <div
                    aria-label="Live microphone meter"
                    style={{
                      flexBasis: "100%",
                      height: "4px",
                      borderRadius: "999px",
                      background: "rgba(255,255,255,0.08)",
                      overflow: "hidden",
                    }}
                  >
                    <div
                      style={{
                        width: `${Math.max(2, Math.min(100, micsInfo.live_level ?? desktopStatus.live_mic_level ?? 0))}%`,
                        height: "100%",
                        background: "linear-gradient(90deg, #38bdf8, #22d3ee)",
                        transition: "width 180ms ease",
                      }}
                    />
                  </div>
                  <span style={{ fontSize: "0.72rem", color: "var(--text-soft)" }}>
                    Say &ldquo;Hey NOVA&rdquo; or press <code>Alt+Shift+N</code> anytime to wake the floating Orb even when Studio is closed.
                  </span>
                </div>
              )}
              <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
                <label htmlFor="voice-style-select" style={{ fontSize: "0.78rem", color: "var(--text-soft)" }}>
                  Voice
                </label>
                <select
                  id="voice-style-select"
                  className="glass-input"
                  style={{ flex: 1, minWidth: "170px" }}
                  value={voiceStyle}
                  onChange={(e) => {
                    const next = e.target.value;
                    setVoiceStyle(next);
                    localStorage.setItem("nova-voice-style", next);
                  }}
                >
                  <option value="en-GB-RyanNeural">Jarvis UK — Ryan (Neural)</option>
                  <option value="en-US-AndrewNeural">Studio US — Andrew (Neural)</option>
                  <option value="en-US-AriaNeural">Natural US — Aria (Neural)</option>
                  <option value="en-IN-PrabhatNeural">India EN — Prabhat (Neural)</option>
                  <option value="en-IN-NeerjaNeural">India EN — Neerja (Neural)</option>
                  <option value="browser">Browser Built-in (Offline)</option>
                </select>
                <button
                  type="button"
                  className="btn-glass small"
                  onClick={() => setSpeakReplies((v) => !v)}
                >
                  {speakReplies ? "Auto-Speak: On" : "Auto-Speak: Off"}
                </button>
              </div>
            </div>

            {!presentationMode && (
              <div className="health-card">
                <div className="drawer-header" style={{ marginBottom: 0 }}>
                  <strong style={{ fontSize: "0.86rem" }}>Gmail, Calendar &amp; Briefing</strong>
                  <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="btn-glass small"
                      disabled={briefingLoading}
                      onClick={triggerMorningBriefing}
                    >
                      {briefingLoading ? "Running..." : "Run Morning Briefing"}
                    </button>
                    <button
                      type="button"
                      className="btn-glass small"
                      disabled={integrationsLoading}
                      onClick={connectGoogleWorkspace}
                    >
                      {integrationsLoading
                        ? "Connecting..."
                        : integrationsInfo?.google_connected
                          ? "Reconnect Google"
                          : "Connect Google"}
                    </button>
                  </div>
                </div>
                <div className="health-grid">
                  <div className={`health-pill ${integrationsInfo?.email_ready ? "ok" : "warn"}`}>
                    <strong>Gmail</strong>
                    <span>
                      {integrationsInfo?.google_connected
                        ? "Google OAuth Connected"
                        : integrationsInfo?.gmail_imap_configured
                          ? "App Password IMAP Ready"
                          : integrationsInfo?.google_oauth_client_configured
                            ? "Ready to Sign In"
                            : "Add OAuth client or .env IMAP"}
                    </span>
                  </div>
                  <div className={`health-pill ${integrationsInfo?.calendar_ready ? "ok" : "warn"}`}>
                    <strong>Calendar</strong>
                    <span>
                      {integrationsInfo?.google_connected
                        ? "Google Calendar Synced"
                        : integrationsInfo?.calendar_ics_configured
                          ? "Private iCal + Local SQLite"
                          : "Local SQLite Schedule"}
                    </span>
                  </div>
                </div>
                {desktopStatus && (
                  <div className="setting-row" style={{ marginTop: "6px" }}>
                    <div className="setting-copy">
                      <strong>Daily Morning Briefing</strong>
                      <span>
                        Delivers weather, agenda, reminders &amp; unread inbox at{" "}
                        {String(desktopStatus.briefing_hour ?? 8).padStart(2, "0")}:00
                      </span>
                    </div>
                    <button
                      type="button"
                      className={`pill-switch ${desktopStatus.auto_morning_briefing ? "on" : ""}`}
                      onClick={() =>
                        updateDesktopSetting({
                          auto_morning_briefing: !desktopStatus.auto_morning_briefing,
                        })
                      }
                    />
                  </div>
                )}
              </div>
            )}

            <form className="form-stack" onSubmit={saveSettings}>
              {firebaseConfigured && (
                <>
                  <label htmlFor="auth-mode">Authentication mode</label>
                  <select
                    id="auth-mode"
                    className="glass-input"
                    value={settingsAuthMode}
                    onChange={(e) => setSettingsAuthMode(e.target.value)}
                  >
                    <option value="token">Local access token (Desktop &amp; LAN)</option>
                    <option value="firebase">Firebase guest session (demo)</option>
                  </select>
                </>
              )}
              <label htmlFor="backend-url">Backend URL</label>
              <input
                id="backend-url"
                className="glass-input"
                value={settingsUrl}
                onChange={(e) => setSettingsUrl(e.target.value)}
                placeholder="http://127.0.0.1:8000"
                required
              />
              {settingsAuthMode === "token" && (
                <>
                  <label htmlFor="api-token">NOVA access token</label>
                  <input
                    id="api-token"
                    className="glass-input"
                    type="password"
                    autoComplete="off"
                    value={settingsToken}
                    onChange={(e) => setSettingsToken(e.target.value)}
                    required
                  />
                  <label style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                    <input
                      type="checkbox"
                      checked={rememberToken}
                      onChange={(e) => setRememberToken(e.target.checked)}
                    />
                    Remember token on this browser (zero-click)
                  </label>
                </>
              )}
              <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px", marginTop: "6px" }}>
                <button type="button" className="btn-glass" onClick={closeSettings}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary-pill" style={{ flex: "none" }}>
                  Save &amp; Connect
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {browserAwake && (
        <div
          role="status"
          aria-live="polite"
          style={{
            position: "fixed",
            left: "50%",
            bottom: "92px",
            transform: "translateX(-50%)",
            zIndex: 95,
            width: "290px",
            padding: "20px 18px 16px",
            borderRadius: "24px",
            background: "rgba(6, 20, 51, 0.94)",
            border: "1px solid rgba(58, 134, 255, 0.45)",
            boxShadow: "0 20px 56px rgba(0, 128, 255, 0.28)",
            backdropFilter: "blur(18px)",
            textAlign: "center",
          }}
        >
          <button
            type="button"
            onClick={() => {
              awaitingWakeUntilRef.current = 0;
              setBrowserAwake(false);
            }}
            style={{
              position: "absolute",
              top: "10px",
              right: "10px",
              border: "none",
              borderRadius: "999px",
              padding: "3px 8px",
              fontSize: "0.72rem",
              background: "rgba(255,255,255,0.08)",
              color: "#9fc5ff",
              cursor: "pointer",
            }}
          >
            Sleep ×
          </button>
          <div
            style={{
              width: "96px",
              height: "96px",
              margin: "4px auto 12px",
              borderRadius: "50%",
              background:
                "radial-gradient(circle at 68% 70%, #2ef2ff 0%, #0088ff 42%, #0c2796 76%, #020826 100%)",
              border: "2px solid rgba(110, 195, 255, 0.35)",
              boxShadow: thinking
                ? "0 0 36px rgba(76, 125, 255, 0.65)"
                : "0 0 38px rgba(0, 210, 255, 0.6)",
            }}
          />
          <div style={{ color: "#ffffff", fontWeight: 700, fontSize: "1.02rem" }}>
            {thinking ? "On it..." : speaking ? "NOVA" : "I'm listening..."}
          </div>
          <div style={{ color: "#c5ddff", fontSize: "0.86rem", marginTop: "4px" }}>
            {wakeCaption || "What's on your mind?"}
          </div>
        </div>
      )}
    </div>
  );
}
