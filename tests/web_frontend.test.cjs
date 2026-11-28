const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

class FakeClassList {
  constructor() { this.values = new Set(); }
  add(name) { this.values.add(name); }
  remove(name) { this.values.delete(name); }
  contains(name) { return this.values.has(name); }
  toggle(name, force) {
    const enabled = force === undefined ? !this.contains(name) : force;
    if (enabled) this.add(name);
    else this.remove(name);
    return enabled;
  }
}

class FakeElement {
  constructor(id = "") {
    this.id = id;
    this.dataset = {};
    this.classList = new FakeClassList();
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.options = [];
    this.value = "";
    this.textContent = "";
    this.disabled = false;
    this.parent = null;
  }

  addEventListener(type, callback) {
    (this.listeners[type] ||= []).push(callback);
  }

  async dispatch(type, extras = {}) {
    const event = { currentTarget: this, preventDefault() {}, ...extras };
    for (const callback of this.listeners[type] || []) await callback(event);
  }

  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  append(...nodes) {
    for (const node of nodes) {
      if (node && typeof node === "object") node.parent = this;
      this.children.push(node);
    }
  }
  prepend(node) {
    if (node && typeof node === "object") node.parent = this;
    this.children.unshift(node);
  }
  replaceChildren(...nodes) {
    this.children = nodes;
    for (const node of nodes) if (node && typeof node === "object") node.parent = this;
    if (this.id === "task-model") this.options = nodes;
  }
  add(option) { this.options.push(option); }
  focus() {}
  querySelector(selector) {
    if (selector === '[type="submit"]') return this.submitButton || null;
    if (selector === ".empty") return this.children.find((child) => child.classList?.contains("empty")) || null;
    return null;
  }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter((child) => child !== this);
  }
  set className(value) {
    this._className = value;
    this.classList.values = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get className() { return this._className || ""; }
}

function makeDashboard(fetchImpl, WebSocketImpl = null) {
  const html = fs.readFileSync(path.join(__dirname, "../nexus_core/web/index.html"), "utf8");
  const elements = {};
  for (const match of html.matchAll(/\bid="([^"]+)"/g)) elements[match[1]] = new FakeElement(match[1]);

  const navItems = [...html.matchAll(/data-panel="([^"]+)"/g)].map((match) => {
    const item = new FakeElement();
    item.dataset.panel = match[1];
    return item;
  });
  const panels = [...html.matchAll(/id="panel-([^"]+)"/g)].map((match) => elements["panel-" + match[1]]);
  const gotoButtons = [...html.matchAll(/data-goto="([^"]+)"/g)].map((match) => {
    const button = new FakeElement();
    button.dataset.goto = match[1];
    return button;
  });
  for (const id of ["task-form", "memory-search-form", "memory-add-form"]) {
    elements[id].submitButton = new FakeElement();
  }

  const document = {
    getElementById: (id) => elements[id],
    createElement: () => new FakeElement(),
    querySelectorAll(selector) {
      if (selector === ".nav-item") return navItems;
      if (selector === ".panel") return panels;
      if (selector === "[data-goto]") return gotoButtons;
      return [];
    },
  };
  const windowListeners = {};
  const window = {
    location: { protocol: "http:", host: "localhost", hash: "" },
    addEventListener(type, callback) { windowListeners[type] = callback; },
    clearTimeout() {},
    setTimeout() { return 1; },
  };
  if (WebSocketImpl) window.WebSocket = WebSocketImpl;
  const sessionStorage = {
    getItem() { return null; },
    setItem() {},
    removeItem() {},
  };
  class FakeOption {
    constructor(text, value) { this.text = text; this.value = value; this.disabled = false; }
  }

  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../nexus_core/web/app.js"), "utf8"), {
    document,
    window,
    sessionStorage,
    fetch: fetchImpl,
    Option: FakeOption,
    ...(WebSocketImpl ? { WebSocket: WebSocketImpl } : {}),
    URLSearchParams,
    console,
  });
  return { elements, navItems, panels, window, windowListeners };
}

function response(status, body) {
  return { ok: status < 400, status, json: async () => body };
}

test("the active panel follows the URL and exposes its current state", async () => {
  const dashboard = makeDashboard(async () => response(200, {}));
  await dashboard.navItems.find((item) => item.dataset.panel === "tasks").dispatch("click");
  assert.equal(dashboard.window.location.hash, "#tasks");
  await dashboard.windowListeners.hashchange();
  assert.equal(dashboard.elements["panel-tasks"].attributes["aria-hidden"], "false");
  assert.equal(dashboard.elements["panel-overview"].attributes["aria-hidden"], "true");
  assert.equal(dashboard.navItems.find((item) => item.dataset.panel === "tasks").attributes["aria-current"], "page");
});

test("a completed task stays successful when a follow-up refresh fails", async () => {
  let statusCalls = 0;
  const fetchImpl = async (url, options = {}) => {
    if (url === "/api/v1/status") {
      statusCalls += 1;
      if (statusCalls > 1) return response(503, { detail: "status indisponível" });
      return response(200, {
        status: "ok", name: "NEXUS", version: "test", environment: "test",
        autonomy: { level: 1, name: "Leitura" }, events: { total: 0 }, memory: { total: 0 },
        sentinel: { connected: false, sample: null },
      });
    }
    if (url === "/api/v1/memories?limit=1&include_stats=true") return response(200, { items: [], stats: {} });
    if (url === "/api/v1/events?limit=6" || url === "/api/v1/events?limit=200") return response(200, { items: [] });
    if (url === "/api/v1/models") return response(200, { providers: [], routes: [], usage: {} });
    if (url === "/api/v1/tasks" && options.method === "POST") {
      return response(200, { final_completion: {
        text: "resultado concluído", provider: "local", model: "test", latency_ms: 4,
        prompt_tokens: 2, completion_tokens: 3, estimated_cost_usd: 0,
      } });
    }
    return response(200, {});
  };
  const dashboard = makeDashboard(fetchImpl);
  dashboard.elements["api-token"].value = "token-de-teste";
  await dashboard.elements["save-token"].dispatch("click");
  dashboard.elements["task-kind"].value = "reasoning";
  dashboard.elements["task-prompt"].value = "Faça uma análise";
  await dashboard.elements["task-form"].dispatch("submit", {
    submitter: dashboard.elements["task-form"].submitButton,
  });
  assert.equal(dashboard.elements["task-state"].textContent, "concluída");
  assert.equal(dashboard.elements["task-result"].textContent, "resultado concluído");
  assert.match(dashboard.elements.notice.textContent, /Tarefa concluída/);
});

test("realtime sends auth and updates recent events", async () => {
  class FakeWebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static instances = [];
    constructor(url) {
      this.url = url;
      this.readyState = FakeWebSocket.CONNECTING;
      this.listeners = {};
      this.sent = [];
      FakeWebSocket.instances.push(this);
    }
    addEventListener(type, callback) { this.listeners[type] = callback; }
    send(message) { this.sent.push(message); }
    open() {
      this.readyState = FakeWebSocket.OPEN;
      this.listeners.open();
    }
    receive(frame) { this.listeners.message({ data: JSON.stringify(frame) }); }
    close() { this.readyState = 3; }
  }
  FakeWebSocket.instances = [];
  const fetchImpl = async (url) => {
    if (url === "/api/v1/status") return response(200, {
      status: "ok", name: "NEXUS", version: "test", environment: "test",
      autonomy: { level: 1, name: "Leitura" }, events: { total: 0 }, memory: { total: 0 },
      sentinel: { connected: false, sample: null },
    });
    if (url === "/api/v1/memories?limit=1&include_stats=true") return response(200, { items: [], stats: {} });
    if (url === "/api/v1/events?limit=6") return response(200, { items: [] });
    if (url === "/api/v1/models") return response(200, { providers: [], routes: [], usage: {} });
    return response(200, {});
  };
  const dashboard = makeDashboard(fetchImpl, FakeWebSocket);
  dashboard.elements["api-token"].value = "token-de-teste";
  await dashboard.elements["save-token"].dispatch("click");
  const socket = FakeWebSocket.instances[0];
  assert.match(socket.url, /\/api\/v1\/ws\/events\?replay=30/);
  socket.open();
  assert.deepEqual(JSON.parse(socket.sent[0]), { type: "auth", token: "token-de-teste" });
  socket.receive({ type: "auth.ok" });
  socket.receive({ type: "event", event: {
    event_id: "evt-1", created_at: new Date().toISOString(), kind: "system.heartbeat", severity: "info",
  } });
  assert.equal(dashboard.elements["events-value"].textContent, "1");
  assert.equal(dashboard.elements["recent-events"].children[0].children[1].textContent, "system.heartbeat");
});
