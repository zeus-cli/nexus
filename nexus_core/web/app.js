(() => {
  const $ = (id) => document.getElementById(id);
  const state = {
    token: sessionStorage.getItem("nexus-token") || "",
    apiConnected: false,
    realtimeConnected: false,
    sentinelConnected: false,
    socket: null,
    reconnectTimer: null,
    reconnectAttempts: 0,
    seenEventIds: new Set(),
    seenEventOrder: [],
  };
  let activePanel = "overview";
  const tokenInput = $("api-token");
  tokenInput.value = state.token;

  function notice(message, isError = false) {
    const node = $("notice");
    node.textContent = message;
    node.className = `notice visible${isError ? " error" : ""}`;
    node.setAttribute("role", isError ? "alert" : "status");
    node.setAttribute("aria-live", isError ? "assertive" : "polite");
    window.clearTimeout(notice.timer);
    notice.timer = window.setTimeout(() => {
      node.className = "notice";
      node.setAttribute("role", "status");
      node.setAttribute("aria-live", "polite");
    }, 5500);
  }

  function securityNotice(message, isError = false) {
    const node = $("security-notice");
    node.textContent = message;
    node.className = `notice visible${isError ? " error" : ""}`;
    node.setAttribute("role", isError ? "alert" : "status");
    node.setAttribute("aria-live", isError ? "assertive" : "polite");
    window.clearTimeout(securityNotice.timer);
    securityNotice.timer = window.setTimeout(() => {
      node.className = "notice";
      node.setAttribute("role", "status");
      node.setAttribute("aria-live", "polite");
    }, 5500);
  }

  function describeError(data, status) {
    const detail = data && data.detail;
    if (typeof detail === "string" && detail) return detail;
    if (detail && typeof detail === "object") {
      const parts = [detail.message || detail.error || `HTTP ${status}`];
      if (detail.justification) parts.push(detail.justification);
      if (detail.request_id) parts.push(`solicitação ${detail.request_id}`);
      return parts.filter(Boolean).join(" · ");
    }
    return `HTTP ${status}`;
  }

  async function api(path, options = {}) {
    if (!state.token) throw new Error("Informe o token local para continuar.");
    const response = await fetch(path, {
      ...options,
      headers: {
        "Authorization": `Bearer ${state.token}`,
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(options.headers || {}),
      },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(describeError(data, response.status));
    return data;
  }

  function setConnection(connected, label) {
    state.apiConnected = connected;
    if (!connected) state.realtimeConnected = false;
    $("connection-dot").classList.toggle("online", connected);
    $("connection-label").textContent = label || connectionLabel();
  }

  function connectionLabel() {
    if (!state.apiConnected) return state.token ? "API desconectada" : "desconectado";
    if (state.realtimeConnected) return "API + eventos ao vivo";
    if (!("WebSocket" in window)) return "API conectada · tempo real indisponível";
    return "API conectada · conectando eventos";
  }

  function updateConnectionLabel() {
    $("connection-label").textContent = connectionLabel();
  }

  async function withBusy(buttons, operation) {
    const controls = [...buttons].filter(Boolean);
    if (!controls.length || controls.some((button) => button.disabled)) return;
    controls.forEach((button) => {
      button.disabled = true;
      button.classList.add("is-loading");
      button.setAttribute("aria-busy", "true");
    });
    try {
      return await operation();
    } finally {
      controls.forEach((button) => {
        button.disabled = false;
        button.classList.remove("is-loading");
        button.removeAttribute("aria-busy");
      });
    }
  }

  function bindRefreshButton(id, operation) {
    const button = $(id);
    button.addEventListener("click", () => withBusy([button], async () => {
      try {
        await operation();
      } catch (error) {
        notice(error.message, true);
      }
    }));
  }

  function rememberEvent(event) {
    const id = event.event_id;
    if (!id) return true;
    if (state.seenEventIds.has(id)) return false;
    state.seenEventIds.add(id);
    state.seenEventOrder.push(id);
    if (state.seenEventOrder.length > 500) {
      state.seenEventIds.delete(state.seenEventOrder.shift());
    }
    return true;
  }

  function textNode(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  async function refreshOverview() {
    const data = await api("/api/v1/status");
    $("status-value").textContent = data.status;
    $("status-detail").textContent = `${data.name} · ${data.version} · ${data.environment}`;
    $("autonomy-value").textContent = `${data.autonomy.level} / 4`;
    $("autonomy-detail").textContent = data.autonomy.name;
    $("events-value").textContent = String(data.events.total);
    $("memory-value").textContent = String(data.memory.total || 0);
    await refreshMemoryStats();
    state.sentinelConnected = Boolean(data.sentinel?.connected);
    $("sentinel-state").textContent = state.sentinelConnected ? "online" : "offline";
    const sample = data.sentinel?.sample;
    $("sentinel-summary").textContent = sample
      ? JSON.stringify(sample, null, 2)
      : "Sem amostra recente. Inicie o serviço nexus-sentinel para ativar monitoramento Linux.";
    setConnection(true);
    connectRealtime();
    await Promise.all([refreshRecentEvents(), refreshProviderSummary(), refreshModels()]);
  }

  async function refreshRecentEvents() {
    const data = await api("/api/v1/events?limit=6");
    renderEvents($("recent-events"), data.items);
  }

  function renderEvents(target, items) {
    target.replaceChildren();
    target.classList.remove("empty");
    if (!items.length) {
      target.append(textNode("div", "Nenhum evento registrado.", "empty"));
      return;
    }
    for (const item of items) {
      rememberEvent(item);
      target.append(eventRow(item));
    }
  }

  function eventRow(item) {
    const row = document.createElement("div");
    row.className = "event-row";
    row.append(
      textNode("time", new Date(item.created_at).toLocaleTimeString()),
      textNode("span", item.kind, "event-kind"),
      textNode("code", item.severity),
    );
    return row;
  }

  function prependEvent(target, item, limit) {
    if (target.classList.contains("empty")) target.replaceChildren();
    target.classList.remove("empty");
    const empty = target.querySelector(".empty");
    if (empty) empty.remove();
    target.prepend(eventRow(item));
    while (target.children.length > limit) target.lastElementChild.remove();
  }

  function handleRealtimeEvent(event) {
    if (!rememberEvent(event)) return;
    if (state.realtimeConnected) {
      const total = Number($("events-value").textContent);
      if (Number.isFinite(total)) $("events-value").textContent = String(total + 1);
    }
    prependEvent($("recent-events"), event, 6);
    if (activePanel === "events") prependEvent($("event-list"), event, 100);
    if (activePanel === "tasks" && event.kind.startsWith("agent.task.")) {
      prependEvent($("task-history"), event, 200);
    }
    if (activePanel === "security" && event.kind.startsWith("security.")) {
      refreshSecurity().catch((error) => securityNotice(error.message, true));
    }
  }

  function scheduleRealtimeReconnect() {
    if (!state.apiConnected || !state.token || state.reconnectTimer) return;
    const delay = Math.min(30_000, 1_000 * (2 ** Math.min(state.reconnectAttempts, 5)));
    state.reconnectAttempts += 1;
    state.reconnectTimer = window.setTimeout(() => {
      state.reconnectTimer = null;
      connectRealtime();
    }, delay);
  }

  function connectRealtime() {
    if (!state.token || !state.apiConnected || !("WebSocket" in window)) return;
    if (state.reconnectTimer) {
      window.clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
    if (state.socket && (
      state.socket.readyState === WebSocket.CONNECTING
      || state.socket.readyState === WebSocket.OPEN
    )) return;

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(protocol + "//" + window.location.host + "/api/v1/ws/events?replay=30");
    state.socket = socket;
    socket.addEventListener("open", () => {
      socket.send(JSON.stringify({ type: "auth", token: state.token }));
    });
    socket.addEventListener("message", (message) => {
      let frame;
      try {
        frame = JSON.parse(message.data);
      } catch {
        return;
      }
      if (frame.type === "auth.ok") {
        state.realtimeConnected = true;
        state.reconnectAttempts = 0;
        updateConnectionLabel();
      } else if (frame.type === "event" && frame.event) {
        handleRealtimeEvent(frame.event);
      } else if (frame.type === "events.dropped") {
        notice(frame.count + " evento(s) foram descartados pela conexão. Atualize a seção para recuperar o histórico.", true);
      } else if (frame.type === "error") {
        notice("Tempo real indisponível: " + frame.message, true);
      }
    });
    socket.addEventListener("close", () => {
      if (state.socket !== socket) return;
      state.socket = null;
      state.realtimeConnected = false;
      updateConnectionLabel();
      scheduleRealtimeReconnect();
    });
    socket.addEventListener("error", () => {
      if (state.socket === socket) state.realtimeConnected = false;
      updateConnectionLabel();
    });
  }

  async function refreshEvents() {
    const data = await api("/api/v1/events?limit=100");
    renderEvents($("event-list"), data.items);
  }

  async function refreshProviderSummary() {
    const data = await api("/api/v1/models");
    const target = $("provider-summary");
    target.replaceChildren();
    const enabled = data.providers.filter((provider) => provider.enabled);
    if (!enabled.length) {
      target.append(textNode("div", "Nenhum provedor habilitado.", "empty"));
      return;
    }
    for (const provider of enabled) {
      const row = document.createElement("div");
      row.className = "usage-line";
      row.append(textNode("span", provider.name), textNode("span", provider.health.ok ? "online" : "indisponível"));
      target.append(row);
    }
  }

  async function refreshModels() {
    const data = await api("/api/v1/models");
    const routes = data.routes || [];
    const enabled = new Set(data.providers.filter((provider) => provider.enabled).map((provider) => provider.name));
    const selectModel = $("task-model");
    const selectedRoute = selectModel.value;
    selectModel.replaceChildren(new Option("Automático, conforme a cadeia configurada", ""));
    for (const route of routes) {
      if (!enabled.has(route.provider)) continue;
      const option = new Option(`${route.model} · ${route.provider}${route.task ? ` · ${route.task}` : ""}`, JSON.stringify({ provider: route.provider, model: route.model }));
      if (route.task && route.task !== $("task-kind").value) option.disabled = true;
      selectModel.add(option);
    }
    if ([...selectModel.options].some((option) => option.value === selectedRoute && !option.disabled)) selectModel.value = selectedRoute;
    const target = $("models-list");
    target.replaceChildren();
    for (const provider of data.providers) {
      const card = document.createElement("article");
      card.className = "model-card";
      const header = document.createElement("header");
      header.append(textNode("strong", provider.name), textNode("span", provider.health.ok ? "online" : (provider.health.state || "indisponível"), "badge"));
      card.append(header);
      card.append(textNode("p", `${provider.kind} · ${provider.authorized ? "autorizado" : "não autorizado"}`));
      card.append(textNode("p", `Configurados: ${provider.configured_models.join(", ") || "nenhum"}`));
      card.append(textNode("p", `Encontrados: ${provider.discovered_models.join(", ") || "—"}`));
      card.append(textNode("p", `Recursos do protocolo: ${Object.entries(provider.capabilities).filter(([, value]) => value).map(([key]) => key).join(", ") || "—"}`));
      target.append(card);
    }
    const usage = $("usage-list");
    usage.replaceChildren();
    const entries = Object.entries(data.usage);
    if (!entries.length) usage.append(textNode("div", "Nenhum uso registrado.", "empty"));
    for (const [model, counts] of entries) {
      const line = document.createElement("div");
      line.className = "usage-line";
      line.append(textNode("span", model), textNode("span", `${counts.requests} req · ${counts.prompt_tokens + counts.completion_tokens} tokens · $${Number(counts.estimated_cost_usd).toFixed(6)}`));
      usage.append(line);
    }
  }

  async function refreshTaskHistory() {
    const data = await api("/api/v1/events?limit=200");
    const items = data.items.filter((event) => event.kind.startsWith("agent.task."));
    const target = $("task-history");
    renderEvents(target, items);
  }

  async function refreshAutomation() {
    const data = await api("/api/v1/automation/actions");
    const target = $("automation-list");
    target.replaceChildren();
    if (!data.items.length) target.append(textNode("div", "Nenhum diagnóstico disponível.", "empty"));
    for (const action of data.items) {
      const card = document.createElement("article");
      card.className = "model-card";
      const heading = document.createElement("header");
      heading.append(textNode("strong", action.id), textNode("span", action.allowed ? "permitido" : `exige autonomia ${action.required_autonomy}`, "badge"));
      card.append(heading, textNode("p", action.description));
      const button = textNode("button", "Executar diagnóstico");
      button.className = "button quiet";
      button.type = "button";
      button.disabled = !action.allowed;
      button.addEventListener("click", async () => {
        await withBusy([button], async () => {
          $("automation-state").textContent = "executando";
          try {
            const result = await api(`/api/v1/automation/actions/${encodeURIComponent(action.id)}`, { method: "POST" });
            $("automation-result").textContent = `${result.stdout}${result.stderr ? `\n${result.stderr}` : ""}\n\ncódigo ${result.exit_code} · ${result.duration_ms} ms`;
            $("automation-state").textContent = "concluído";
          } catch (error) {
            $("automation-result").textContent = error.message;
            $("automation-state").textContent = "indisponível";
            notice(error.message, true);
          }
        });
      });
      card.append(button);
      target.append(card);
    }
  }

  async function refreshLogs() {
    const data = await api("/api/v1/logs?lines=500");
    $("log-content").textContent = data.items.join("\n") || "Log ainda vazio.";
  }

  async function refreshConfig() {
    const data = await api("/api/v1/config");
    $("config-content").textContent = JSON.stringify(data, null, 2);
  }

  async function refreshMemories(query = "") {
    const kind = $("memory-filter").value;
    const params = new URLSearchParams({ limit: "100", include_stats: "true" });
    if (kind) params.set("kind", kind);
    const url = query ? `/api/v1/memories/search?q=${encodeURIComponent(query)}&${params}` : `/api/v1/memories?${params}`;
    const data = await api(url);
    const target = $("memory-list");
    target.replaceChildren();
    if (!data.items.length) target.append(textNode("div", "Nenhuma memória encontrada.", "empty"));
    for (const item of data.items) {
      const card = document.createElement("article");
      card.className = "surface memory-card";
      card.append(textNode("h3", item.title || item.kind));
      card.append(textNode("p", item.content));
      const meta = document.createElement("div");
      meta.className = "memory-meta";
      meta.append(textNode("span", `${item.kind} · ${new Date(item.created_at).toLocaleString()}`));
      const remove = textNode("button", "Apagar");
      remove.className = "delete";
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm("Apagar esta memória permanentemente?")) return;
        await withBusy([remove], async () => {
          try {
            await api(`/api/v1/memories/${encodeURIComponent(item.memory_id)}`, { method: "DELETE" });
          } catch (error) {
            notice(error.message, true);
            return;
          }
          notice("Memória apagada.");
          const refreshResults = await Promise.allSettled([refreshMemories(query), refreshMemoryStats()]);
          if (refreshResults.some((result) => result.status === "rejected")) {
            notice("Memória apagada, mas a lista não foi atualizada.", true);
          }
        });
      });
      meta.append(remove);
      card.append(meta);
      target.append(card);
    }
  }

  async function refreshMemoryStats() {
    const data = await api("/api/v1/memories?limit=1&include_stats=true");
    const stats = data.stats || {};
    const map = {
      "mem-short-term": stats.short_term || 0,
      "mem-long-term": stats.long_term || 0,
      "mem-episodic": stats.episodic || 0,
      "mem-semantic": stats.semantic || 0,
    };
    for (const [id, value] of Object.entries(map)) {
      const el = $(id);
      if (el) el.textContent = String(value);
    }
  }

  async function refreshAgents() {
    const data = await api("/api/v1/agents");
    const target = $("agents-list");
    target.replaceChildren();
    if (!data.items.length) {
      target.append(textNode("div", "Nenhum agente registrado.", "empty"));
      return;
    }
    for (const item of data.items) {
      const card = document.createElement("article");
      card.className = "surface memory-card";
      card.append(textNode("h3", item.name || item.agent_id));
      card.append(textNode("p", `${item.role} · ${item.model_profile}`));
      const meta = document.createElement("div");
      meta.className = "memory-meta";
      meta.append(textNode("span", `estado: ${item.state || '—'}`));
      meta.append(textNode("span", `ID: ${item.agent_id.slice(0,8)}…`));
      card.append(meta);
      target.append(card);
    }
    const summary = $("agents-summary");
    summary.replaceChildren();
    const roles = {};
    for (const item of data.items) {
      roles[item.role] = (roles[item.role] || 0) + 1;
    }
    summary.append(textNode("p", Object.entries(roles).map(([r, c]) => `${c} ${r}`).join(" · ") || "nenhum agente"));
  }

  async function refreshSimulations() {
    const [worldsData, scenariosData] = await Promise.all([
      api("/api/v1/simulations/worlds"),
      api("/api/v1/simulations/scenarios"),
    ]);
    const worldsTarget = $("worlds-list");
    worldsTarget.replaceChildren();
    if (!worldsData.items.length) {
      worldsTarget.append(textNode("div", "Nenhum mundo registrado.", "empty"));
    }
    for (const w of worldsData.items) {
      const card = document.createElement("article");
      card.className = "surface memory-card";
      card.append(textNode("h3", w.name || w.world_id));
      card.append(textNode("p", `${w.paradigm} · ${w.status}`));
      worldsTarget.append(card);
    }
    const scenariosTarget = $("scenarios-list");
    scenariosTarget.replaceChildren();
    if (!scenariosData.items.length) {
      scenariosTarget.append(textNode("div", "Nenhum cenário registrado.", "empty"));
    }
    for (const s of scenariosData.items) {
      const card = document.createElement("article");
      card.className = "surface memory-card";
      card.append(textNode("h3", s.name || s.scenario_id));
      card.append(textNode("p", `${s.world_id} · ${s.is_baseline ? "baseline" : "alternativa"}`));
      scenariosTarget.append(card);
    }
  }

  async function refreshSecurity() {
    const [eventsData, approvalsData] = await Promise.all([
      api("/api/v1/events?limit=50"),
      api("/api/v1/approvals/pending"),
    ]);

    const approvalsTarget = $("pending-approvals");
    approvalsTarget.replaceChildren();
    if (!approvalsData.items.length) {
      approvalsTarget.append(textNode("div", "Nenhuma aprovação pendente.", "empty"));
    }
    for (const item of approvalsData.items) {
      const card = document.createElement("article");
      card.className = "model-card";
      const heading = document.createElement("header");
      heading.append(
        textNode("strong", item.tool_id || "solicitação"),
        textNode("span", item.risk_level || "risco não classificado", "badge"),
      );
      card.append(heading);
      card.append(textNode("p", item.justification || "Sem justificativa registrada."));
      const meta = document.createElement("div");
      meta.className = "approval-meta";
      meta.append(
        textNode("span", `tarefa ${item.task_id || "—"} · ${item.access_level || "—"} · ${item.execution_mode || "—"}`),
        textNode("span", `expira ${new Date(item.expires_at * 1000).toLocaleString()}`),
      );
      card.append(meta);

      const actions = document.createElement("div");
      actions.className = "form-footer";
      const decide = async (decision, label) => withBusy(actions.querySelectorAll("button"), async () => {
        try {
          await api(`/api/v1/approvals/${encodeURIComponent(item.id)}/decide`, {
            method: "POST",
            body: JSON.stringify({ decision }),
          });
        } catch (error) {
          securityNotice(error.message, true);
          return;
        }
        securityNotice(label);
        try {
          await refreshSecurity();
        } catch (error) {
          securityNotice(label + " Não foi possível atualizar a lista: " + error.message, true);
        }
      });
      const approve = textNode("button", "Aprovar");
      approve.className = "button primary";
      approve.type = "button";
      approve.addEventListener("click", () => decide("approve", "Solicitação aprovada."));
      const deny = textNode("button", "Negar");
      deny.className = "button quiet";
      deny.type = "button";
      deny.addEventListener("click", () => decide("deny", "Solicitação negada."));
      actions.append(deny, approve);
      card.append(actions);
      approvalsTarget.append(card);
    }

    const target = $("security-events");
    target.replaceChildren();
    target.classList.remove("empty");
    const securityEvents = eventsData.items.filter(e => e.kind.startsWith("security."));
    if (!securityEvents.length) {
      target.classList.add("empty");
      target.append(textNode("div", "Nenhum evento de segurança recente.", "empty"));
    }
    for (const ev of securityEvents) {
      const row = document.createElement("div");
      row.className = "event-row";
      row.append(
        textNode("time", new Date(ev.created_at).toLocaleTimeString()),
        textNode("span", ev.kind, "event-kind"),
        textNode("code", ev.severity),
      );
      target.append(row);
    }
  }

  const panelLoaders = {
    overview: refreshOverview,
    tasks: refreshTaskHistory,
    memory: refreshMemories,
    events: refreshEvents,
    models: refreshModels,
    automation: refreshAutomation,
    agents: refreshAgents,
    simulations: refreshSimulations,
    security: refreshSecurity,
    logs: refreshLogs,
    config: refreshConfig,
  };

  function activatePanel(name, { focus = true, load = true } = {}) {
    if (!panelLoaders[name]) name = "overview";
    activePanel = name;
    document.querySelectorAll(".nav-item").forEach((item) => {
      const selected = item.dataset.panel === name;
      item.classList.toggle("active", selected);
      if (selected) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
    });
    document.querySelectorAll(".panel").forEach((panel) => {
      const selected = panel.id === `panel-${name}`;
      panel.classList.toggle("active", selected);
      panel.setAttribute("aria-hidden", String(!selected));
    });
    if (focus) $(`heading-${name}`)?.focus();
    if (load && state.token) panelLoaders[name]().catch((error) => notice(error.message, true));
  }

  function navigateToPanel(name) {
    const hash = `#${name}`;
    if (window.location.hash === hash) activatePanel(name);
    else window.location.hash = hash;
  }

  document.querySelectorAll(".nav-item").forEach((button) => {
    button.addEventListener("click", () => navigateToPanel(button.dataset.panel));
  });
  document.querySelectorAll("[data-goto]").forEach((button) => {
    button.addEventListener("click", () => navigateToPanel(button.dataset.goto));
  });
  window.addEventListener("hashchange", () => {
    activatePanel(window.location.hash.slice(1) || "overview");
  });
  activatePanel(window.location.hash.slice(1) || "overview", { focus: false });

  $("save-token").addEventListener("click", async (event) => {
    await withBusy([event.currentTarget], async () => {
      const previousToken = state.token;
      state.token = tokenInput.value.trim();
      if (previousToken !== state.token && state.socket) {
        const oldSocket = state.socket;
        state.socket = null;
        oldSocket.close();
        state.realtimeConnected = false;
      }
      if (state.reconnectTimer) {
        window.clearTimeout(state.reconnectTimer);
        state.reconnectTimer = null;
      }
      if (!state.token) {
        sessionStorage.removeItem("nexus-token");
        setConnection(false, "token necessário");
        return;
      }
      sessionStorage.setItem("nexus-token", state.token);
      try {
        await refreshOverview();
        if (activePanel !== "overview") await panelLoaders[activePanel]();
        notice("Conexão local estabelecida.");
      } catch (error) {
        setConnection(false, "falha de autenticação");
        if (error.message.includes("token local ausente ou inválido") || error.message.includes("HTTP 401")) {
          sessionStorage.removeItem("nexus-token");
          state.token = "";
        }
        notice(error.message, true);
      }
    });
  });

  bindRefreshButton("refresh", refreshOverview);
  bindRefreshButton("events-refresh", refreshEvents);
  bindRefreshButton("models-refresh", refreshModels);
  bindRefreshButton("memory-refresh", refreshMemories);
  bindRefreshButton("tasks-refresh", refreshTaskHistory);
  bindRefreshButton("automation-refresh", refreshAutomation);
  bindRefreshButton("agents-refresh", refreshAgents);
  bindRefreshButton("simulations-refresh", refreshSimulations);
  bindRefreshButton("security-refresh", refreshSecurity);
  bindRefreshButton("logs-refresh", refreshLogs);
  bindRefreshButton("config-refresh", refreshConfig);
  $("task-kind").addEventListener("change", () => refreshModels().catch((error) => notice(error.message, true)));
  $("notifications-enable").addEventListener("click", async (event) => {
    await withBusy([event.currentTarget], async () => {
      if (!("Notification" in window)) { notice("Este navegador não oferece notificações locais.", true); return; }
      try {
        const permission = await Notification.requestPermission();
        notice(permission === "granted" ? "Notificações ativadas." : "Permissão de notificação não concedida.", permission !== "granted");
      } catch (error) {
        notice(error.message, true);
      }
    });
  });

  $("task-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = event.submitter || $("task-form").querySelector('[type="submit"]');
    await withBusy([submit], async () => {
      $("task-state").textContent = "executando";
      $("task-state").className = "badge busy";
      $("task-result").textContent = "Aguardando o provedor configurado…";
      $("task-meta").textContent = "";
      let completion;
      try {
        const selection = $("task-model").value ? JSON.parse($("task-model").value) : {};
        const result = await api("/api/v1/tasks", { method: "POST", body: JSON.stringify({
          task: $("task-kind").value,
          prompt: $("task-prompt").value,
          system: $("task-system").value || null,
          ...selection,
        }) });
        completion = result.final_completion;
      } catch (error) {
        $("task-result").textContent = error.message;
        $("task-state").textContent = "falhou";
        $("task-state").className = "badge error";
        return;
      }

      $("task-result").textContent = completion.text;
      $("task-state").textContent = "concluída";
      $("task-state").className = "badge done";
      $("task-meta").textContent = `${completion.provider}/${completion.model} · ${completion.latency_ms} ms · ${completion.prompt_tokens ?? "?"}/${completion.completion_tokens ?? "?"} tokens · custo ${completion.estimated_cost_usd ?? "não configurado"}`;
      if ("Notification" in window && Notification.permission === "granted") {
        try {
          new Notification("NEXUS · tarefa concluída", { body: `${completion.provider}/${completion.model}` });
        } catch (error) {
          notice(error.message, true);
        }
      }
      const refreshResults = await Promise.allSettled([refreshOverview(), refreshTaskHistory()]);
      if (refreshResults.some((result) => result.status === "rejected")) {
        notice("Tarefa concluída. Não foi possível atualizar todos os painéis; use Atualizar para carregar os dados.", true);
      }
    });
  });

  $("memory-search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const submit = event.submitter || $("memory-search-form").querySelector('[type="submit"]');
    withBusy([submit], async () => {
      try {
        await refreshMemories($("memory-query").value);
      } catch (error) {
        notice(error.message, true);
      }
    });
  });
  $("memory-add-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = event.submitter || $("memory-add-form").querySelector('[type="submit"]');
    await withBusy([submit], async () => {
      try {
        await api("/api/v1/memories", { method: "POST", body: JSON.stringify({
          kind: $("memory-kind").value,
          title: $("memory-title").value,
          content: $("memory-content").value,
        }) });
      } catch (error) {
        notice(error.message, true);
        return;
      }
      $("memory-content").value = "";
      notice("Memória salva.");
      const refreshResults = await Promise.allSettled([refreshMemories(), refreshMemoryStats()]);
      if (refreshResults.some((result) => result.status === "rejected")) {
        notice("Memória salva, mas a lista não foi atualizada. Use Atualizar para recarregar.", true);
      }
    });
  });

  if (state.token) refreshOverview().catch(() => setConnection(false, "falha de autenticação"));
})();
