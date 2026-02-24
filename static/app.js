const chatLog = document.getElementById("chatLog");
const chatForm = document.getElementById("chatForm");
const messageEl = document.getElementById("message");
const sendBtn = document.getElementById("sendBtn");
const clearBtn = document.getElementById("clearBtn");

const fields = {
  make: document.getElementById("make"),
  model: document.getElementById("model"),
  year: document.getElementById("year"),
  engine: document.getElementById("engine"),
  mileage: document.getElementById("mileage"),
  dtc: document.getElementById("dtc"),
};

const SESSION_KEY = "mecabot_session_current";
let sessionId = null;

function nowTime() {
  return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function addBubble(role, text) {
  const bubble = document.createElement("div");
  bubble.className = `bubble ${role === "user" ? "user" : "bot"}`;
  bubble.textContent = text;

  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = `${role === "user" ? "Toi" : "MecaBot"} • ${nowTime()}`;

  const wrap = document.createElement("div");
  wrap.appendChild(bubble);
  wrap.appendChild(meta);

  chatLog.appendChild(wrap);
  chatLog.scrollTop = chatLog.scrollHeight;
  return wrap;
}

function addTypingBubble() {
  const bubble = document.createElement("div");
  bubble.className = "bubble bot typing";
  bubble.innerHTML = `
    <span class="dotty">
      <span class="d"></span><span class="d"></span><span class="d"></span>
    </span>
  `;

  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = `MecaBot • ${nowTime()}`;

  const wrap = document.createElement("div");
  wrap.appendChild(bubble);
  wrap.appendChild(meta);

  chatLog.appendChild(wrap);
  chatLog.scrollTop = chatLog.scrollHeight;
  return wrap;
}

function getVehiclePayload() {
  const dtcRaw = (fields.dtc.value || "").trim();
  const dtc_codes = dtcRaw
    ? dtcRaw.split(",").map(s => s.trim().toUpperCase()).filter(Boolean)
    : null;

  const yearVal = fields.year.value ? Number(fields.year.value) : null;
  const mileageVal = fields.mileage.value ? Number(fields.mileage.value) : null;

  return {
    make: fields.make.value.trim() || null,
    model: fields.model.value.trim() || null,
    year: Number.isFinite(yearVal) ? yearVal : null,
    engine: fields.engine.value.trim() || null,
    mileage_km: Number.isFinite(mileageVal) ? mileageVal : null,
    dtc_codes,
  };
}

function loadSessionId() {
  const stored = localStorage.getItem(SESSION_KEY);
  sessionId = stored ? Number(stored) : null;
}

function saveSessionId(id) {
  localStorage.setItem(SESSION_KEY, String(id));
  sessionId = id;
}

async function loadHistoryIfAny() {
  loadSessionId();
  if (!sessionId) return;

  try {
    const res = await fetch(`/history/${sessionId}`);
    if (!res.ok) return;
    const data = await res.json();

    chatLog.innerHTML = "";
    for (const m of data.messages || []) {
      addBubble(m.role, m.content);
    }
  } catch {
    // silencieux: on ne casse pas l'app
  }
}

async function sendMessage(text) {
  addBubble("user", text);

  sendBtn.disabled = true;
  sendBtn.textContent = "…";

  loadSessionId();
  const typingWrap = addTypingBubble();

  const payload = {
    message: text,
    vehicle: getVehiclePayload(),
    session_id: sessionId,
  };

  try {
    const res = await fetch("/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!res.ok) {
      const errText = await res.text();
      throw new Error(`HTTP ${res.status}: ${errText}`);
    }

    const data = await res.json();
    if (data.session_id) saveSessionId(data.session_id);

    typingWrap.querySelector(".bubble").classList.remove("typing");
    typingWrap.querySelector(".bubble").textContent = data.answer || "(Réponse vide)";
  } catch (e) {
    typingWrap.querySelector(".bubble").classList.remove("typing");
    typingWrap.querySelector(".bubble").textContent = `Oups. Erreur: ${e.message}`;
  } finally {
    sendBtn.disabled = false;
    sendBtn.textContent = "Envoyer";
  }
}

chatForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = (messageEl.value || "").trim();
  if (!text) return;
  messageEl.value = "";
  sendMessage(text);
});

messageEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    chatForm.requestSubmit();
  }
});

clearBtn.addEventListener("click", () => {
  localStorage.removeItem(SESSION_KEY);
  sessionId = null;

  chatLog.innerHTML = "";
  addBubble(
    "assistant",
    "Salut 👋 Donne-moi la marque/modèle/année/moteur + symptômes. Si tu as des codes OBD (P0xxx), balance-les."
  );
});

(async () => {
  await loadHistoryIfAny();
  if (!sessionId) clearBtn.click();
})();