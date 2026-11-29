"use strict";
const form = document.querySelector("#download");
const message = document.querySelector("#message");
const connection = document.querySelector("#connection");
const queue = document.querySelector("#queue");
const history = document.querySelector("#history");
const clearHistory = document.querySelector("#clear-history");
const submit = form.querySelector("button[type=submit]");
const destinations = new Map();
const moveDrafts = new Map();
const statuses = {
  queued: "Queued", downloading: "Downloading", importing: "Finishing",
  pausing: "Pausing…", paused: "Paused", cancelling: "Cancelling…",
  cancelled: "Cancelled", done: "Saved", failed: "Failed",
};
const controls = {
  queued: ["pause", "cancel"], downloading: ["pause", "cancel"], paused: ["resume", "cancel"],
  failed: ["retry"],
};
const finished = new Set(["done", "failed", "cancelled"]);
const running = new Set(["downloading", "importing", "pausing", "cancelling"]);
const movable = new Set(["queued", "paused", "failed", "done"]);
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
  if (value < 1024) return `${value} B`;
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

function moveForm(job, entry) {
  const draft = moveDrafts.get(job.id);
  const box = node("div", "", "move-form");
  const label = node("label", "Move to");
  const select = document.createElement("select");
  for (const [id, name] of destinations) select.append(new Option(name, id));
  select.value = draft.destination;
  select.addEventListener("change", () => { draft.destination = select.value; });
  label.append(select);
  box.append(label);
  if (destinationConfig.allow_override) {
    const check = node("label", "", "check-option");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = draft.override;
    input.addEventListener("change", () => { draft.override = input.checked; });
    check.append(input, document.createTextNode(" Keep file as-is"));
    box.append(check);
  }
  const actions = node("div", "", "actions job-actions");
  actions.append(action(job.status === "done" ? "Move file" : "Save destination", async () => {
    if (await mutate(`/api/jobs/${job.id}/move`, draft, "Destination updated.")) {
      moveDrafts.delete(job.id);
      document.querySelector(`.job details[data-job="${job.id}"] .move-form`)?.remove();
    }
  }), action("Close", () => {
    moveDrafts.delete(job.id);
    entry.querySelector(".move-form")?.remove();
  }));
  box.append(actions);
  return box;
}

function row(job, expanded) {
  const entry = node("li", "", "job");
  const details = document.createElement("details");
  details.dataset.job = job.id;
  details.open = expanded;
  const percent = job.status === "downloading" && job.progress != null ? ` · ${job.progress}%` : "";
  const badge = node("span", statuses[job.status] + percent, "badge");
  badge.dataset.state = job.status;
  const summary = node("summary", "", "job-top");
  const size = job.size != null ? bytes(job.size)
    : job.downloaded != null ? `${bytes(job.downloaded)} ↓` : "";
  summary.append(node("span", job.name, "job-name"), node("span", size, "job-size"), badge);
  details.append(summary);
  const body = node("div", "", "job-detail");
  body.append(node("strong", job.name, "job-full-name"));
  const metadata = [destinations.get(job.destination) || "Previous destination"];
  if (job.downloaded != null) {
    const total = job.size == null ? "" : ` of ${bytes(job.size)}`;
    metadata.push(`${bytes(job.downloaded)}${total} downloaded`);
  } else if (job.size != null) {
    metadata.push(bytes(job.size));
  }
  if (job.speed != null) metadata.push(`${bytes(job.speed)}/s`);
  if (job.progress != null && job.status !== "done") metadata.push(`${job.progress}%`);
  body.append(node("small", metadata.join(" · ")));
  if (["downloading", "importing"].includes(job.status)) {
    const progress = document.createElement("progress");
    progress.max = 100;
    if (job.progress != null) progress.value = job.progress;
    progress.setAttribute("aria-label", `${statuses[job.status]} ${job.name}`);
    body.append(progress);
  }
  if (job.message) body.append(node("p", job.message));
  const actions = node("div", "", "actions job-actions");
  for (const verb of controls[job.status] || []) {
    actions.append(action(verb[0].toUpperCase() + verb.slice(1), () => {
      if (verb === "cancel" && !confirm("Cancel this download and discard its partial file?")) return;
      mutate(`/api/jobs/${job.id}/${verb}`, {}, verb === "retry" ? "Download requeued." : "");
    }));
  }
  if (finished.has(job.status)) {
    actions.append(action("Dismiss", () => mutate(`/api/history/${job.id}/clear`)));
  }
  if (destinationConfig.show && (destinations.size > 1 || destinationConfig.allow_override)) {
    if (movable.has(job.status)) {
      actions.append(action(job.status === "done" ? "Move…" : "Change destination…", () => {
        if (moveDrafts.has(job.id)) return;
        moveDrafts.set(job.id, {
          destination: destinations.has(job.destination) ? job.destination : destinationConfig.default,
          override: job.keep_as_is,
        });
        body.append(moveForm(job, entry));
        body.querySelector(".move-form select").focus();
      }));
    } else if (job.status === "downloading") {
      body.append(node("small", "Pause to change the destination."));
    }
  }
  if (actions.childElementCount) body.append(actions);
  if (moveDrafts.has(job.id) && movable.has(job.status)) body.append(moveForm(job, entry));
  details.append(body);
  entry.append(details);
  return entry;
}

function render(jobs) {
  const editable = new Set(jobs.filter((job) => movable.has(job.status)).map((job) => job.id));
  for (const id of moveDrafts.keys()) if (!editable.has(id)) moveDrafts.delete(id);
  const expanded = new Set([...document.querySelectorAll(".job details[open]")].map(
    (detail) => detail.dataset.job
  ));
  const focusId = document.activeElement?.closest(".job details")?.dataset.job;
  const active = jobs.filter((job) => !finished.has(job.status)).reverse();
  transferInProgress = active.some((job) => job.status !== "paused");
  // Keep the running transfer first, with remaining jobs in queue order.
  active.sort((a, b) => Number(running.has(b.status)) - Number(running.has(a.status)));
  const completed = jobs.filter((job) => finished.has(job.status));
  document.querySelector("#stat-queued").textContent = active.filter((j) => j.status === "queued").length;
  document.querySelector("#stat-running").textContent = active.filter((j) => running.has(j.status)).length;
  document.querySelector("#stat-done").textContent = completed.filter((j) => j.status === "done").length;
  const rows = (items, empty) => items.length
    ? items.map((job) => row(job, expanded.has(job.id)))
    : [node("li", empty, "empty")];
  queue.replaceChildren(...rows(active, "Nothing queued."));
  history.replaceChildren(...rows(completed, "No history yet."));
  clearHistory.hidden = !completed.length;
  if (focusId) {
    [...document.querySelectorAll(".job details")].find(
      (detail) => detail.dataset.job === focusId
    )?.querySelector("summary").focus({preventScroll: true});
  }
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
      document.activeElement?.matches(".job-actions button:focus-visible, .move-form :focus")) return;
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
  if (busy) return false;
  busy = true;
  submit.disabled = true;
  try {
    await api(path, data);
    if (path === "/api/jobs") form.elements.url.value = "";
    message.textContent = success;
    const jobs = await api("/api/jobs");
    previous = JSON.stringify(jobs);
    render(jobs);
    return true;
  } catch (error) {
    message.textContent = error.message;
    return false;
  } finally {
    busy = false;
    submit.disabled = false;
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const fields = Object.fromEntries(new FormData(form));
  fields.override = form.elements.override.checked;
  mutate("/api/jobs", fields, "Added to the queue.");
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
    document.querySelector("#override-option").hidden = !destinationConfig.allow_override;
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
