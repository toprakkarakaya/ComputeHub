"use strict";
// Everything that comes from elsewhere is only ever put into the page as text.
const $ = (id) => document.getElementById(id);
const GB = 2 ** 30;
let key = localStorage.getItem("key"), state = null;

function el(tag, props = {}, ...children) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...children);
  return e;
}
function set(node, text) { if (node.textContent !== text) node.textContent = text; }

async function api(method, path, body) {
  const r = await fetch(path, {method, headers: {Authorization: "Bearer " + key}, body: body && JSON.stringify(body)});
  if (r.status === 401) { key = null; localStorage.removeItem("key"); }
  const answer = await r.json();
  if (!r.ok) throw Object.assign(new Error(answer.why || "error " + r.status), {answer});
  return answer;
}
function notice(text) { $("notice").hidden = !text; set($("notice"), text || ""); }
/** For buttons: shows what went wrong until the next click. */
async function act(button, work) {
  button.disabled = true;
  notice("");
  try { await work(); } catch (e) { sticky = true; notice(e.message); }
  button.disabled = false;
  refresh();
}
let sticky = false;

// --- figures: what is unknown is "unavailable", never 0
const known = (x) => x !== null && x !== undefined;
const short = (x) => x >= GB ? +(x / GB).toFixed(2) + "g" : Math.round(x / 2 ** 20) + "m";
const size = (x) => !known(x) ? "unavailable" : x < GB && x > 0 ? Math.round(x / 2 ** 20) + " MB" : (x / GB).toFixed(1) + " GB";
const heat = (x) => known(x) ? Math.round(x) + " °C" : "– °C";
const part = (used, total) => !known(used) || !known(total) ? "unavailable" : total < GB ? `${Math.round(used / 2 ** 20)} of ${size(total)}` : `${(used / GB).toFixed(1)} of ${size(total)}`;
function time(s) {
  if (!known(s)) return "";
  s = Math.round(s);
  const two = (n) => String(n).padStart(2, "0");
  return s < 3600 ? `${Math.floor(s / 60)}:${two(s % 60)}` : `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
}

function meter(name, warns) {
  const label = el("span"), bar = el("div", {className: "meter"}, el("i")), figure = el("span", {className: "figure"}), degrees = el("span", {className: "soft heat"});
  bar.setAttribute("role", "meter");
  bar.setAttribute("aria-valuemin", 0);
  bar.setAttribute("aria-valuemax", 100);
  set(label, name);
  return {nodes: [label, bar, figure, degrees], update(share, text, temperature, title) {
    const percent = known(share) ? Math.min(100, Math.max(0, share * 100)) : 0;
    bar.firstChild.style.width = percent + "%";
    bar.className = "meter" + (warns && share > .95 ? " bad" : warns && share > .85 ? " warn" : "");
    bar.setAttribute("aria-valuenow", Math.round(percent));
    bar.setAttribute("aria-valuetext", text);
    bar.setAttribute("aria-label", name);
    label.title = title || "";
    set(figure, text);
    set(degrees, heat(temperature));
    degrees.title = known(temperature) ? "" : "temperature unavailable";
  }};
}

// --- computers
const cards = new Map();
const STATES = {online: "on", locked: "password needed", off: "off", changed: "certificate changed"};

function card(name) {
  const path = "/api/endpoints/" + encodeURIComponent(name);
  const badge = el("span", {className: "state soft"}), takes = el("input", {type: "checkbox"});
  takes.onchange = () => act(takes, () => api("POST", path + "/takes", {on: takes.checked}));
  const meters = el("div", {className: "meters"}), cpu = meter("CPU"), ram = meter("RAM", true);
  meters.append(...cpu.nodes, ...ram.nodes);
  const cardMeters = new Map();
  const row = (label) => { const d = el("dd"); facts.append(el("dt", {textContent: label}), d); return d; };
  const facts = el("dl", {className: "facts"}), jobs = row("Jobs"), free = row("Free for jobs"), limits = row("Limits"), images = row("Images"), rpc = row("Llama RPC");
  // caps for the hub on this computer; never above what it allows itself (./endpoint.sh there)
  const caps = el("form", {className: "caps"}), fields = {};
  for (const [k, label] of [["cpus", "Threads"], ["memory", "Memory"], ["vram", "VRAM"]]) {
    const input = el("input", {name: k, placeholder: "all", autocomplete: "off", spellcheck: false, size: 5}), hint = el("span", {className: "soft"});
    input.setAttribute("aria-label", `${label} for jobs on ${name}, empty for all it allows`);
    fields[k] = {input, hint, box: el("label", {}, label, input, hint)};
    caps.append(fields[k].box);
  }
  const save = el("button", {textContent: "Save"});
  let edited = false;
  caps.append(save);
  caps.oninput = () => { edited = true; };
  caps.onsubmit = (e) => {
    e.preventDefault();
    act(save, async () => {
      await api("POST", path + "/caps", Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, f.input.value.trim() || null])));
      edited = false;
    });
  };
  limits.append(caps);
  limits.title = "The most the hub gives jobs here. Lowering it ends no running job. VRAM only keeps jobs that ask for more away; 0 = no GPU jobs.";
  const rpcText = el("span"), rpcButton = el("button");
  rpc.append(rpcText, rpcButton);
  rpcButton.onclick = () => act(rpcButton, async () => {
    const action = rpcButton.dataset.action;
    try { await api("POST", path + "/rpc", {action}); } catch (e) {
      if (!e.answer?.clients) throw e;
      if (confirm(`${e.answer.clients.join(", ")} is connected to the RPC server on ${name}. A model that runs there will fail. Stop it anyway?`)) await api("POST", path + "/rpc", {action, force: true});
    }
  });
  const password = el("input", {type: "password", placeholder: "Password of this endpoint", autocomplete: "off", required: true});
  password.setAttribute("aria-label", `Password of ${name}`);
  const go = el("button", {className: "main", textContent: "Log in"}), wrong = el("p", {className: "error"});
  wrong.setAttribute("role", "alert");
  const login = el("form", {className: "login"}, password, go);
  login.onsubmit = async (e) => {
    e.preventDefault();
    go.disabled = true;
    set(wrong, "");
    const value = password.value;
    password.value = "";
    try { await api("POST", path + "/login", {password: value}); } catch (e) { set(wrong, e.message); password.focus(); }
    go.disabled = false;
    refresh();
  };
  const changed = el("p", {className: "error", textContent: "It shows another certificate than the one you confirmed, so nothing was sent to it. If you set this endpoint up again yourself, remove it here and add it again."});
  const more = el("dl", {className: "facts"}), remove = el("button", {textContent: "Remove this computer"});
  remove.onclick = () => confirm(`Remove ${name}? You can add it again.`) && act(remove, () => api("DELETE", path));
  const online = el("div", {className: "card-body"}, meters, facts);
  const title = el("h2", {textContent: name});
  const box = el("article", {}, el("div", {className: "top"}, title, badge, el("label", {}, takes, "Takes jobs")),
    online, login, changed, wrong, el("details", {}, el("summary", {textContent: "Details"}), more, remove));
  online.style.display = "grid";
  online.style.gap = ".9rem";

  return {box, update(l) {
    box.className = "card " + l.state;
    set(badge, STATES[l.state] || l.state);
    takes.checked = l.takes;
    login.hidden = l.state !== "locked";
    changed.hidden = l.state !== "changed";
    if (l.state === "locked" && l.why && !wrong.textContent) set(wrong, l.why);
    if (l.state === "online") set(wrong, "");
    const s = l.status, details = [["Address", l.address], ["Fingerprint", l.fingerprint.match(/.{4}/g).join(" ")]];
    online.hidden = !s;
    if (s) {
      const v = s.values, used = known(v.memory) && known(v.available) ? v.memory - v.available : null;
      cpu.update(v.busy, known(v.busy) ? Math.round(v.busy * 100) + " %" : "unavailable", v.temperature, v.threads + " threads");
      ram.update(used / v.memory, part(used, v.memory), null);
      ram.nodes[3].textContent = "";
      for (const c of v.cards) {
        const id = c.kind + c.index;
        if (!cardMeters.has(id)) {
          cardMeters.set(id, meter("VRAM", c.kind === "nvidia"));
          meters.append(...cardMeters.get(id).nodes);
        }
        cardMeters.get(id).update(known(c.used) && c.total ? c.used / c.total : null, part(c.used, c.total), c.temperature, c.name);
        details.push([c.name, `${known(c.busy) ? Math.round(c.busy * 100) + " %" : "use unavailable"}, ${heat(c.temperature)}`]);
      }
      const own = state.running.filter((j) => j.on === l.name), sum = (k) => own.reduce((n, j) => n + j[k], 0);
      set(jobs, own.length ? `${own.length} · ${+sum("cpus").toFixed(2)} of ${s.limits.cpus} threads, ${part(sum("limit"), s.limits.memory)}` : `none · at most ${s.limits.cpus} threads and ${size(s.limits.memory)}`);
      const gpu = !s.limits.cards ? "" : s.free.gpu_why ? `, no graphics card (${s.free.gpu_why})` : `, ${s.free.cards} graphics card${s.free.cards === 1 ? "" : "s"} with ${size(s.free.vram)}`;
      set(free, `${s.free.cpus} threads, ${size(s.free.memory)}${gpu}`);
      if (!edited && !caps.contains(document.activeElement)) {
        for (const [k, f] of Object.entries(fields)) f.input.value = !known(l.caps[k]) ? "" : k === "cpus" ? String(l.caps[k]) : short(l.caps[k]);
      }
      set(fields.cpus.hint, `of ${s.ceiling.cpus}`);
      set(fields.memory.hint, `of ${size(s.ceiling.memory)}`);
      set(fields.vram.hint, `of ${size(s.ceiling.vram)}`);
      fields.vram.box.hidden = !s.ceiling.cards && !known(l.caps.vram);
      set(images, s.images.length > 6 ? `${s.images.length}, see Details` : s.images.join(", ") || "none");
      if (s.images.length > 6) details.push(["Images", s.images.join(", ")]);
      const r = s.rpc, running = r && (r.state === "active" || r.state === "activating");
      rpcButton.hidden = !r || !r.state;
      if (!r) set(rpcText, "not set up");
      else if (!r.state) set(rpcText, `unavailable: ${r.why}`);
      else {
        const word = {active: "running", inactive: "stopped", failed: "failed", activating: "starting", deactivating: "stopping"}[r.state] || r.state;
        set(rpcText, [word, r.build, running ? (r.clients.length ? `${r.clients.join(", ")} connected` : "nobody connected") : r.why].filter(Boolean).join(" · "));
        rpcButton.dataset.action = running ? "stop" : "start";
        set(rpcButton, running ? "Stop" : "Start");
        details.push(["RPC address", r.address], ["RPC build", r.build || "unavailable"]);
      }
      details.push(["Disk free", size(v.disk)], ...Object.entries(v.sensors).map(([k, t]) => [k, known(t) ? heat(t) : "unavailable"]));
    }
    while (more.children.length > details.length * 2) more.lastChild.remove();
    details.forEach(([k, v], i) => {
      if (!more.children[i * 2]) more.append(el("dt"), el("dd"));
      set(more.children[i * 2], k);
      set(more.children[i * 2 + 1], v);
    });
  }};
}

// --- jobs
const rows = new Map();
function row(id) {
  const cells = Array.from({length: 6}, () => el("td")), why = el("div", {className: "soft"}), word = el("span");
  cells[3].className = cells[4].className = "n";
  cells[2].append(word, why);
  const show = el("button", {textContent: "Output"}), stop = el("button", {textContent: "Stop"}), drop = el("button", {textContent: "Remove"});
  show.onclick = () => openOutput(id);
  stop.onclick = () => act(stop, () => api("POST", `/api/jobs/${id}/stop`));
  drop.onclick = () => act(drop, () => forget([id]));
  cells[5].append(show, stop, drop);
  return {box: el("tr", {}, ...cells), update(j) {
    const done = j.state === "done";
    set(cells[0], j.name);
    cells[0].title = j.id;
    set(cells[1], j.on || "");
    set(word, done ? (j.code === 0 ? "✓ done" : `✕ failed (${j.code})`) : j.state === "lost" ? "computer lost" : j.state);
    word.className = done ? (j.code === 0 ? "good" : "failed") : "";
    set(why, j.why || "");
    set(cells[3], j.state === "waiting" ? "" : time(j.seconds));
    set(cells[4], j.state === "running" ? part(j.memory, j.limit) : "");
    show.hidden = !j.attempt;
    show.setAttribute("aria-label", `Output of ${j.name}`);
    stop.hidden = done;
    stop.setAttribute("aria-label", `Stop ${j.name}`);
    drop.hidden = !done;
    drop.setAttribute("aria-label", `Remove ${j.name} and its output`);
  }};
}

/** Keeps one box per item, in this order, without making new ones, so that focus and what was typed stay. */
function arrange(parent, boxes, items, id, make) {
  const seen = new Set();
  items.forEach((item, i) => {
    seen.add(id(item));
    if (!boxes.has(id(item))) boxes.set(id(item), make(id(item)));
    const b = boxes.get(id(item));
    b.update(item);
    if (parent.children[i] !== b.box) parent.insertBefore(b.box, parent.children[i] || null);
  });
  for (const [k, b] of boxes) if (!seen.has(k)) { b.box.remove(); boxes.delete(k); }
}

/** Finished jobs off the list, with their output. Those whose hub run or batch still goes stay. */
async function forget(ids) {
  const r = await api("POST", "/api/jobs/forget", {ids});
  if (r.kept) { sticky = true; notice(`${r.kept} finished job${r.kept === 1 ? "" : "s"} kept: the hub run or batch that started ${r.kept === 1 ? "it" : "them"} still goes.`); }
}

// --- search, filter and sort of the jobs, all here in the page
const filter = {text: "", state: "", on: ""}, order = {key: null, down: false};
const kind = (j) => j.state === "done" ? (j.code === 0 ? "ok" : "failed") : j.state === "lost" ? "running" : j.state;
const RANK = {running: 0, waiting: 1, failed: 2, ok: 3};
const KEYS = {name: (j) => j.name.toLowerCase(), on: (j) => j.on || "", state: (j) => RANK[kind(j)], seconds: (j) => j.seconds || 0,
  memory: (j) => j.state === "running" ? j.memory : -1};
function shownJobs(jobs) {
  const text = filter.text.toLowerCase();
  const out = jobs.filter((j) => (!filter.state || kind(j) === filter.state) && (!filter.on || j.on === filter.on) &&
    (!text || [j.name, j.id, j.command].some((x) => x && x.toLowerCase().includes(text))));
  if (!order.key) return out;
  const k = KEYS[order.key], sign = order.down ? -1 : 1;
  return out.sort((a, b) => sign * (k(a) < k(b) ? -1 : k(a) > k(b) ? 1 : 0)); // stable: ties keep the hub's order
}
$("job-search").oninput = (e) => { filter.text = e.target.value.trim(); draw(); };
$("job-state").onchange = (e) => { filter.state = e.target.value; draw(); };
$("job-on").onchange = (e) => { filter.on = e.target.value; draw(); };
for (const th of document.querySelectorAll("th[data-sort]")) {
  const b = el("button", {className: "sort", textContent: th.textContent});
  th.replaceChildren(b);
  b.onclick = () => {
    order.down = order.key === th.dataset.sort && !order.down;
    order.key = th.dataset.sort;
    for (const other of document.querySelectorAll("th[data-sort]")) other.removeAttribute("aria-sort");
    th.setAttribute("aria-sort", order.down ? "descending" : "ascending");
    draw();
  };
}
$("job-clear").onclick = () => {
  const ids = shownJobs(state.finished).map((j) => j.id);
  if (ids.length && confirm(`Remove ${ids.length} finished job${ids.length === 1 ? "" : "s"} and ${ids.length === 1 ? "its" : "their"} output from the list?`)) act($("job-clear"), () => forget(ids));
};

function draw() {
  arrange($("computers"), cards, state.links, (l) => l.name, card);
  $("none").hidden = state.links.length > 0;
  const jobs = [...state.running, ...state.waiting, ...state.finished], failed = state.finished.filter((j) => j.code !== 0).length;
  const visible = shownJobs(jobs), filtered = filter.text || filter.state || filter.on;
  arrange($("jobs"), rows, visible, (j) => j.id, row);
  set($("counts"), `${state.running.length} running · ${state.waiting_count} waiting · ${state.finished.length - failed} done · ${failed} failed`);
  const computers = [...new Set([...state.links.map((l) => l.name), ...jobs.map((j) => j.on).filter(Boolean), filter.on].filter(Boolean))].sort();
  const on = $("job-on");
  if ([...on.options].slice(1).map((o) => o.value).join("\n") !== computers.join("\n")) {
    on.replaceChildren(on.options[0], ...computers.map((c) => el("option", {value: c, textContent: c})));
    on.value = filter.on;
  }
  const finished = shownJobs(state.finished).length;
  set($("job-clear"), filtered && finished && finished !== state.finished.length ? `Clear ${finished} shown finished` : "Clear finished");
  $("job-clear").disabled = !finished;
  $("idle").hidden = jobs.length > 0;
  $("job-tools").hidden = document.querySelector(".scroll").hidden = !jobs.length;
  $("no-match").hidden = !jobs.length || visible.length > 0;
  const j = jobs.find((j) => j.id === shown?.id);
  $("output-stop").hidden = !j || j.state === "done";
}

let busy = false;
async function refresh() {
  if (busy) return;
  busy = true;
  try {
    if (!key) throw new Error("This page needs a new link from the hub. Run: hub open");
    state = await api("GET", "/api/state");
    document.querySelector("main").hidden = false;
    if (!sticky) notice("");
    draw();
  } catch (e) {
    document.querySelector("main").hidden = true;
    notice(!key ? "This page needs a new link from the hub. Run: hub open" : e instanceof TypeError ? "The hub does not answer. Start it with: hub up" : e.message);
    sticky = false;
  }
  busy = false;
}

// --- output of one job
let shown = null;
async function openOutput(id) {
  const box = $("output"), stop = new AbortController(), me = shown = {id, stop};
  const job = () => [...state.running, ...state.waiting, ...state.finished].find((j) => j.id === id);
  set($("output-title"), job()?.name || id);
  box.textContent = "";
  $("output-dialog").showModal();
  draw();
  while (shown === me) {
    const attempt = job()?.attempt;
    box.textContent = "";
    try {
      const r = await fetch(`/api/jobs/${id}/output?plain=1`, {headers: {Authorization: "Bearer " + key}, signal: stop.signal});
      if (!r.ok) throw new Error((await r.json()).why);
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
        box.append(value.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")); // colours and the like
        while (box.childNodes.length > 1 && box.textContent.length > 2e6) box.firstChild.remove();
        if (atEnd) box.scrollTop = box.scrollHeight;
      }
    } catch (e) {
      if (shown === me) box.append(`\n[${e.message}]`);
      return;
    }
    // it ended, or it was lost and starts again somewhere else
    while (shown === me && job() && job().state !== "done" && job().attempt === attempt) await new Promise((r) => setTimeout(r, 500));
    if (job()?.attempt === attempt || !job()) return;
  }
}
$("output-dialog").onclose = () => { shown?.stop.abort(); shown = null; };
$("output-stop").onclick = () => act($("output-stop"), () => api("POST", `/api/jobs/${shown.id}/stop`));

// --- the buttons at the top
$("lock").onclick = () => {
  const n = state ? state.running.length + state.waiting_count : 0;
  if (!n || confirm(`${n} running or waiting job${n === 1 ? "" : "s"} will end. Lock and forget all passwords?`)) act($("lock"), () => api("POST", "/api/lock", {}));
};
const dialog = $("add-dialog"), form = dialog.querySelector("form"), error = form.querySelector(".error");
let found = null;
function reset() {
  found = null;
  $("confirm").hidden = true;
  form.password.value = "";
  form.password.required = false;
  set(form.querySelector(".main"), "Next");
}
$("add").onclick = () => { form.reset(); reset(); set(error, ""); dialog.showModal(); };
form.address.oninput = reset;
form.onsubmit = async (e) => {
  e.preventDefault();
  const button = form.querySelector(".main");
  button.disabled = true;
  set(error, "");
  try {
    if (!found) {
      found = await api("POST", "/api/look", {address: form.address.value});
      set($("fingerprint"), found.fingerprint.match(/.{4}/g).join(" "));
      $("confirm").hidden = false;
      form.password.required = true;
      set(button, "Add");
      form.password.focus();
    } else {
      const password = form.password.value;
      form.password.value = "";
      await api("POST", "/api/endpoints", {...found, password});
      dialog.close();
      refresh();
    }
  } catch (e) { set(error, e.message); }
  button.disabled = false;
};
for (const b of document.querySelectorAll(".close")) b.onclick = () => b.closest("dialog").close();

(async () => {
  const code = location.hash.slice(1);
  if (code) {
    history.replaceState(null, "", "/");
    try {
      key = (await (await fetch("/api/page-key", {method: "POST", body: JSON.stringify({code})})).json()).key || key;
      localStorage.setItem("key", key);
    } catch { /* refresh says what is wrong */ }
  }
  await refresh();
  setInterval(refresh, 2000);
})();
