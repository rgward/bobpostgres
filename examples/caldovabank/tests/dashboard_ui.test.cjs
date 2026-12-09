"use strict";
const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "..", "app", "static", "dashboard.js"), "utf8");
const template = fs.readFileSync(path.join(__dirname, "..", "app", "templates", "index.html"), "utf8");
const now = 1800000000000;
function harness() {
  class Element {
    constructor() {
      this.textContent = ""; this.children = []; this.attributes = {}; this.dataset = {};
      this.disabled = false; this.value = "64"; this.handlers = {}; this.selectors = new Map();
      this.classes = new Set(); this.additions = 0;
      this.classList = {
        add: name => { this.classes.add(name); this.additions++; },
        remove: name => this.classes.delete(name),
        contains: name => this.classes.has(name),
      };
    }
    querySelector(selector) {
      if (!this.selectors.has(selector)) this.selectors.set(selector, new Element());
      return this.selectors.get(selector);
    }
    setAttribute(key, value) { this.attributes[key] = value; }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    addEventListener(event, callback) { this.handlers[event] = callback; }
  }
  const root = new Element(), intervals = [], requests = [];
  root.querySelector("#run-window").dataset.scale = "16,000";
  root.querySelector("#skip-warmup").checked = /id="skip-warmup"[^>]*\bchecked\b/.test(template);
  const flows = ["#selfhost", "#horizon"].map(name => root.querySelector(name).querySelector(".flow"));
  const context = vm.createContext({
    console, Set, Math, Number, JSON, Object, Date: class extends Date { static now() { return now; } },
    document: {
      querySelector: selector => root.querySelector(selector),
      querySelectorAll: () => flows,
      createElementNS: (_, tag) => Object.assign(new Element(), {tag}),
    },
    window: {location: {replace: value => { context.redirect = value; }}},
    AbortSignal: {timeout: () => undefined},
    fetch: (url, options) => { requests.push({url, options}); return new Promise(() => {}); },
    setInterval: callback => intervals.push(callback), setTimeout: () => {},
  });
  vm.runInContext(source, context);
  vm.runInContext('disconnected = false; receivedAt = Date.now();', context);
  return {
    context, requests, flows, intervals,
    element: selector => root.querySelector(selector),
    run: code => vm.runInContext(code, context),
    render: state => { context.state = state; vm.runInContext("render(state)", context); },
  };
}
function target(overrides = {}) {
  return {
    phase: "running", actual_start: now / 1000 - 2, heartbeat: now / 1000,
    inventory: {cores: 8, memory_gib: 64},
    current: {tps: 1234, transactions: 2468, latency_ms: 3.2, errors: 0, first_transaction_at: now / 1000 - 2},
    samples: [{observed_at: now / 1000 - 1, elapsed: 1, tps: 1200}],
    ...overrides,
  };
}
function state(overrides = {}) {
  return {
    id: "run-1", phase: "running", config: {clients: 64, threads: 8, warmup: 30, duration: 300},
    preflight: {ready: true}, targets: {selfhost: target(), horizon: target()}, ...overrides,
  };
}
test("live metrics use backend commits, not shipping acknowledgements or inferred totals", () => {
  const h = harness();
  h.render(state());
  assert.match(h.element('[data-target="selfhost"][data-metric="tps"]').textContent, /1.?234/);
  assert.match(h.element('[data-target="selfhost"][data-metric="total"]').textContent, /2.?468/);
  assert.equal(h.element('[data-target="horizon"][data-metric="latency"]').textContent, "3.2 ms");
  assert.equal(h.element('[data-target="horizon"][data-metric="errors"]').textContent, "0");
  assert.equal(h.element("#start").disabled, true);
  assert.equal(h.element("#cancel").disabled, false);
});
test("cancellation waits for worker acknowledgments, then restores run controls", () => {
  const h = harness();
  h.render(state({cancel: true}));
  assert.equal(h.element("#phase").textContent, "Cancelling");
  assert.equal(h.element("#start").disabled, true);
  assert.match(h.element("#notice").textContent, /Waiting for both workers/);
  for (const phase of ["cancelled", "failed"]) {
    h.render(state({phase, cancel: true, targets: {
      selfhost: target({phase}), horizon: target({phase}),
    }}));
    assert.equal(h.element("#phase").textContent, phase);
    assert.equal(h.element("#start").disabled, false);
    assert.doesNotMatch(h.element("#notice").textContent, /Waiting for both workers/);
    assert.match(h.element("#notice").textContent, /cancelled|failed/);
  }
});
test("native progress keeps live TPS without inventing a cumulative commit count", () => {
  const h = harness();
  h.render(state({targets: {
    selfhost: target({current: {tps: 4321, transactions: null, latency_ms: 1.2, errors: 0}}),
    horizon: target(),
  }}));
  assert.match(h.element('[data-target="selfhost"][data-metric="tps"]').textContent, /4.?321/);
  assert.equal(h.element('[data-target="selfhost"][data-metric="total"]').textContent, "—");
  assert.match(h.element("#selfhost").querySelector(".activity").textContent, /commit total available at completion/);
  assert.equal(h.element('[data-improvement="total"]').hidden, true);
});
test("deployment headings show observed cores without inventing a matched configuration", () => {
  const h = harness();
  h.render(state({targets: {selfhost: target(), horizon: target({inventory: {cores: 16, memory_gib: 128}})}}));
  assert.equal(h.element('[data-cores="selfhost"]').textContent, "8 vCPUs");
  assert.equal(h.element('[data-cores="horizon"]').textContent, "16 vCores");
  h.render(state({targets: {}, health: {selfhost: {cores: 4}}}));
  assert.equal(h.element('[data-cores="selfhost"]').textContent, "4 vCPUs");
  assert.equal(h.element('[data-cores="horizon"]').textContent, "Cores not observed");
});
test("HorizonDB badges calculate higher throughput and lower latency/errors from actual values", () => {
  const h = harness();
  h.render(state({targets: {
    selfhost: target({current: {tps: 1000, transactions: 2000, latency_ms: 18, errors: 4}}),
    horizon: target({current: {tps: 3000, transactions: 6000, latency_ms: 6, errors: 0}}),
  }}));
  assert.equal(h.element('[data-improvement="tps"]').textContent, "+200%");
  assert.equal(h.element('[data-improvement="total"]').textContent, "+200%");
  assert.equal(h.element('[data-improvement="latency"]').textContent, "66.7% lower");
  assert.equal(h.element('[data-improvement="errors"]').textContent, "100% lower");
  assert.equal(h.element('[data-improvement="tps"]').hidden, false);
});
test("badges hide ties, regressions, zero baselines, missing, stale and invalid comparisons", () => {
  const h = harness();
  h.render(state());
  assert.equal(h.element('[data-improvement="tps"]').hidden, true);
  h.render(state({targets: {
    selfhost: target({current: {tps: 0, transactions: 0, latency_ms: null, errors: 0}}),
    horizon: target(),
  }}));
  for (const key of ["tps", "total", "latency", "errors"])
    assert.equal(h.element(`[data-improvement="${key}"]`).hidden, true);
  const better = {selfhost: target(), horizon: target({current: {tps: 4000, transactions: 8000, latency_ms: 1, errors: 0}})};
  h.render(state({targets: better}));
  assert.equal(h.element('[data-improvement="tps"]').hidden, false);
  for (const overrides of [{phase: "failed"}, {phase: "cancelled"}, {cancel: true},
    {targets: {...better, selfhost: target({stale: true})}}]) {
    h.render(state({targets: better, ...overrides}));
    assert.equal(h.element('[data-improvement="tps"]').hidden, true);
    assert.equal(h.element('[data-improvement="tps"]').textContent, "");
  }
});
test("warm-up including its verifying subphase cannot leak into metrics or chart", () => {
  const h = harness();
  h.render(state({phase: "warming", targets: {selfhost: target({phase: "verifying"}), horizon: target({phase: "warming"})}}));
  assert.equal(h.element('[data-target="selfhost"][data-metric="tps"]').textContent, "—");
  assert.equal(h.element("#chart").children.filter(e => e.tag === "polyline").length, 0);
  assert.equal(h.flows[0].additions, 0);
});
test("failed warm-up cannot masquerade as partial measured transactions", () => {
  const h = harness();
  h.render(state({phase: "failed", targets: {
    selfhost: target({phase: "failed", actual_start: undefined}),
    horizon: target({phase: "cancelled", actual_start: undefined}),
  }}));
  assert.equal(h.element('[data-target="selfhost"][data-metric="total"]').textContent, "—");
  assert.equal(h.element("#chart").children.filter(e => e.tag === "polyline").length, 0);
});
test("stale workers withhold live metrics, retain labelled history and block improvements", () => {
  const h = harness();
  h.render(state({targets: {selfhost: target({heartbeat: now / 1000 - 50}), horizon: target()}}));
  assert.equal(h.element('[data-target="selfhost"][data-metric="tps"]').textContent, "—");
  assert.match(h.element("#notice").textContent, /stale/);
  assert.equal(h.element('[data-improvement="tps"]').hidden, true);
  assert.equal(h.element("#chart").children.filter(e => e.tag === "polyline").length, 2);
});
test("chart shares actual timestamps and a zero baseline; no invented first sample", () => {
  const h = harness();
  h.render(state({targets: {
    selfhost: target({samples: [{observed_at: now / 1000 - 1, tps: 10}]}),
    horizon: target({samples: [{observed_at: now / 1000, tps: 20}]}),
  }}));
  const plots = h.element("#chart").children.filter(e => e.tag === "polyline");
  const [pgX, pgY] = plots[0].attributes.points.split(",").map(Number);
  const [hzX, hzY] = plots[1].attributes.points.split(",").map(Number);
  assert.ok(pgX < hzX, "timestamp difference is preserved");
  assert.ok(Math.abs((115 - hzY) / (115 - pgY) - 2) < 0.001, "shared zero-based y scale");
  assert.ok(!plots[0].attributes.points.includes(" "), "no synthetic zero sample");
  assert.ok(h.element("#chart").children.some(e => e.tag === "text" && e.textContent === "0"));
  assert.ok(h.element("#chart").children.some(e => /UTC/.test(e.textContent)));
});
test("slow pulse is not restarted by polls and resumes after telemetry recovers", () => {
  const h = harness();
  h.render(state());
  h.render(state());
  assert.equal(h.flows[0].additions, 1);
  h.render(state({id: "old-run", targets: {selfhost: target({actual_start: now / 1000 - 20}), horizon: target({actual_start: now / 1000 - 20})}}));
  assert.equal(h.flows[0].additions, 1);
  h.render(state({targets: {selfhost: target({stale: true}), horizon: target()}}));
  assert.equal(h.flows[0].classes.has("start-pass"), false);
  h.render(state({id: "new-run"}));
  assert.equal(h.flows[0].additions, 2);
});
test("connection loss clears live values and disables mutations without inferring completion", () => {
  const h = harness();
  h.render(state());
  h.run("disconnected = true; render(latest)");
  assert.equal(h.element('[data-target="selfhost"][data-metric="total"]').textContent, "—");
  assert.equal(h.element("#countdown").textContent, "—");
  assert.equal(h.element("#start").disabled, true);
  assert.equal(h.element("#cancel").disabled, true);
  assert.equal(h.flows[0].classes.has("start-pass"), false);
});
test("aging heartbeat and status watchdog clear live values without waiting for another poll", () => {
  const h = harness();
  h.render(state());
  h.run("receivedAt = Date.now() - 13000");
  h.intervals[0]();
  assert.equal(h.element('[data-target="selfhost"][data-metric="tps"]').textContent, "—");
  assert.equal(h.element("#phase").textContent, "Stale telemetry");
  assert.equal(h.element("#start").disabled, true);
});
test("verified final history remains available and failed runs never advertise an improvement", () => {
  const h = harness();
  const result = {verified: true, transactions: 9000, tps: 30, latency_ms: 1.5, errors: 2};
  const complete = target({phase: "completed", result, actual_finished: now / 1000});
  h.render(state({phase: "completed", targets: {selfhost: complete, horizon: complete}}));
  assert.match(h.element("#result").textContent, /both database history counts verified/);
  h.run("disconnected = true; render(latest)");
  assert.match(h.element('[data-target="selfhost"][data-metric="total"]').textContent, /9.?000/);
  h.run("disconnected = false");
  h.render(state({phase: "failed", targets: {selfhost: complete, horizon: complete}}));
  assert.equal(h.element('[data-improvement="tps"]').hidden, true);
  assert.match(h.element("#result").textContent, /not a completed comparison/);
});
test("preflight, maintenance, active run and cancellation safeguards gate controls", () => {
  const h = harness();
  h.render(state({phase: "idle", targets: {}}));
  assert.equal(h.element("#start").disabled, false);
  h.render(state({phase: "idle", preflight: {ready: false, errors: ["Mismatch"]}, targets: {}}));
  assert.equal(h.element("#start").disabled, true);
  assert.match(h.element("#notice").textContent, /setup is incomplete/);
  h.render(state({phase: "idle", maintenance: {id: "maintenance", done: false}, targets: {}}));
  assert.equal(h.element("#start").disabled, true);
  h.render(state({cancel: true}));
  assert.equal(h.element("#cancel").disabled, true);
  assert.equal(h.element("#start").disabled, true);
});
test("missing inventories produce one setup message instead of a wall of mismatches", () => {
  const h = harness();
  h.render(state({
    phase: "idle", targets: {}, health: {},
    preflight: {ready: false, errors: Array(40).fill("Mismatch or unknown: server_version_num")},
  }));
  assert.match(h.element("#notice").textContent, /Waiting for verified worker reports/);
  assert.ok(h.element("#notice").textContent.length < 180);
  assert.doesNotMatch(h.element("#notice").textContent, /Mismatch or unknown/);
  assert.equal(h.element("#start").disabled, true);
});
test("setup failure and seeding remain explicit without dumping all missing checks", () => {
  const h = harness();
  h.render(state({
    phase: "idle", targets: {}, preflight: {ready: false},
    bootstrap: {horizon: {phase: "failed", detail: "No observed HorizonDB version pin"}},
  }));
  assert.match(h.element("#notice").textContent, /needs attention: No observed HorizonDB version pin/);
  h.render(state({
    phase: "idle", targets: {}, preflight: {ready: false},
    maintenance: {id: "seed", operation: "seed", done: false},
  }));
  assert.match(h.element("#notice").textContent, /Loading the banking dataset/);
  assert.equal(h.element("#start").disabled, true);
});
test("observed configuration mismatch retains the first failure and a concise count", () => {
  const h = harness();
  h.render(state({
    phase: "idle", targets: {},
    health: {selfhost: {server_version_num: 170006}, horizon: {server_version_num: 170007}},
    preflight: {ready: false, errors: ["Mismatch: server_version_num", "Second check", "Third check"]},
  }));
  assert.equal(h.element("#notice").textContent, "Comparison blocked: Mismatch: server_version_num (+2 additional checks).");
  assert.equal(h.element("#start").disabled, true);
});
test("run and cancel mutations preserve control header, matched sessions and double-click protection", async () => {
  const h = harness();
  h.render(state({phase: "idle", targets: {}}));
  h.element("#clients").value = "32";
  h.context.fetch = async (url, options) => {
    h.requests.push({url, options});
    return {ok: true, json: async () => ({id: "owned-run", phase: "preparing", config: {duration: 300}})};
  };
  await h.element("#start").handlers.click();
  const request = h.requests.find(r => r.url === "/api/runs");
  assert.deepEqual(JSON.parse(request.options.body), {clients: 32, threads: 32, warmup: 0, duration: 300});
  assert.equal(request.options.headers["X-Caldova-Control"], "1");
  assert.equal(request.options.credentials, "same-origin");
  await h.element("#start").handlers.click();
  assert.equal(h.requests.filter(r => r.url === "/api/runs").length, 1);
  await h.element("#cancel").handlers.click();
  assert.ok(h.requests.some(r => r.url === "/api/runs/owned-run/cancel"));
  assert.equal(h.element("#cancel").disabled, true);
});
test("access failures remain explicit without redirecting to a removed login", async () => {
  const h = harness();
  h.context.fetch = async () => ({ok: false, status: 403, statusText: "Forbidden", json: async () => ({detail: "IP access denied"})});
  await assert.rejects(h.run('api("/api/status")'), /IP access denied/);
  assert.notEqual(h.context.redirect, "/login");
});

test("skip warm-up defaults to checked, submits zero on both targets and locks during active runs", async () => {
  const h = harness();
  h.render(state({phase: "idle", targets: {}}));
  assert.equal(h.element("#skip-warmup").disabled, false);
  assert.equal(h.element("#skip-warmup").checked, true);
  h.element("#skip-warmup").handlers.change();
  assert.match(h.element("#run-window").textContent, /warm-up skipped/);
  h.context.fetch = async (url, options) => {
    h.requests.push({url, options});
    return {ok: true, json: async () => ({id: "skip-run", phase: "preparing", config: {warmup: 0, duration: 300}})};
  };
  await h.element("#start").handlers.click();
  const request = h.requests.find(r => r.url === "/api/runs");
  assert.equal(JSON.parse(request.options.body).warmup, 0);
  assert.equal(h.element("#skip-warmup").disabled, true);
  h.render(state({phase: "warming", config: {warmup: 0, duration: 300}, warmup_at: now / 1000}));
  assert.equal(h.element("#flow-status").textContent, "Warm-up skipped; synchronizing");
  assert.doesNotMatch(h.element("#countdown").textContent, /warm-up/);
});

test("unchecking skip warm-up explicitly enables the 30-second warm-up", async () => {
  const h = harness();
  h.render(state({phase: "idle", targets: {}}));
  h.element("#skip-warmup").checked = false;
  h.element("#skip-warmup").handlers.change();
  assert.match(h.element("#run-window").textContent, /30s excluded warm-up/);
  h.context.fetch = async (url, options) => {
    h.requests.push({url, options});
    return {ok: true, json: async () => ({id: "warm-run", phase: "preparing", config: {warmup: 30, duration: 300}})};
  };
  await h.element("#start").handlers.click();
  assert.equal(JSON.parse(h.requests.find(r => r.url === "/api/runs").options.body).warmup, 30);
});
