const tokenInput = document.querySelector("#token");
const tokenForm = document.querySelector("#token-form");
const chatForm = document.querySelector("#chat-form");
const messageInput = document.querySelector("#message");
const messages = document.querySelector("#messages");
const connection = document.querySelector("#connection");
const sendButton = document.querySelector("#send");
const micButton = document.querySelector("#mic");
const speakToggle = document.querySelector("#speak-toggle");
const filesToggle = document.querySelector("#files-toggle");
const filesCard = document.querySelector("#files-card");
const refreshFilesButton = document.querySelector("#refresh-files");
const uploadInput = document.querySelector("#upload-file");
const uploadNote = document.querySelector("#upload-note");
const sharesList = document.querySelector("#shares-list");

const SpeechRecognitionApi = window.SpeechRecognition || window.webkitSpeechRecognition || null;
let speakEnabled = sessionStorage.getItem("nova-speak") === "true";
let activeRecognition = null;

tokenInput.value = sessionStorage.getItem("nova-token") || "";

function updateSpeakButton() {
  if (!("speechSynthesis" in window)) {
    speakToggle.hidden = true;
    return;
  }
  speakToggle.textContent = speakEnabled ? "Speak: On" : "Speak: Off";
  speakToggle.className = speakEnabled ? "secondary compact active" : "secondary compact";
}

function speakText(text) {
  if (!speakEnabled || !("speechSynthesis" in window)) return;
  const cleaned = String(text || "").replace(/`+/g, "").trim();
  if (!cleaned) return;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(new SpeechSynthesisUtterance(cleaned));
}

function addBubble(text, kind = "assistant") {
  const bubble = document.createElement("div");
  bubble.className = `bubble ${kind}`;
  bubble.textContent = text;
  messages.append(bubble);
  messages.scrollTop = messages.scrollHeight;
  return bubble;
}

async function checkHealth(token) {
  try {
    const response = await fetch("/v1/health", {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    if (!response.ok) throw new Error("unauthorized");
    connection.textContent = "Connected";
    connection.className = "connection ready";
    return true;
  } catch {
    connection.textContent = "Not connected";
    connection.className = "connection offline";
    return false;
  }
}

async function sendChatMessage(rawMessage) {
  const token = sessionStorage.getItem("nova-token");
  const message = String(rawMessage || "").trim();
  if (!message) return;
  if (!token) {
    addBubble("Connect with your NOVA access token first.", "error");
    return;
  }

  messages.querySelector(".welcome")?.remove();
  addBubble(message, "user");
  messageInput.value = "";
  sendButton.disabled = true;

  try {
    const response = await fetch("/v1/chat", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ message }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Request failed");
    addBubble(result.reply);
    speakText(result.reply);
    refreshShares();
  } catch (error) {
    addBubble(error.message || "NOVA is not reachable.", "error");
    if (error.message === "unauthorized") {
      sessionStorage.removeItem("nova-token");
      connection.textContent = "Not connected";
      connection.className = "connection offline";
    }
  } finally {
    sendButton.disabled = false;
    messageInput.focus();
  }
}

speakToggle.addEventListener("click", () => {
  speakEnabled = !speakEnabled;
  sessionStorage.setItem("nova-speak", String(speakEnabled));
  if (!speakEnabled && "speechSynthesis" in window) {
    window.speechSynthesis.cancel();
  }
  updateSpeakButton();
});

if (!SpeechRecognitionApi) {
  micButton.hidden = true;
} else {
  micButton.addEventListener("click", () => {
    if (activeRecognition) {
      activeRecognition.stop();
      return;
    }
    const recognition = new SpeechRecognitionApi();
    recognition.lang = navigator.language || "en-US";
    recognition.interimResults = true;
    recognition.continuous = false;
    let finalText = "";

    recognition.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const piece = event.results[i][0]?.transcript || "";
        if (event.results[i].isFinal) finalText += (finalText ? " " : "") + piece;
        else interim += piece;
      }
      messageInput.value = (finalText || interim).trim();
    };
    recognition.onerror = (event) => {
      if (event.error !== "aborted" && event.error !== "no-speech") {
        addBubble(`Voice input failed: ${event.error}`, "error");
      }
    };
    recognition.onend = () => {
      activeRecognition = null;
      micButton.textContent = "Mic";
      micButton.className = "secondary";
      const spoken = finalText.trim();
      if (spoken) sendChatMessage(spoken);
    };

    activeRecognition = recognition;
    micButton.textContent = "Stop";
    micButton.className = "secondary active";
    recognition.start();
  });
}

tokenForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const token = tokenInput.value.trim();
  if (!token) return;
  if (await checkHealth(token)) {
    sessionStorage.setItem("nova-token", token);
    refreshShares();
  } else {
    sessionStorage.removeItem("nova-token");
  }
});

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

async function downloadShare(share) {
  const token = sessionStorage.getItem("nova-token");
  if (!token) return;
  const response = await fetch(`/v1/shares/${encodeURIComponent(share.share_id)}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) {
    addBubble("Could not download shared file.", "error");
    return;
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = share.filename;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function refreshShares() {
  const token = sessionStorage.getItem("nova-token");
  if (!token) return;
  try {
    const response = await fetch("/v1/shares", {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    if (!response.ok) return;
    const payload = await response.json();
    const shares = payload.shares || [];
    filesToggle.textContent = shares.length ? `Files (${shares.length})` : "Files";
    sharesList.textContent = "";
    if (!shares.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "No files shared yet. Say 'share file <name> to my phone'.";
      sharesList.append(empty);
      return;
    }
    for (const share of shares) {
      const row = document.createElement("div");
      row.className = "share-row";
      const label = document.createElement("span");
      label.textContent = `${share.filename} (${Math.max(1, Math.round(share.size_bytes / 1024))} KB)`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "compact";
      btn.textContent = "Download";
      btn.addEventListener("click", () => downloadShare(share));
      row.append(label, btn);
      sharesList.append(row);
    }
  } catch {
    // Ignore transient polling failures.
  }
}

filesToggle.addEventListener("click", () => {
  filesCard.hidden = !filesCard.hidden;
  if (!filesCard.hidden) refreshShares();
});

refreshFilesButton.addEventListener("click", () => refreshShares());

uploadInput.addEventListener("change", async (event) => {
  const file = event.target.files?.[0];
  event.target.value = "";
  const token = sessionStorage.getItem("nova-token");
  if (!file || !token) return;
  if (file.size > 10 * 1024 * 1024) {
    uploadNote.hidden = false;
    uploadNote.textContent = "Uploads are capped at 10 MB.";
    return;
  }
  uploadNote.hidden = false;
  uploadNote.textContent = `Sending ${file.name}…`;
  try {
    const buffer = await file.arrayBuffer();
    const response = await fetch("/v1/upload", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        filename: file.name,
        content_base64: arrayBufferToBase64(buffer),
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Upload failed");
    uploadNote.textContent = `Saved '${result.filename}' on PC (${result.path}).`;
  } catch (error) {
    uploadNote.textContent = error.message || "Could not upload file.";
  }
});

chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  await sendChatMessage(messageInput.value);
});

updateSpeakButton();
if (tokenInput.value) {
  checkHealth(tokenInput.value).then((ok) => {
    if (ok) refreshShares();
  });
}

if ("serviceWorker" in navigator && window.location.protocol === "https:") {
  navigator.serviceWorker.register("/service-worker.js").catch(() => {});
}
