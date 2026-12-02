// Painel Relatórios: dispara o workflow do Temporal e acompanha o andamento.
//
// "Gerar" só INICIA o relatório (o servidor responde na hora com o workflow_id).
// O andamento chega por polling de reports.status a cada 2 s, até a execução
// terminar. O relatório roda no report-worker: fechar a aba não o cancela.
import { api, startPolling } from "./api.js";

const STATUS_PT = {
  RUNNING: "rodando",
  COMPLETED: "concluído",
  FAILED: "falhou",
  TERMINATED: "encerrado",
  TIMED_OUT: "excedeu o prazo",
  CANCELED: "cancelado",
};

// Cria um elemento com texto via textContent (nunca innerHTML com dados do servidor:
// uma mensagem de erro com "<script>" viraria código na página).
function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function link(href, text) {
  const a = el("a", text);
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener";
  return a;
}

function statusLabel(status) {
  return el("span", STATUS_PT[status] ?? status, `status-${status}`);
}

// Data de hoje no fuso do navegador, no formato do <input type="date">.
function todayIso() {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

function renderStatus(box, s) {
  box.replaceChildren();
  const head = el("div");
  head.append(statusLabel(s.status), " ", link(s.ui_url, s.workflow_id));
  box.append(head);

  // Rodando: mostra cada activity pendente e a tentativa atual (o retry ao vivo).
  for (const p of s.pending ?? []) {
    const line = `${p.activity}: tentativa ${p.attempt}` + (p.last_failure ? ` (${p.last_failure})` : "");
    box.append(el("div", line, "placeholder"));
  }
  if (s.result) {
    const counts = Object.entries(s.result.driver_counts).map(([c, n]) => `${c}: ${n}`).join(", ");
    box.append(el("div", `Dia ${s.result.date} · motoristas ${counts}`));
    box.append(el("div", `PDF: ${s.result.pdf_path}`, "placeholder"));
    box.append(el("div", `E-mail: ${s.result.email}`, "placeholder"));
  }
  if (s.error) box.append(el("div", `Erro: ${s.error}`, "status-FAILED"));
}

export function setupReportsPanel() {
  const form = document.getElementById("report-form");
  const citySelect = document.getElementById("report-city");
  const dateInput = document.getElementById("report-date");
  const emailInput = document.getElementById("report-email");
  const statusBox = document.getElementById("report-status");
  const nextEl = document.getElementById("report-next");
  const recentEl = document.getElementById("report-recent");
  const button = form.querySelector("button");

  dateInput.value = todayIso();
  dateInput.max = todayIso();
  api.getCities().then((cities) => {
    for (const c of cities) citySelect.append(new Option(c.name, c.city_id));
  });

  // Acompanha uma execução até ela terminar. Um timer por vez: gerar outro
  // relatório troca o acompanhado.
  let timer = null;
  async function follow(workflowId) {
    clearTimeout(timer);
    try {
      const s = await api.getReportStatus(workflowId);
      renderStatus(statusBox, s);
      if (s.status === "RUNNING") {
        timer = setTimeout(() => follow(workflowId), 2000);
      } else {
        button.disabled = false;
        refreshOverview();
      }
    } catch (err) {
      statusBox.replaceChildren(el("div", `Erro ao consultar: ${err.message}`, "status-FAILED"));
      button.disabled = false;
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    statusBox.replaceChildren(el("div", "iniciando…", "placeholder"));
    try {
      const started = await api.runReport(citySelect.value, dateInput.value, emailInput.value);
      follow(started.workflow_id);
    } catch (err) {
      statusBox.replaceChildren(el("div", err.message, "status-FAILED"));
      button.disabled = false;
    }
  });

  async function refreshOverview() {
    const o = await api.getReportsOverview();
    nextEl.textContent = o.next_run
      ? `Próximo relatório de todas as cidades: ${new Date(o.next_run).toLocaleString()} (00:00 ${o.schedule_tz})`
      : "Schedule sem próxima execução";
    recentEl.replaceChildren(
      ...o.recent.map((w) => {
        const li = el("li");
        const name = link(w.ui_url, w.workflow_id);
        name.addEventListener("click", (e) => {
          // Clique comum mostra o status aqui; Ctrl/Cmd+clique abre a Temporal UI.
          if (e.metaKey || e.ctrlKey) return;
          e.preventDefault();
          follow(w.workflow_id);
        });
        li.append(name, statusLabel(w.status));
        return li;
      }),
    );
  }

  startPolling(refreshOverview, 10000);
}
