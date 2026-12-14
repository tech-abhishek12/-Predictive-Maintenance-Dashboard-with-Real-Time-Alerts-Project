import { LineChart, element } from "./chart.js";

const HOUR_MS = 3_600_000;
const HISTORY_LIMIT = 432; // three days of 10-minute readings
const RECONNECT_DELAY_MS = 2000;
const STALE_AFTER_MS = 30 * 60 * 1000; // machine time without readings
const TABLE_ROWS = 100;
const STATUS_LABELS = { normal: "Normal", warning: "Warning", critical: "Critical", idle: "Under repair", warming: "Collecting data" };

const byId = (id) => document.getElementById(id);
const percent = (value) => `${Math.round(value * 100)}%`;
const formatTime = (time) =>
  new Date(time).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC" });

let config;
let snapshot = null;
let selected = null;
let history = [];
let loading = false;
let riskChart;
const sensorCharts = new Map();

const sensorByKey = (key) => config.sensors.find((sensor) => sensor.key === key);
const formatSensor = (sensor, value) => `${value.toFixed(sensor.key === "rpm" ? 0 : 1)} ${sensor.unit}`;
const sensorNames = (keys) => keys.map((key) => sensorByKey(key).label.toLowerCase()).join(", ");

function statusOf(machine, now) {
  if (now - Date.parse(machine.timestamp) > STALE_AFTER_MS) return "idle";
  if (machine.probability === null) return "warming";
  return machine.alert_level ?? "normal";
}

function setStatus(node, status) {
  node.className = `status ${status}`;
  node.textContent = STATUS_LABELS[status];
}

function renderSummary() {
  const { summary } = snapshot;
  byId("kpi-machines").textContent = summary.machines;
  byId("kpi-alerts").textContent = summary.active_alerts;
  byId("kpi-warned").textContent = summary.failures ? `${summary.failures_warned} of ${summary.failures}` : "None failed yet";
  byId("kpi-rate").textContent = summary.readings_per_second;
}

function renderFleet(now) {
  const list = byId("fleet");
  for (const machine of snapshot.machines) {
    const rowId = `row-${machine.machine_id}`;
    const row = byId(rowId) ?? createFleetRow(list, rowId, machine.machine_id);
    const status = statusOf(machine, now);
    const probability = machine.probability ?? 0;
    const [, statusNode, meter, percentNode] = row.children;
    row.setAttribute("aria-pressed", machine.machine_id === selected);
    setStatus(statusNode, status);
    meter.className = `meter ${status}`;
    meter.firstChild.style.width = percent(probability);
    percentNode.textContent = machine.probability === null ? "–" : percent(probability);
  }
}

function createFleetRow(list, rowId, machineId) {
  const row = element("button");
  row.id = rowId;
  const meter = element("div", "meter");
  meter.append(element("div"));
  row.append(element("span", "name", machineId), element("span", "status"), meter, element("span", "percent"));
  row.addEventListener("click", () => selectMachine(machineId));
  const item = element("li");
  item.append(row);
  list.append(item);
  return row;
}

function renderDetail(now) {
  const machine = snapshot.machines.find((item) => item.machine_id === selected);
  byId("machine-title").textContent = selected;
  setStatus(byId("machine-status"), statusOf(machine, now));
  renderQuality(machine.quality);
  renderDrivers(machine.contributions);

  const end = history.length ? Date.parse(history.at(-1).timestamp) : 0;
  const start = end - Number(byId("range").value) * HOUR_MS;
  const visible = history.filter((reading) => Date.parse(reading.timestamp) >= start);
  const asTable = byId("show-table").checked;
  byId("charts").hidden = asTable;
  byId("table-wrap").hidden = !asTable;
  if (asTable) {
    renderTable(visible);
    return;
  }
  const series = (pick) =>
    visible.map((reading) => ({ time: Date.parse(reading.timestamp), value: pick(reading), run: reading.run_id }));
  riskChart.update(series((reading) => reading.probability));
  for (const [key, chart] of sensorCharts) chart.update(series((reading) => reading.sensors[key]));
}

function renderQuality({ missing, stuck, drifting }) {
  const notes = [
    missing.length && `No valid reading from: ${sensorNames(missing)}.`,
    stuck.length && `Stuck on one value: ${sensorNames(stuck)}.`,
    drifting.length && `Possible calibration drift: ${sensorNames(drifting)}. Check the sensor.`,
  ].filter(Boolean);
  byId("quality").hidden = notes.length === 0;
  byId("quality").textContent = notes.join(" ");
}

function renderDrivers(contributions) {
  const list = byId("drivers");
  if (!contributions) {
    list.replaceChildren(element("li", "muted", "Available after 6 h of data"));
    return;
  }
  const scale = Math.max(2, ...Object.values(contributions).map(Math.abs));
  list.replaceChildren(...config.sensors.map(({ key, label }) => {
    const value = contributions[key];
    const bar = element("div", "bar");
    const fill = element("div", value >= 0 ? "raises" : "lowers");
    fill.style.width = `${(Math.abs(value) / scale) * 50}%`;
    bar.append(fill);
    const item = element("li");
    item.title = `${label} ${value >= 0 ? "raises" : "lowers"} the predicted risk`;
    item.append(element("span", "", label), bar, element("span", "value", `${value > 0 ? "+" : ""}${value.toFixed(1)}`));
    return item;
  }));
}

function fillTable(table, headings, rows) {
  const toRow = (tag, cells) => {
    const row = element("tr");
    row.append(...cells.map((cell) => element(tag, "", cell)));
    return row;
  };
  table.replaceChildren(toRow("th", headings), ...rows.map((cells) => toRow("td", cells)));
}

function renderTable(readings) {
  const headings = ["Machine time (UTC)", "Failure probability", ...config.sensors.map((sensor) => `${sensor.label} (${sensor.unit})`)];
  const rows = readings.slice(-TABLE_ROWS).reverse().map((reading) => [
    formatTime(Date.parse(reading.timestamp)),
    reading.probability === null ? "–" : percent(reading.probability),
    ...config.sensors.map(({ key }) => reading.sensors[key]?.toFixed(2) ?? "–"),
  ]);
  fillTable(byId("table"), headings, rows);
}

function describeEvent(event) {
  if (event.type === "alert") {
    const drivers = event.drivers.length ? `, driven by ${sensorNames(event.drivers)}` : "";
    return [event.level, `${event.machine_id}: ${percent(event.probability)} failure probability${drivers}`];
  }
  if (event.type === "failure") {
    const outcome = event.warned ? "alert was raised in advance" : "no alert was raised";
    return ["critical", `${event.machine_id} failed (${event.failure_mode}); ${outcome}`];
  }
  return ["normal", `${event.machine_id}: planned maintenance completed`];
}

function renderEvents() {
  if (!snapshot.events.length) return;
  byId("events").replaceChildren(...snapshot.events.map((event) => {
    const [status, text] = describeEvent(event);
    const item = element("li");
    item.append(element("span", "muted", formatTime(Date.parse(event.timestamp))), element("span", `status ${status}`, text));
    return item;
  }));
}

function renderModel({ model }) {
  const { data, alert_scores: alerts } = model;
  byId("model-info").textContent =
    `${model.algorithm}, version ${model.version}. Tested on ${data.test_machines} ${data.source} machines not used in training.`;
  const rows = Object.entries(model.test_scores).map(([name, score]) =>
    [name, score.precision, score.recall, score.pr_auc, score.roc_auc].map((cell) => (typeof cell === "number" ? cell.toFixed(2) : cell)));
  fillTable(byId("model-table"), ["Model", "Precision", "Recall", "PR AUC", "ROC AUC"], rows);
  byId("model-alerts").textContent =
    `Alert test: ${alerts.failures_warned} of ${alerts.failures} failures announced, median ${alerts.median_lead_hours} h ahead, ${alerts.false_alerts} false alerts.`;
}

async function fetchJson(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url} returned ${response.status}`);
  return response.json();
}

function selectMachine(machineId) {
  selected = machineId;
  history = [];
  refresh();
}

/** Fetch only the readings that are new since the last update, then redraw. */
async function refresh() {
  if (loading || !snapshot?.machines.length) return;
  loading = true;
  const requested = selected ??= mostAtRisk(snapshot.machines);
  try {
    const after = history.at(-1)?.seq ?? 0;
    const added = await fetchJson(`/api/machines/${encodeURIComponent(requested)}/history?after=${after}`);
    if (requested === selected && added.length) {
      const restarted = history.length && added[0].timestamp <= history.at(-1).timestamp;
      history = [...(restarted ? [] : history), ...added].slice(-HISTORY_LIMIT);
    }
    render();
  } catch (error) {
    console.error("Could not load machine history", error);
  } finally {
    loading = false;
  }
  if (requested !== selected) refresh();
}

function mostAtRisk(machines) {
  return machines.reduce((top, item) => ((item.probability ?? 0) > (top.probability ?? 0) ? item : top)).machine_id;
}

function render() {
  const now = Math.max(...snapshot.machines.map((machine) => Date.parse(machine.timestamp)));
  byId("clock").textContent = `Machine time ${formatTime(now)} UTC. One reading (10 min) every ${config.tick_seconds} s.`;
  renderSummary();
  renderFleet(now);
  renderDetail(now);
  renderEvents();
}

function setConnection(state, text) {
  byId("connection").className = `connection ${state}`;
  byId("connection").textContent = text;
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/ws`);
  socket.addEventListener("message", (event) => {
    snapshot = JSON.parse(event.data);
    const flowing = snapshot.summary.readings_per_second > 0;
    setConnection(flowing ? "live" : "lost", flowing ? "Live" : "No new readings");
    refresh();
  });
  socket.addEventListener("close", () => {
    setConnection("lost", "Disconnected, retrying");
    history = []; // sequence numbers restart with the server
    setTimeout(connect, RECONNECT_DELAY_MS);
  });
}

async function start() {
  config = await fetchJson("/api/config");
  riskChart = new LineChart(byId("risk-chart"), {
    title: "Failure probability, next 24 h",
    height: 230,
    domain: [0, 1],
    format: percent,
    formatTick: percent,
    formatTime,
    threshold: { value: config.threshold, label: `Alert threshold ${percent(config.threshold)}` },
  });
  for (const sensor of config.sensors) {
    const card = element("div", "card");
    byId("sensor-charts").append(card);
    sensorCharts.set(sensor.key, new LineChart(card, {
      title: sensor.label,
      height: 130,
      format: (value) => formatSensor(sensor, value),
      formatTime,
    }));
  }
  renderModel(config);
  byId("range").addEventListener("change", refresh);
  byId("show-table").addEventListener("change", refresh);
  connect();
}

start().catch((error) => {
  console.error(error);
  setConnection("lost", "Dashboard could not start, reload the page");
});
