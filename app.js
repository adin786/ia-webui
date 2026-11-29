"use strict";
const form = document.querySelector("#download");
const message = document.querySelector("#message");
const connection = document.querySelector("#connection");
const queue = document.querySelector("#queue");
const history = document.querySelector("#history");
const clearHistory = document.querySelector("#clear-history");
const submit = form.querySelector("button[type=submit]");
const destinations = new Map();
const statuses = {
  queued: "Queued", downloading: "Downloading", importing: "Finishing",
  pausing: "Pausing…", paused: "Paused", cancelling: "Cancelling…",
  cancelled: "Cancelled", done: "Saved", failed: "Failed",
};
const controls = {
  queued: ["pause", "cancel"], downloading: ["pause", "cancel"], paused: ["resume", "cancel"],
};
const finished = new Set(["done", "failed", "cancelled"]);
let destinationConfig;
let busy = false;
let refreshing = false;
let previous = "";
let transferInProgress = false;
let refreshTimer;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function bytes(value) {
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(2)} GiB`;
  if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(1)} MiB`;
  return `${Math.round(value / 1024)} KiB`;
}

function action(label, callback) {
  const button = node("button", label, "secondary");
  button.type = "button";
  button.addEventListener("click", callback);
  return button;
}

function card(job) {
  const entry = node("li", "", "job");
  const badge = node("span", statuses[job.status], "badge");
  badge.dataset.state = job.status;
  const top = node("div", "", "job-top");
  top.append(node("strong", job.name), badge);
  entry.append(top);
  const metadata = [destinations.get(job.destination) || "Previous destination"];
  if (job.downloaded != null) metadata.push(`${bytes(job.downloaded)} downloaded`);
  if (job.speed != null) metadata.push(`${bytes(job.speed)}/s`);
  if (job.progress != null && job.status !== "done") metadata.push(`${job.progress}%`);
  entry.append(node("small", metadata.join(" · ")));
  if (["downloading", "importing"].includes(job.status)) {
    const progress = document.createElement("progress");
    progress.max = 100;
    if (job.progress != null) progress.value = job.progress;
    progress.setAttribute("aria-label", `${statuses[job.status]} ${job.name}`);
    entry.append(progress);
  }
  if (job.message) entry.append(node("p", job.message));
  const actions = node("div", "", "actions job-actions");
  for (const verb of controls[job.status] || []) {
    actions.append(action(verb[0].toUpperCase() + verb.slice(1), () => {
      if (verb === "cancel" && !confirm("Cancel this download and discard its partial file?")) return;
      mutate(`/api/jobs/${job.id}/${verb}`);
    }));
  }
  if (finished.has(job.status)) {
    actions.append(action("Dismiss", () => mutate(`/api/history/${job.id}/clear`)));
  }
  if (actions.childElementCount) entry.append(actions);
  return entry;
}

function render(jobs) {
  const active = jobs.filter((job) => !finished.has(job.status)).reverse();
  transferInProgress = active.some((job) => job.status !== "paused");
  // Keep the running transfer first, with remaining jobs in queue order.
  active.sort((a, b) => Number(b.status === "downloading") - Number(a.status === "downloading"));
  const completed = jobs.filter((job) => finished.has(job.status));
  document.querySelector("#queue-count").textContent = `${active.length} in queue`;
  queue.replaceChildren(...(active.length ? active.map(card) : [node("li", "Nothing queued.", "empty")]));
  history.replaceChildren(...(completed.length ? completed.map(card) : [node("li", "No history yet.", "empty")]));
  clearHistory.hidden = !completed.length;
}

async function api(path, data) {
  const response = await fetch(path, data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(data),
  });
  if (response.status === 401) {
    location.replace("/login");
    throw new Error("Please sign in.");
  }
  if (!response.ok) throw new Error((await response.json()).error || "Request failed.");
  return response.json();
}

async function refresh() {
  // Keep a focused queue action in place for keyboard users.
  if (busy || refreshing || !destinationConfig || document.hidden ||
      document.activeElement?.matches(".job-actions button:focus-visible")) return;
  refreshing = true;
  try {
    const jobs = await api("/api/jobs");
    const next = JSON.stringify(jobs);
    if (next !== previous && !busy) {
      previous = next;
      render(jobs);
    }
    connection.textContent = "";
  } catch {
    connection.textContent = "The queue could not be refreshed. Retrying…";
  } finally {
    refreshing = false;
  }
}

async function mutate(path, data = {}, success = "") {
  if (busy) return;
  busy = true;
  submit.disabled = true;
  try {
    await api(path, data);
    if (path === "/api/jobs") form.elements.url.value = "";
    message.textContent = success;
    const jobs = await api("/api/jobs");
    previous = JSON.stringify(jobs);
    render(jobs);
  } catch (error) {
    message.textContent = error.message;
  } finally {
    busy = false;
    submit.disabled = false;
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  mutate("/api/jobs", Object.fromEntries(new FormData(form)), "Added to the queue.");
});
clearHistory.addEventListener("click", () => {
  if (confirm("Clear finished entries? Your downloaded files will stay on disk.")) {
    mutate("/api/history/clear", {}, "History cleared. Downloaded files were kept.");
  }
});
document.querySelector("#logout").addEventListener("click", async () => {
  try {
    await api("/api/logout", {});
    location.replace("/login");
  } catch (error) {
    message.textContent = error.message;
  }
});

async function init() {
  try {
    destinationConfig = await api("/api/destinations");
    const options = destinationConfig.items.map(({id, label}) => {
      destinations.set(id, label);
      return new Option(label, id);
    });
    const select = form.elements.destination;
    select.replaceChildren(...options);
    select.value = destinationConfig.default;
    select.disabled = !destinationConfig.show;
    document.querySelector("#destination-control").hidden = !destinationConfig.show;
    document.querySelector("#logout").hidden = !destinationConfig.web_login;
    submit.disabled = false;
    await refresh();
  } catch {
    message.textContent = "Could not load configuration. Reload to try again.";
  }
}
document.addEventListener("visibilitychange", refresh);
async function tick() {
  clearTimeout(refreshTimer);
  await refresh();
  refreshTimer = setTimeout(tick, transferInProgress ? 2500 : 10000);
}
init().then(tick);
