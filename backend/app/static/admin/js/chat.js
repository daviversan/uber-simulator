// Painel Chat: perguntas em linguagem natural sobre a frota (LLM + tools no servidor).
//
// Segurança: a resposta do LLM é texto NÃO confiável (no RAG ela inclui trechos
// de documentos). Por isso tudo entra com textContent, nunca innerHTML: um
// "<img onerror=...>" vindo do modelo aparece como texto em vez de executar.
import { api } from "./api.js";

const STORAGE_KEY = "chat:conversation_id";

// Um id por aba, guardado no sessionStorage: sobrevive ao F5, some ao fechar a
// aba. O histórico mora no Redis (expira em 1 h), não aqui.
function conversationId(reset = false) {
  if (reset || !sessionStorage.getItem(STORAGE_KEY)) {
    sessionStorage.setItem(STORAGE_KEY, crypto.randomUUID());
  }
  return sessionStorage.getItem(STORAGE_KEY);
}

export function setupChatPanel({ onDriverMentioned }) {
  const log = document.getElementById("chat-log");
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const sendBtn = form.querySelector("button[type=submit]");

  function addMessage(kind, text, detail) {
    const el = document.createElement("div");
    el.className = `chat-msg chat-${kind}`;
    el.textContent = text;
    if (detail) {
      const small = document.createElement("small");
      small.textContent = detail;
      el.appendChild(small);
    }
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
    return el;
  }

  document.getElementById("chat-new").addEventListener("click", () => {
    conversationId(true);
    log.replaceChildren();
    input.focus();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message) return;

    addMessage("user", message);
    input.value = "";
    // Uma pergunta por vez: duas em paralelo na mesma conversa disputariam o histórico.
    input.disabled = sendBtn.disabled = true;
    const thinking = addMessage("thinking", "pensando…");
    const started = performance.now();

    try {
      const res = await api.sendChat(conversationId(), message);
      const seconds = ((performance.now() - started) / 1000).toFixed(1);
      const tools = res.tools.length ? res.tools.map((t) => `🔧 ${t.name}`).join("  ") : "sem tools";
      thinking.remove();
      addMessage("bot", res.reply, `${tools} · ${seconds}s`);
      if (res.highlight_driver_id) onDriverMentioned(res.highlight_driver_id);
    } catch (err) {
      thinking.remove();
      addMessage("error", err.code === "llm_unavailable" ? err.message : `erro: ${err.message}`);
    } finally {
      input.disabled = sendBtn.disabled = false;
      input.focus();
    }
  });
}
