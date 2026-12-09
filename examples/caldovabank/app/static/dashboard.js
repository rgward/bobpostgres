"use strict";
const $ = selector => document.querySelector(selector);
const terminal = new Set(["completed", "failed", "cancelled", "idle"]);
const measured = new Set(["running", "verifying", "completed", "failed", "cancelled"]);
const names = ["selfhost", "horizon"];
const ns = "http://www.w3.org/2000/svg";
let latest = null, disconnected = true, pending = false, receivedAt = 0;
const number = (value, digits = 0) => Number.isFinite(value)
  ? value.toLocaleString(undefined, {maximumFractionDigits: digits}) : "—";
const seconds = value => Number.isFinite(value) ? `${number(value, 1)} s` : "—";
function svgElement(tag, attributes, text) {
  const element = document.createElementNS(ns, tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text !== undefined) element.textContent = text;
  return element;
}
function sampleTime(sample, target) {
  if (Number.isFinite(sample.observed_at)) return sample.observed_at;
  if (Number.isFinite(sample.timestamp)) return sample.timestamp;
  return Number.isFinite(target.actual_start) && Number.isFinite(sample.elapsed)
    ? target.actual_start + sample.elapsed : null;
}
function chart(targets, phase) {
  const svg = $("#chart");
  const series = names.map(name => {
    const target = targets[name] || {};
    return measured.has(phase) && measured.has(target.phase) && Number.isFinite(target.actual_start) ? (target.samples || [])
      .map(sample => ({time: sampleTime(sample, target), tps: sample.tps}))
      .filter(point => Number.isFinite(point.time) && Number.isFinite(point.tps) && point.tps >= 0)
      .sort((a, b) => a.time - b.time) : [];
  });
  const all = series.flat();
  svg.replaceChildren(svgElement("title", {}, "Actual measured committed TPS; common timestamps and zero-based scale; warm-up excluded"));
  if (!all.length) {
    svg.append(svgElement("text", {x: 42, y: 65}, "Waiting for measured samples"));
    $("#chart-status").textContent = "No measured samples";
    return;
  }
  const starts = names.map(name => targets[name]?.actual_start).filter(Number.isFinite);
  const minX = Math.min(...starts, ...all.map(point => point.time));
  const maxX = Math.max(...all.map(point => point.time));
  const span = Math.max(1, maxX - minX);
  const maxY = Math.max(1, ...all.map(point => point.tps)) * 1.1;
  for (let i = 0; i <= 3; i++) {
    const y = 115 - i * 31;
    svg.append(svgElement("line", {x1: 48, y1: y, x2: 374, y2: y, class: "gridline"}));
    svg.append(svgElement("text", {x: 2, y: y + 3}, number(maxY * i / 3)));
  }
  series.forEach((points, index) => {
    if (!points.length) return;
    const coordinates = points.map(point => `${48 + (point.time - minX) / span * 326},${115 - point.tps / maxY * 93}`).join(" ");
    svg.append(svgElement("polyline", {points: coordinates, class: `series-${names[index]}`}));
    for (const point of points) svg.append(svgElement("circle", {
      cx: 48 + (point.time - minX) / span * 326, cy: 115 - point.tps / maxY * 93,
      r: 1.5, class: `point-${names[index]}`,
    }));
  });
  const stamp = value => new Date(value * 1000).toISOString().slice(11, 19);
  svg.append(svgElement("text", {x: 48, y: 138}, `${stamp(minX)} UTC`));
  svg.append(svgElement("text", {x: 374, y: 138, "text-anchor": "end"}, `${stamp(maxX)} UTC`));
  $("#chart-status").textContent = `${number(maxX - minX, 1)}s observed`;
}
async function api(path, method = "GET", body) {
  const response = await fetch(path, {
    method, credentials: "same-origin", cache: "no-store",
    headers: {"Content-Type": "application/json", ...(method !== "GET" ? {"X-Caldova-Control": "1"} : {})},
    ...(body === undefined ? {} : {body: JSON.stringify(body)}),
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try { message = (await response.json()).detail || message; } catch (_) { /* Non-JSON response. */ }
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }
  return response.json();
}
function isStale(target) {
  return disconnected || Date.now() - receivedAt > 12000 || (!terminal.has(target.phase) &&
    (target.stale || !Number.isFinite(target.heartbeat) || Date.now() / 1000 - target.heartbeat > 45));
}
function metricData(target) {
  if (!measured.has(latest?.phase) || !measured.has(target.phase) || !Number.isFinite(target.actual_start)) return {};
  if (target.result?.verified === true) return target.result;
  return isStale(target) ? {} : (target.current || {});
}
function controls() {
  const active = latest && !terminal.has(latest.phase);
  const maintenance = latest?.maintenance && !latest.maintenance.done && latest.maintenance.id;
  $("#start").disabled = disconnected || pending || active || !latest?.preflight?.ready || Boolean(maintenance);
  $("#clients").disabled = disconnected || pending || active;
  $("#skip-warmup").disabled = disconnected || pending || active;
  const warmup = active ? latest.config?.warmup : $("#skip-warmup").checked ? 0 : 30;
  const jobs = active ? latest.config?.threads : Math.min(64, Number($("#clients").value));
  $("#run-window").textContent = `${jobs} native jobs · scale ${$("#run-window").dataset.scale} · ${warmup === 0 ? "warm-up skipped" : `${warmup}s excluded warm-up`} · 300s measured`;
  $("#cancel").disabled = disconnected || pending || !active || !latest?.id || Boolean(latest.cancel);
}
function readinessNotice(state) {
  const setup = state.maintenance;
  if (["seed", "reinitialize"].includes(setup?.operation) && !setup.done) {
    return "Loading the banking dataset on both databases. The comparison stays disabled until loading and verification finish.";
  }
  if (setup?.done && setup.success === false) return "Database maintenance failed. Inspect retained worker evidence before retrying; the comparison is disabled.";
  if (state.preflight?.ready) return "Both workers passed preflight. Ready for a real SQL comparison.";
  const failed = Object.values(state.bootstrap || {}).filter(value => value.phase === "failed");
  if (failed.length) {
    return `Database setup needs attention: ${failed[0].detail || failed[0].error || "Bootstrap did not finish"}. The comparison is disabled.`;
  }
  const missing = names.filter(name => !Number.isFinite(state.health?.[name]?.server_version_num));
  if (missing.length) {
    return "Database setup is incomplete. Waiting for verified worker reports before enabling the comparison.";
  }
  const errors = state.preflight?.errors || [];
  return `Comparison blocked: ${errors[0] || "Worker verification is pending"}${errors.length > 1 ? ` (+${errors.length - 1} additional checks)` : ""}.`;
}
function animateStart(state) {
  if (!state.id || state.cancel || state.phase !== "running") return;
  const starts = names.map(name => state.targets?.[name]?.actual_start).filter(Number.isFinite);
  if (!starts.length || Math.min(...starts) > Date.now() / 1000) return;
  if (!names.every(name => Number.isFinite(state.targets?.[name]?.current?.first_transaction_at))) return;
  if (names.some(name => isStale(state.targets?.[name] || {}))) return;
  document.querySelectorAll(".flow").forEach(flow => {
    if (!flow.classList.contains("start-pass")) flow.classList.add("start-pass");
  });
}
function render(state) {
  latest = state;
  const targets = state.targets || {};
  $("#phase").textContent = state.cancel && !terminal.has(state.phase) ? "Cancelling" : state.phase;
  let stale = false;
  for (const name of names) {
    const target = targets[name] || {}, card = $(`#${name}`);
    const old = isStale(target);
    stale ||= old && !terminal.has(state.phase);
    const data = metricData(target);
    const values = {
      tps: number(data.tps), total: number(data.transactions),
      latency: Number.isFinite(data.latency_ms) ? `${number(data.latency_ms, 1)} ms` : "—",
      errors: number(data.errors),
    };
    for (const [key, value] of Object.entries(values))
      $(`[data-target="${name}"][data-metric="${key}"]`).textContent = value;
    const inv = target.inventory || state.health?.[name] || {};
    $(`[data-cores="${name}"]`).textContent = Number.isInteger(inv.cores) && inv.cores > 0
      ? `${inv.cores} ${name === "horizon" ? "vCores" : "vCPUs"}` : "Cores not observed";
    card.querySelector(".config").textContent = Number.isFinite(inv.cores) && Number.isFinite(inv.memory_gib)
      ? `${inv.cores} ${name === "horizon" ? "vCores" : "vCPUs"} · ${inv.memory_gib} GiB observed` : "Configuration not observed";
    card.querySelector(".worker-state").textContent = old && !terminal.has(target.phase)
      ? "Stale / no telemetry" : (target.phase || "Awaiting run");
    const age = Number.isFinite(target.heartbeat) ? Math.max(0, Date.now() / 1000 - target.heartbeat) : null;
    card.querySelector(".activity").textContent = target.error ? `${target.error}: ${target.detail || "Inspect technical evidence"}` :
      `${Number.isFinite(data.transactions) ? `${number(data.transactions)} measured commits` : "Native progress; commit total available at completion"}${old ? " · stale telemetry" : ""}${age === null ? "" : ` · heartbeat ${number(age)}s ago`}`;
    card.querySelector(".verified").textContent = target.result?.verified === true ? "History verified" :
      target.phase === "failed" ? "Failed / invalid" : "Not verified";
    if (old || state.cancel || state.phase !== "running") card.querySelector(".flow").classList.remove("start-pass");
  }
  const a = metricData(targets.selfhost || {}).tps, b = metricData(targets.horizon || {}).tps;
  const finalVerified = state.phase !== "completed" || names.every(name => targets[name]?.result?.verified === true);
  const valid = finalVerified && !stale && !disconnected && !state.cancel && ["running", "verifying", "completed"].includes(state.phase) && a > 0 && b > 0;
  const pg = metricData(targets.selfhost || {}), hz = metricData(targets.horizon || {});
  for (const [key, field, lower] of [
    ["tps", "tps", false], ["total", "transactions", false],
    ["latency", "latency_ms", true], ["errors", "errors", true],
  ]) {
    const badge = $(`[data-improvement="${key}"]`), baseline = pg[field], comparison = hz[field];
    const gain = Number.isFinite(baseline) && baseline > 0 && Number.isFinite(comparison) && comparison >= 0
      ? (lower ? baseline - comparison : comparison - baseline) / baseline * 100 : null;
    badge.hidden = !valid || !Number.isFinite(gain) || gain < 0.05;
    badge.textContent = badge.hidden ? "" : lower ? `${number(gain, 1)}% lower` : `+${number(gain, 1)}%`;
    badge.title = badge.hidden ? "" : `HorizonDB versus PostgreSQL · ${state.phase === "completed" ? "verified final" : "native interval live"}`;
  }
  $("#notice").textContent = state.failure || (stale ? "Worker telemetry is stale or unavailable. Live values are withheld; retained samples are historical. Ownership is retained; do not assume the process stopped." :
    state.phase === "idle" ? readinessNotice(state) :
    state.cancel && !terminal.has(state.phase) ? "Cancellation requested. Waiting for both workers to stop; no success is inferred." :
    state.phase === "warming" ? "Warm-up activity is excluded. Measurement starts only after both workers reach the barrier." :
    state.phase === "completed" ? "Paired run completed. Committed transaction counts are verified against database history." :
    state.phase === "failed" ? "Paired run failed / invalid. Inspect worker evidence; available observations are not a successful comparison." :
    state.phase === "cancelled" ? "Run cancelled. Partial observations are not a completed comparison." :
    "Real SQL commits only. Final counts require authoritative database history verification.");
  $("#result").hidden = !terminal.has(state.phase) || state.phase === "idle";
  $("#result").textContent = state.phase === "completed" ? "Measurement complete · both database history counts verified." : `Run ${state.phase} · not a completed comparison.`;
  chart(targets, state.phase);
  animateStart(state);
  controls();
  timing();
}
function timing() {
  if (!latest) return;
  const now = Date.now() / 1000, duration = latest.config?.duration;
  const targets = latest.targets || {};
  const starts = names.map(name => targets[name]?.actual_start).filter(Number.isFinite);
  const finished = names.map(name => targets[name]?.actual_finished).filter(Number.isFinite);
  const active = !terminal.has(latest.phase);
  const observedEnds = names.flatMap(name => {
    const target = targets[name] || {};
    const sample = target.current || {};
    const at = Number.isFinite(target.actual_finished) ? target.actual_finished : sampleTime(sample, target);
    return Number.isFinite(at) ? [at] : [];
  });
  const end = finished.length === 2 ? Math.max(...finished) : active ? now :
    observedEnds.length ? Math.max(...observedEnds) : null;
  const elapsed = starts.length && end !== null ? Math.max(0, end - Math.min(...starts)) : null;
  const warmupRemaining = latest.phase === "warming" && Number.isFinite(latest.warmup_at) && latest.config?.warmup > 0
    ? Math.max(0, latest.warmup_at + latest.config.warmup - now) : null;
  $("#countdown").textContent = disconnected || Date.now() - receivedAt > 12000 ? "—" :
    warmupRemaining !== null ? `${Math.ceil(warmupRemaining)}s warm-up` :
    active && latest.phase === "running" && elapsed !== null && Number.isFinite(duration) ? `${Math.ceil(Math.max(0, duration - elapsed))}s measured` : "—";
  $("#flow-status").textContent = disconnected ? "Telemetry unavailable" : latest.phase === "running" && starts.length
    ? "Measured SQL activity" : latest.phase === "warming"
      ? latest.config?.warmup === 0 ? "Warm-up skipped; synchronizing" : "Warm-up excluded" : latest.phase;
  for (const name of names) {
    const target = targets[name] || {};
    const end = target.actual_finished ?? now;
    const progress = measured.has(target.phase) && Number.isFinite(target.actual_start) && duration > 0 && !isStale(target)
      ? Math.min(100, Math.max(0, (end - target.actual_start) / duration * 100)) : 0;
    $(`#${name}`).querySelector(".run-progress").value = progress;
  }
}
async function poll() {
  try {
    const state = await api("/api/status");
    disconnected = false;
    receivedAt = Date.now();
    render(state);
  } catch (error) {
    disconnected = true;
    if (latest) render(latest);
    $("#phase").textContent = "Disconnected";
    $("#notice").textContent = `Telemetry unavailable: ${error.message}. Live values withheld; the durable run may still be active.`;
    controls();
  }
  setTimeout(poll, 2000);
}
$("#skip-warmup").addEventListener("change", controls);
$("#clients").addEventListener("change", controls);
$("#start").addEventListener("click", async () => {
  if ($("#start").disabled || pending) return;
  pending = true;
  controls();
  try {
    const clients = Number($("#clients").value);
    const warmup = $("#skip-warmup").checked ? 0 : 30;
    const state = await api("/api/runs", "POST", {clients, threads: Math.min(64, clients), warmup, duration: 300});
    render({...state, preflight: latest?.preflight, health: latest?.health});
  } catch (error) { $("#notice").textContent = error.message; }
  finally { pending = false; controls(); }
});
$("#cancel").addEventListener("click", async () => {
  if ($("#cancel").disabled || !latest?.id || pending) return;
  const id = latest.id;
  pending = true;
  controls();
  try {
    await api(`/api/runs/${encodeURIComponent(id)}/cancel`, "POST", {});
    if (latest.id === id) render({...latest, cancel: true});
  } catch (error) { $("#notice").textContent = error.message; }
  finally { pending = false; controls(); }
});
setInterval(() => {
  if (latest && !disconnected && Date.now() - receivedAt > 12000) {
    disconnected = true;
    render(latest);
    $("#phase").textContent = "Stale telemetry";
  } else if (latest && names.some(name => {
    const target = latest.targets?.[name];
    return target && !terminal.has(target.phase) && isStale(target);
  })) render(latest);
  else timing();
}, 1000);
poll();
