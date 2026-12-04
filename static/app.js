/* Prompt Forge — frontend logic (English UI). */

"use strict";

const $ = (id) => document.getElementById(id);

const SLOTS = ["improver", "writer", "generator", "evaluator"];
const SLOT_LABELS = {
  improver: "Improver",
  writer: "Writer",
  generator: "Generator",
  evaluator: "Evaluator",
};
const SLOT_DESC = {
  improver: "Stage 1 (specialist analysis)",
  writer: "Stage 2 (audit & finalization)",
  generator: "target system, OLD/NEW runs",
  evaluator: "Stage 3 (evaluation report)",
};
const MODES = [
  ["BUG_FIX", "Fix a specific broken behavior reported in the user comment."],
  ["OPTIMIZE", "Improve quality and reliability while keeping the structure."],
  ["RESTRUCTURE", "Reorganization allowed, all working behavior must be preserved."],
  ["AUDIT", "Analysis and recommendations only (Stage 1). After it finishes, switch to a change mode (e.g. OPTIMIZE) and press Continue to apply the findings."],
  ["FULL_REVIEW", "Deep analysis with the most thorough revision."],
];
const STAGE_KEYS = ["stage1", "stage2", "plan_old", "plan_new", "stage3"];

let cfg = null;
let runnerState = null;
const streamText = {};   // stage -> {content, reasoning}
const renderTimers = {};
let saveTimer = null;

// Provider registry (from /api/providers): id -> spec
let providers = {};
let currentProvider = "openai_compatible";

// Token tracking per stage (thinking + content together, one timer per stage).
// Live values are estimates (chars / TOK_DIVISOR); exact values arrive via the
// "usage" event and replace them. The divisor is calibrated to the real
// endpoint (~4.4 chars per token) so live counts and speed stay close to real.
const TOK_DIVISOR = 4.4;
const TOK_STAGES = ["stage1", "stage2", "plan_old", "plan_new", "stage3"];
const tokenTrackers = {};  // stage -> {start, chars, usage, promptEst, finalElapsed}

function ensureTracker(stage) {
  if (!tokenTrackers[stage]) {
    tokenTrackers[stage] = { start: null, chars: 0, usage: null, promptEst: null, finalElapsed: null };
  }
  return tokenTrackers[stage];
}

function tickTracker(stage, textLen) {
  const t = ensureTracker(stage);
  const now = Date.now();
  if (t.start == null) t.start = now;
  t.chars += textLen || 0;
}

function trackerElapsed(stage) {
  const t = tokenTrackers[stage];
  if (!t || t.start == null) return 0;
  return (Date.now() - t.start) / 1000;
}

function estTokens(chars) { return Math.max(0, Math.round((chars || 0) / TOK_DIVISOR)); }

function fmtNum(n) { return Number(n || 0).toLocaleString("en-US"); }

function renderTokenCounter(stage) {
  const el = $("tok-" + stage);
  const t = tokenTrackers[stage];
  if (!el || !t) return;
  if (t.usage) {
    // Exact tokens from usage: total = prompt + completion, speed over full stage.
    const out = t.usage.completion_tokens || 0;
    const inn = t.usage.prompt_tokens || 0;
    const total = out + inn;
    const speed = (t.finalElapsed || 0) > 0.5 ? Math.round(out / t.finalElapsed) : 0;
    el.textContent = fmtNum(total) + " tok (" + fmtNum(inn) + " in / " +
      fmtNum(out) + " out) · " + speed + " t/s";
    return;
  }
  // Live estimate: prompt preview + output streamed so far.
  const out = estTokens(t.chars);
  const inn = t.promptEst || 0;
  const total = out + inn;
  const elapsed = trackerElapsed(stage);
  const speed = elapsed > 0.5 ? Math.round(out / elapsed) : 0;
  if (total === 0 && !speed) { el.textContent = ""; return; }
  el.textContent = "~" + fmtNum(total) + " tok (~" + fmtNum(inn) + " in / ~" +
    fmtNum(out) + " out)" + (speed ? " · ~" + speed + " t/s" : "");
}

function clearTokenCounters() {
  for (const stage of TOK_STAGES) {
    delete tokenTrackers[stage];
    const el = $("tok-" + stage);
    if (el) el.textContent = "";
    const sum = $("thinksum-" + stage);
    if (sum) sum.textContent = (stage === "stage3" ? "Evaluator thinking" : "Thinking");
  }
}

/* ---------- small helpers ---------- */

function escapeHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function escapeAttr(s) {
  return escapeHtml(s).replace(/"/g, "&quot;");
}

function toast(msg, type = "ok") {
  const el = document.createElement("div");
  el.className = "toast " + type;
  el.textContent = msg;
  $("toasts").appendChild(el);
  setTimeout(() => el.classList.add("show"), 10);
  setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => el.remove(), 300);
  }, 4200);
}

async function api(url, opts) {
  try {
    const res = await fetch(url, opts);
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const j = await res.json();
        detail = j.detail || detail;
      } catch (e) { /* not json */ }
      toast(detail, "err");
      return null;
    }
    return await res.json();
  } catch (e) {
    toast("Request failed: " + e.message, "err");
    return null;
  }
}

/* ---------- minimal markdown renderer ---------- */

function fmtInline(s) {
  return s
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*([^*\n]+)\*/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener">$1</a>');
}

function inlineMd(text) {
  const lines = escapeHtml(text).split("\n");
  let out = "";
  let inUl = false, inOl = false, inTbl = false;
  const closeLists = () => {
    if (inUl) { out += "</ul>"; inUl = false; }
    if (inOl) { out += "</ol>"; inOl = false; }
    if (inTbl) { out += "</table>"; inTbl = false; }
  };
  for (const raw of lines) {
    const line = raw.replace(/\t/g, "  ");
    if (/^\s*```/.test(line)) { closeLists(); continue; } // code fences handled by split
    const h = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/);
    if (h) {
      closeLists();
      const lvl = Math.min(h[1].length + 2, 6);
      out += `<h${lvl}>${fmtInline(h[2])}</h${lvl}>`;
      continue;
    }
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { closeLists(); out += "<hr>"; continue; }
    if (/^\s*\|\s?/.test(line) && /\|\s*$/.test(line)) {
      const cells = line.trim().replace(/^\||\|$/g, "").split("|");
      if (cells.every((c) => /^[\s:|-]+$/.test(c))) continue; // separator row
      if (!inTbl) { closeLists(); out += "<table>"; inTbl = true; }
      out += "<tr>" + cells.map((c) => `<td>${fmtInline(c.trim())}</td>`).join("") + "</tr>";
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      closeLists();
      out += `<blockquote>${fmtInline(line.replace(/^\s*>\s?/, ""))}</blockquote>`;
      continue;
    }
    const ul = line.match(/^\s*[-*+]\s+(.*)$/);
    if (ul) {
      if (!inUl) { closeLists(); out += "<ul>"; inUl = true; }
      out += `<li>${fmtInline(ul[1])}</li>`;
      continue;
    }
    const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (ol) {
      if (!inOl) { closeLists(); out += "<ol>"; inOl = true; }
      out += `<li>${fmtInline(ol[1])}</li>`;
      continue;
    }
    closeLists();
    if (line.trim()) out += `<p>${fmtInline(line)}</p>`;
  }
  closeLists();
  return out;
}

function mdToHtml(md) {
  if (!md) return '<span class="hint">Waiting for run&hellip;</span>';
  const parts = String(md).split("```");
  let html = "";
  for (let i = 0; i < parts.length; i++) {
    if (i % 2 === 1) {
      let code = parts[i];
      const nl = code.indexOf("\n");
      if (nl !== -1) code = code.slice(nl + 1); // drop the language tag
      html += `<pre class="codeblock">${escapeHtml(code)}</pre>`;
    } else {
      html += inlineMd(parts[i]);
    }
  }
  return html || '<span class="hint">Waiting for run&hellip;</span>';
}

/* ---------- streaming ---------- */

function onChunk(msg) {
  const { stage, kind, text } = msg;
  if (!streamText[stage]) streamText[stage] = { content: "", reasoning: "" };
  streamText[stage][kind] += text;

  // Token tracking: one timer + running char total per stage (thinking+content).
  tickTracker(stage, text.length);

  if (kind === "reasoning") {
    const thinkEl = $("think-" + stage);
    if (thinkEl) {
      thinkEl.textContent = streamText[stage].reasoning;
      autoScroll(thinkEl);
      const sum = $("thinksum-" + stage);
      if (sum) {
        sum.textContent = "Thinking ~" + fmtNum(estTokens(streamText[stage].reasoning)) + " tok";
      }
    }
  }
  renderTokenCounter(stage);
  scheduleRender(stage);
}

function scheduleRender(stage) {
  if (renderTimers[stage]) return;
  renderTimers[stage] = setTimeout(() => {
    renderTimers[stage] = null;
    renderStage(stage);
  }, 100);
}

/** Scroll an element to the bottom if the user is already near the bottom. */
function autoScroll(el) {
  if (!el) return;
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
  if (nearBottom) el.scrollTop = el.scrollHeight;
}

function renderStage(stage) {
  const t = streamText[stage];
  if (!t) return;
  if (stage === "stage1") {
    const el = $("md-stage1");
    el.innerHTML = mdToHtml(t.content);
    autoScroll(el);
  } else if (stage === "stage2") {
    // Stage 2 raw output is intentionally not shown; the parsed New System
    // Prompt / Change Log tabs are filled from the snapshot once it completes.
  } else if (stage === "plan_old") {
    const el = $("out-plan_old");
    el.textContent = t.content;
    autoScroll(el);
  } else if (stage === "plan_new") {
    const el = $("out-plan_new");
    el.textContent = t.content;
    autoScroll(el);
  } else if (stage === "stage3") {
    const el = $("md-stage3");
    el.innerHTML = mdToHtml(t.content);
    autoScroll(el);
  }
}

function hydrateStage(stage, rec) {
  const cur = streamText[stage];
  if (
    rec &&
    ((rec.content && (!cur || cur.content.length < rec.content.length)) ||
      (rec.reasoning && (!cur || cur.reasoning.length < rec.reasoning.length)))
  ) {
    streamText[stage] = {
      content: rec.content || "",
      reasoning: rec.reasoning || "",
    };
    renderStage(stage);
    const thinkEl = $("think-" + stage);
    if (thinkEl) thinkEl.textContent = streamText[stage].reasoning;
  }
}

function clearStreamBuffers() {
  for (const k of Object.keys(streamText)) {
    streamText[k] = { content: "", reasoning: "" };
  }
  for (const stage of STAGE_KEYS) {
    const thinkEl = $("think-" + stage);
    if (thinkEl) thinkEl.textContent = "";
    renderStage(stage);
  }
  clearTokenCounters();
  $("md-stage1").innerHTML = '<span class="hint">Waiting for run&hellip;</span>';
  $("md-stage3").innerHTML = "";
  $("tab-newprompt").textContent = "";
  $("tab-changelog").textContent = "";
  $("out-plan_old").textContent = "";
  $("out-plan_new").textContent = "";
  const parseLine = $("parseLine");
  parseLine.hidden = true;
  parseLine.textContent = "";
}

/* ---------- state application ---------- */

function setChip(id, status, error) {
  const chip = $(id);
  chip.textContent = status;
  chip.className = "chip" +
    (id === "chip-plan_old" || id === "chip-plan_new" ? " tiny" : "") +
    (status === "running" ? " run" :
      status === "done" ? " ok" :
      status === "error" ? " err" :
      status === "stopped" ? " warn" :
      status === "skipped" ? " skip" : "");
  chip.title = error || "";
}

function applyState(s) {
  if (!s) return;
  runnerState = s;

  // new run started or full reset -> clear stale buffers
  if (s.status === "running" && !s.stage1.content && !s.stage1.reasoning) {
    clearStreamBuffers();
  }
  if (s.status === "idle" && !s.stage1.content && !s.stage2.content &&
      !s.stage3.content && !s.plan_old.content) {
    clearStreamBuffers();
  }

  for (const stage of STAGE_KEYS) hydrateStage(stage, s[stage]);

  setChip("chip-stage1", s.stage1.status, s.stage1.error
    || (s.stage1.truncated ? "cut off by the token limit" : ""));
  setChip("chip-stage2", s.stage2.status, s.stage2.error
    || (s.stage2.truncated ? "cut off by the token limit" : ""));
  setChip("chip-stage3", s.stage3.status, s.stage3.error
    || (s.stage3.truncated ? "cut off by the token limit" : ""));
  setChip("chip-plan_old", s.plan_old.status, s.plan_old.error
    || (s.plan_old.truncated ? "cut off by the token limit" : ""));
  setChip("chip-plan_new", s.plan_new.status, s.plan_new.error
    || (s.plan_new.truncated ? "cut off by the token limit" : ""));
  for (const stage of ["stage1", "stage2", "stage3"]) {
    $("card-" + stage).classList.toggle("active", s[stage].status === "running");
    $("card-" + stage).classList.toggle("dimmed",
      s.mode === "AUDIT" && stage !== "stage1");
  }

  $("iterBadge").textContent = "Iteration " + s.iteration;
  // Loop badge: visible while a loop run is active (or was just stopped).
  const loopBadge = $("loopBadge");
  if (s.loop_total > 0) {
    loopBadge.hidden = false;
    loopBadge.textContent = "Loop " +
      Math.min((s.loop_done || 0) + 1, s.loop_total) + "/" + s.loop_total;
    loopBadge.title = s.loop_done
      ? s.loop_done + " of " + s.loop_total + " cycles finished"
      : "loop of " + s.loop_total + " cycles started";
  } else {
    loopBadge.hidden = true;
    loopBadge.textContent = "";
  }
  const cs = $("cycleStatus");
  cs.textContent = s.status.toUpperCase();
  cs.className = "status-chip" +
    (s.status === "running" ? " run" :
      s.status === "done" ? " ok" :
      s.status === "error" ? " err" :
      s.status === "stopped" ? " warn" : "");
  cs.title = s.error || "";

  const banner = $("errorBanner");
  if (s.error) {
    banner.hidden = false;
    banner.textContent = "Error: " + s.error;
  } else {
    banner.hidden = true;
    banner.textContent = "";
  }

  // Token-exhaustion warning (per cycle): which stage was cut off by the
  // output limit and what to change.
  const warnBanner = $("warnBanner");
  if (s.token_warning) {
    warnBanner.hidden = false;
    warnBanner.textContent = "⚠ " + s.token_warning;
  } else {
    warnBanner.hidden = true;
    warnBanner.textContent = "";
  }

  $("auditNote").hidden = s.mode !== "AUDIT";
  $("seedHint").textContent = s.seed ? `(seed ${s.seed})` : "(seed: random)";

  // Stage 1 context indicator: what extra material this cycle's Stage 1
  // message actually carries (audit findings / loop rules) — a visible
  // confirmation of the AUDIT->Stage-1 and loop-rules hand-offs.
  const ctxParts = [];
  if (s.audit_report) ctxParts.push("audit findings (" + s.audit_report.length + " chars)");
  if (s.rules) ctxParts.push("loop rules (" + s.rules.length + " chars)");
  $("ctx-stage1").textContent = ctxParts.length ? "context: " + ctxParts.join(" + ") : "";

  $("tab-newprompt").textContent = s.new_prompt ||
    (s.parse_status === "audit" && s.status === "done"
      ? "(audit mode: findings only — no new prompt. Switch to a change mode " +
        "and press Continue to apply them.)"
      : "");
  $("tab-changelog").textContent = s.changelog || "";
  const parseLine2 = $("parseLine");
  if (s.parse_status && s.parse_status !== "audit") {
    parseLine2.hidden = false;
    parseLine2.className = "parse-line " +
      (s.parse_status === "ok" ? "good" :
       s.parse_status === "loose" ? "warn" : "bad");
    parseLine2.textContent = "Parse: " + s.parse_status.toUpperCase() +
      ((s.parse_warnings && s.parse_warnings.length)
        ? " — " + s.parse_warnings.join("; ") : "");
  }

  // thinking summaries from snapshot (token estimate, not chars)
  for (const stage of STAGE_KEYS) {
    const len = (s[stage].reasoning || "").length;
    if (len) {
      const sum = $("thinksum-" + stage);
      if (sum) sum.textContent = "Thinking ~" + fmtNum(estTokens(len)) + " tok";
    }
  }

  // restore exact token counters from the snapshot (e.g. after a page reload)
  for (const stage of TOK_STAGES) {
    const usage = s[stage] && s[stage].usage;
    if (usage && usage.completion_tokens != null) {
      const t = ensureTracker(stage);
      if (!t.usage) {
        t.usage = usage;
        if (t.finalElapsed == null) t.finalElapsed = 0;
        renderTokenCounter(stage);
      }
    }
  }

  const running = s.status === "running";
  $("btnRun").disabled = running;
  $("btnStop").disabled = !running;
  $("btnContinue").disabled = running || s.status !== "done";
  $("btnReset").disabled = running;
  $("btnSaveTarget").disabled = !s.new_prompt;
  $("btnDownload").disabled = !s.new_prompt;

  const ti = $("targetInfo");
  ti.textContent = s.target_name
    ? `${s.target_name} — ${(s.current_prompt || "").length} chars` +
      (s.target_file ? ` — ${s.target_file}` : " (path unknown)")
    : "no prompt loaded";
  ti.classList.toggle("missing", !(s.current_prompt || "").trim());
  $("targetPreview").textContent = s.current_prompt || "—";
}

/* ---------- SSE ---------- */

function connectEvents() {
  const es = new EventSource("/api/events");
  es.onopen = async () => {
    // (Re)connected: resync with the server so a terminal state published
    // during a disconnect window (error/stopped/done) is never lost —
    // otherwise the UI can stay on a stale "running" forever.
    const s = await api("/api/state");
    if (s) applyState(s);
  };
  es.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (msg.event === "chunk") onChunk(msg);
    else if (msg.event === "state" || msg.event === "parse") applyState(msg.data);
    else if (msg.event === "usage") {
      const { stage, data } = msg;
      const t = ensureTracker(stage);
      t.usage = data;
      t.finalElapsed = trackerElapsed(stage);  // freeze elapsed: first chunk -> usage
      renderTokenCounter(stage);
    } else if (msg.event === "prompt_tokens") {
      const { stage, data } = msg;
      const t = ensureTracker(stage);
      t.promptEst = (data && data.prompt_tokens) || 0;
      renderTokenCounter(stage);
    } else if (msg.event === "cycle_end") {
      applyState(msg.data);
      if (msg.data && msg.data.token_warning) {
        toast("Token limit hit: " + msg.data.token_warning, "warn");
      }
      loadHistory();
    }
  };
  es.onerror = () => { /* EventSource reconnects automatically */ };
}

/* ---------- settings: model slots ---------- */

function buildSlots() {
  let html = "";
  for (const name of SLOTS) {
    html +=
      '<details class="slot" open>' +
      '<summary><b>' + SLOT_LABELS[name] + '</b> <span class="hint">' +
      SLOT_DESC[name] + '</span></summary>' +
      '<label>Model' +
      '<select id="slot_' + name + '_model"></select>' +
      '</label>' +
      '<details class="adv"><summary>Advanced parameters</summary>' +
      '<div class="grid2">' +
      '<label>Temperature <input type="number" id="slot_' + name + '_temperature" step="0.05" min="0" max="2"></label>' +
      '<label>Max tokens <input type="number" id="slot_' + name + '_max_tokens" step="256" min="1"></label>' +
      '<label>Top K <input type="number" id="slot_' + name + '_top_k" step="1" min="1"></label>' +
      '<label>Top P <input type="number" id="slot_' + name + '_top_p" step="0.01" min="0" max="1"></label>' +
      '<label>Min P <input type="number" id="slot_' + name + '_min_p" step="0.01" min="0" max="1"></label>' +
      '<label>Repeat penalty <input type="number" id="slot_' + name + '_repeat_penalty" step="0.01" min="0.5"></label>' +
      '<label>Presence penalty <input type="number" id="slot_' + name + '_presence_penalty" step="0.05" min="-2" max="2"></label>' +
      '<label>Thinking <select id="slot_' + name + '_thinking">' +
      '<option value="default">default (model)</option>' +
      '<option value="off">off</option>' +
      '<option value="on">on</option>' +
      '</select></label>' +
      '<label class="wide">Reasoning effort ' +
      '<span class="hint inline">(fixed standard list; "default" = model default; unsupported values are ignored by the router)</span><br>' +
      '<select id="slot_' + name + '_reasoning_effort"></select></label>' +
      '</div>' +
      '<label class="wide">chat_template_kwargs ' +
      '<textarea id="slot_' + name + '_chat_template_kwargs" rows="2" ' +
      'placeholder=\'{"enable_thinking": false}\' spellcheck="false"></textarea></label>' +
      '<p class="hint" id="slot_' + name + '_ctk_hint">Raw chat_template_kwargs (JSON). Merged last, so these values ' +
      'win over the Thinking setting. Useful for model-specific flags.</p>' +
      '</details></details>';
  }
  $("slotContainer").innerHTML = html;
  for (const name of SLOTS) {
    const fields = ["_model", "_temperature", "_top_k", "_top_p", "_min_p",
      "_repeat_penalty", "_presence_penalty", "_max_tokens", "_thinking",
      "_reasoning_effort", "_chat_template_kwargs"];
    for (const f of fields) {
      $("slot_" + name + f).addEventListener("input", scheduleConfigSave);
    }
  }
}

/* Model dropdowns + standard effort list */

let serverModels = [];       // model ids reported by the router
let effortOptions = ["default", "low", "medium", "high", "xhigh"];  // fallback

function modelOptionsHtml(selected) {
  const opts = new Set();
  if (selected) opts.add(selected);
  for (const m of serverModels) opts.add(m);
  let html = "";
  for (const m of [...opts].sort((a, b) => a.localeCompare(b))) {
    html += '<option value="' + escapeAttr(m) + '">' + escapeHtml(m) + "</option>";
  }
  return html;
}

function fillModelSelects() {
  for (const name of SLOTS) {
    const sel = $("slot_" + name + "_model");
    if (!sel) continue;
    const configured = (cfg && cfg[name] && cfg[name].model) || "";
    sel.innerHTML = modelOptionsHtml(configured);
    sel.value = configured;
    sel.disabled = !serverModels.length && !configured;
  }
}

function fillEffortSelects() {
  const spec = providers[currentProvider];
  const values = (spec && spec.efforts) || effortOptions;
  for (const name of SLOTS) {
    const sel = $("slot_" + name + "_reasoning_effort");
    if (!sel) continue;
    let html = "";
    for (const v of values) {
      html += '<option value="' + escapeAttr(v) + '">' +
        escapeHtml(v) + (v === "default" ? " (model default)" : "") + "</option>";
    }
    const configured = (cfg && cfg[name] && cfg[name].reasoning_effort) || "default";
    if (!values.includes(configured)) {
      html += '<option value="' + escapeAttr(configured) + '">' +
        escapeHtml(configured) + "</option>";
    }
    sel.innerHTML = html;
    sel.value = configured;
  }
}

/* ---------- provider handling ---------- */

// Mapping of ModelSlot field -> input id suffix (used to show/hide fields).
const PROVIDER_FIELD_SUFFIX = {
  temperature: "_temperature",
  top_k: "_top_k",
  top_p: "_top_p",
  min_p: "_min_p",
  repeat_penalty: "_repeat_penalty",
  presence_penalty: "_presence_penalty",
  max_tokens: "_max_tokens",
  thinking: "_thinking",
  reasoning_effort: "_reasoning_effort",
  chat_template_kwargs: "_chat_template_kwargs",
};

async function loadProviders() {
  const r = await api("/api/providers");
  if (!r || !Array.isArray(r.providers) || !r.providers.length) return false;
  providers = {};
  for (const p of r.providers) providers[p.id] = p;
  const sel = $("cfgProvider");
  sel.innerHTML = r.providers
    .map((p) => '<option value="' + escapeAttr(p.id) + '">' +
      escapeHtml(p.label) + "</option>")
    .join("");
  sel.value = (cfg && providers[cfg.provider]) ? cfg.provider : r.default;
  currentProvider = sel.value;
  return true;
}

function applyProvider() {
  const spec = providers[currentProvider];
  if (!spec) return;
  const visible = new Set(spec.visible_fields);
  for (const name of SLOTS) {
    for (const f of Object.keys(PROVIDER_FIELD_SUFFIX)) {
      const input = $("slot_" + name + PROVIDER_FIELD_SUFFIX[f]);
      if (!input) continue;
      const label = input.closest("label");
      if (label) label.style.display = visible.has(f) ? "" : "none";
      if (input.type !== "select-one") {
        input.title = (spec.hints && spec.hints[f]) || "";
      }
    }
    // thinking is a select: hint goes on the label
    const thinkInput = $("slot_" + name + "_thinking");
    if (thinkInput) {
      const thinkLabel = thinkInput.closest("label");
      if (thinkLabel) thinkLabel.title = (spec.hints && spec.hints.thinking) || "";
    }
    const ctkHint = $("slot_" + name + "_ctk_hint");
    if (ctkHint) ctkHint.style.display = visible.has("chat_template_kwargs") ? "" : "none";
  }
  fillEffortSelects();
  $("endpointHint").textContent = "default for " + spec.label + " — editable";
  $("providerNotes").textContent = spec.notes || "";
}

async function onProviderChange() {
  const newId = $("cfgProvider").value;
  if (!providers[newId] || newId === currentProvider) return;
  currentProvider = newId;
  applyProvider();
  // Ask the server to switch the provider: it restores THIS provider's
  // stored endpoint, API key and model slots (per-provider settings). A
  // plain {provider} payload is sent so a pending debounced save (which
  // still carries the previous provider's endpoint/key in the fields)
  // cannot overwrite the new provider's settings.
  clearTimeout(saveTimer);
  const saved = await api("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ provider: newId }),
  });
  if (saved) {
    cfg = saved;
    fillConfig();
    refreshModels();
    const ind = $("saveIndicator");
    ind.textContent = "saved";
    setTimeout(() => { ind.textContent = ""; }, 1500);
  } else {
    // The switch failed: roll the selector back to the server's provider.
    const sel = $("cfgProvider");
    sel.value = cfg && providers[cfg.provider] ? cfg.provider : currentProvider;
    currentProvider = sel.value;
    applyProvider();
  }
}

function slotPayload(name) {
  const num = (id, dflt) => {
    const x = parseFloat($(id).value);
    return Number.isFinite(x) ? x : dflt;
  };
  return {
    model: $("slot_" + name + "_model").value.trim(),
    temperature: num("slot_" + name + "_temperature", 1.0),
    top_k: Math.max(1, Math.round(num("slot_" + name + "_top_k", 20))),
    top_p: num("slot_" + name + "_top_p", 0.95),
    min_p: num("slot_" + name + "_min_p", 0.0),
    repeat_penalty: num("slot_" + name + "_repeat_penalty", 1.0),
    presence_penalty: num("slot_" + name + "_presence_penalty", 0.0),
    max_tokens: Math.max(1, Math.round(num("slot_" + name + "_max_tokens", 65536))),
    thinking: $("slot_" + name + "_thinking").value,
    reasoning_effort: $("slot_" + name + "_reasoning_effort").value,
    chat_template_kwargs: $("slot_" + name + "_chat_template_kwargs").value,
  };
}

function buildModes() {
  let html = "";
  for (const [value] of MODES) {
    html += '<option value="' + value + '">' + value + "</option>";
  }
  $("cfgMode").innerHTML = html;
  $("cfgMode").addEventListener("change", () => {
    $("modeHint").textContent =
      (MODES.find((m) => m[0] === $("cfgMode").value) || [null, ""])[1];
    scheduleConfigSave();
  });
}

function fillConfig() {
  $("cfgEndpoint").value = cfg.endpoint || "";
  $("cfgApiKey").value = cfg.api_key || "";
  $("cfgProvider").value =
    providers[cfg.provider] ? cfg.provider : currentProvider;
  currentProvider = $("cfgProvider").value;
  applyProvider();
  $("cfgMode").value = cfg.mode || "OPTIMIZE";
  $("modeHint").textContent =
    (MODES.find((m) => m[0] === cfg.mode) || [null, ""])[1];
  $("cfgSeed").value = cfg.seed || "";
  $("cfgAnalyzeReasoning").checked = !!cfg.analyze_reasoning;
  $("cfgResponseLanguage").value = cfg.response_language || "russian";
  $("cfgTestCase").value = cfg.test_case || "";
  $("cfgComment").value = cfg.comment || "";
  $("cfgLoop").checked = !!cfg.loop_enabled;
  $("cfgLoopCycles").value = cfg.loop_cycles || 5;
  $("cfgRules").value = cfg.rules || "";
  $("loopRulesWrap").hidden = !$("cfgLoop").checked;
  $("cfgLengthLimit").checked = !!cfg.length_limit_enabled;
  $("cfgLengthLimitValue").value = cfg.length_limit || "";
  $("targetPath").value = cfg.target_file || "";
  for (const name of SLOTS) {
    const s = cfg[name];
    if (!s) continue;
    $("slot_" + name + "_temperature").value = s.temperature;
    $("slot_" + name + "_top_k").value = s.top_k;
    $("slot_" + name + "_top_p").value = s.top_p;
    $("slot_" + name + "_min_p").value = s.min_p;
    $("slot_" + name + "_repeat_penalty").value = s.repeat_penalty;
    $("slot_" + name + "_presence_penalty").value = s.presence_penalty;
    $("slot_" + name + "_max_tokens").value = s.max_tokens;
    $("slot_" + name + "_thinking").value = s.thinking || "default";
    $("slot_" + name + "_reasoning_effort").value = s.reasoning_effort || "default";
    $("slot_" + name + "_chat_template_kwargs").value = s.chat_template_kwargs || "{}";
  }
  fillModelSelects();
  fillEffortSelects();
}

function scheduleConfigSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveConfigNow, 600);
}

async function saveConfigNow() {
  clearTimeout(saveTimer);
  if (!cfg) return;  // config not loaded yet — skip
  // The length limit is either off or a positive number of characters:
  // the server rejects enabled+missing value with 400, so pre-validate.
  if ($("cfgLengthLimit").checked &&
      !(parseFloat($("cfgLengthLimitValue").value) > 0)) {
    toast("Length limit is enabled — enter a positive limit value (chars) " +
      "or uncheck it.", "err");
    return;
  }
  const payload = {
    provider: currentProvider,
    mode: $("cfgMode").value,
    seed: $("cfgSeed").value.trim(),
    analyze_reasoning: $("cfgAnalyzeReasoning").checked,
    response_language: $("cfgResponseLanguage").value,
    test_case: $("cfgTestCase").value,
    comment: $("cfgComment").value,
    target_file: $("targetPath").value.trim(),
    loop_enabled: $("cfgLoop").checked,
    loop_cycles: Math.max(1, Math.round(parseFloat($("cfgLoopCycles").value) || 5)),
    rules: $("cfgRules").value,
    length_limit_enabled: $("cfgLengthLimit").checked,
    length_limit: Math.max(
      0, Math.round(parseFloat($("cfgLengthLimitValue").value) || 0)
    ),
    improver: slotPayload("improver"),
    writer: slotPayload("writer"),
    generator: slotPayload("generator"),
    evaluator: slotPayload("evaluator"),
    endpoint: $("cfgEndpoint").value.trim(),
    api_key: $("cfgApiKey").value,
  };
  const saved = await api("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (saved) {
    cfg = saved;
    const ind = $("saveIndicator");
    ind.textContent = "saved";
    setTimeout(() => { ind.textContent = ""; }, 1500);
  }
}

async function refreshModels() {
  const r = await api("/api/server");
  const el = $("serverStatus");
  if (r && r.ok) {
    el.classList.add("online");
    el.classList.remove("offline");
    el.querySelector(".server-text").textContent =
      r.endpoint + " \u00b7 " + r.models.length + " model(s)";
    el.title = r.models.join("\n");
    serverModels = r.models.slice();
    fillModelSelects();
    fillEffortSelects();
    $("modelsHint").textContent = r.models.length + " models";
  } else {
    el.classList.add("offline");
    el.classList.remove("online");
    el.querySelector(".server-text").textContent = "router offline";
    el.title = (r && r.error) || "";
    serverModels = [];
    fillModelSelects();
    $("modelsHint").textContent = "offline — dropdowns keep saved values";
  }
}

/* ---------- target prompt loading ---------- */

function bindPromptLoading() {
  $("btnPickFile").onclick = () => $("filePicker").click();
  $("filePicker").onchange = async () => {
    const file = $("filePicker").files[0];
    if (!file) return;
    const text = await file.text();
    const r = await api("/api/prompt/content", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: file.name, content: text }),
    });
    if (r) {
      applyState(r);
      toast("Loaded " + file.name + " (" + text.length + " chars)");
    }
    $("filePicker").value = "";
  };
  $("btnLoadPath").onclick = async () => {
    const path = $("targetPath").value.trim();
    if (!path) return;
    const r = await api("/api/prompt/path", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    if (r) {
      applyState(r);
      toast("Prompt loaded from " + path);
    }
  };
}

/* ---------- cycle control ---------- */

async function startCycle(action) {
  // Pre-flight validation: give immediate, explicit feedback instead of
  // letting the server flip to "running" and error out a moment later.
  const s = runnerState || {};
  if (!s.current_prompt || !s.current_prompt.trim()) {
    toast("System prompt not loaded — load a prompt file first " +
      "(Settings → Target prompt).", "err");
    return;
  }
  if (cfg && cfg.mode !== "AUDIT" && !(cfg.test_case || "").trim()) {
    toast("Test case is empty — Stages 2-3 need it. Fill it in Settings " +
      "or use AUDIT mode.", "err");
    return;
  }
  if (cfg && cfg.loop_enabled && cfg.mode === "AUDIT") {
    toast("Loop is not supported in AUDIT mode — uncheck the loop or use " +
      "a change mode.", "err");
    return;
  }
  // Continuing from an AUDIT needs a change mode: the audit produced
  // findings (fed to Stage 1), not a new prompt.
  if (action === "continue" && runnerState &&
      runnerState.status === "done" && runnerState.parse_status === "audit" &&
      cfg && cfg.mode === "AUDIT") {
    toast("Continue after an audit needs a change mode — switch to e.g. " +
      "OPTIMIZE first.", "err");
    return;
  }
  await saveConfigNow(); // flush pending settings first
  const r = await api("/api/cycle/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action }),
  });
  if (!r) return;
  applyState(r);
  // Defensive: the server sets status=running synchronously before
  // returning, so the snapshot above already reflects it — make sure the
  // buttons never show a stale state regardless of event ordering.
  $("btnRun").disabled = true;
  $("btnStop").disabled = false;
  $("btnContinue").disabled = true;
  $("btnReset").disabled = true;
  // The comment was consumed by this cycle: it is now cleared on the server
  // and in the field, so it is never auto-sent on the next "Continue".
  $("cfgComment").value = "";
}

function bindCycleButtons() {
  $("btnRun").onclick = () => startCycle("run");
  $("btnStop").onclick = () => {
    api("/api/cycle/stop", { method: "POST" });
    toast("Stop requested — the current generation will be interrupted.", "warn");
  };
  $("btnContinue").onclick = () => {
    const s = runnerState || {};
    const fromAudit = s.status === "done" && s.parse_status === "audit";
    if (fromAudit && cfg && cfg.mode === "AUDIT") {
      toast("Continue after an audit needs a change mode — switch to e.g. " +
        "OPTIMIZE first.", "err");
      return;
    }
    const loopPart = (cfg && cfg.loop_enabled)
      ? "\n\nLoop is enabled: " + (cfg.loop_cycles || 1) +
        " cycles will run automatically (Stop works between cycles)."
      : "";
    const text = fromAudit
      ? "Apply the audit?\n\nThe next cycle runs in mode " +
        (cfg ? cfg.mode : "") + " with the audit findings fed into Stage 1. " +
        "The target prompt stays unchanged until you save it." + loopPart
      : "Start the next iteration?\n\nThe NEW prompt becomes the current prompt; " +
        "the report and change log are fed back into Stage 1." + loopPart;
    if (confirm(text)) {
      startCycle("continue");
    }
  };
  $("btnReset").onclick = () => {
    if (confirm("Reset pipeline state? (comment, report, change log, iteration counter)\n" +
      "The loaded target prompt and settings are kept.")) {
      api("/api/cycle/reset", { method: "POST" }).then((r) => r && applyState(r));
    }
  };
  $("btnSaveTarget").onclick = async () => {
    const r = await api("/api/prompt/save_new", { method: "POST" });
    if (r) toast("Saved to " + r.saved_to + "\nBackup: " + r.backup);
  };
  $("btnDownload").onclick = () => {
    if (!runnerState || !runnerState.new_prompt) return;
    const blob = new Blob([runnerState.new_prompt], { type: "text/plain" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "prompt_iteration_" + runnerState.iteration + ".txt";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  };
}

/* ---------- stage 2 tabs ---------- */

function bindStage2Tabs() {
  document.querySelectorAll("#stage2Tabs .tab").forEach((tab) => {
    tab.onclick = () => {
      document.querySelectorAll("#stage2Tabs .tab")
        .forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      $("tab-newprompt").hidden = tab.dataset.tab !== "newprompt";
      $("tab-changelog").hidden = tab.dataset.tab !== "changelog";
    };
  });
}

/* ---------- history ---------- */

async function loadHistory() {
  const r = await api("/api/history");
  const list = $("historyList");
  if (!r || !r.iterations.length) {
    list.innerHTML = '<p class="hint">No saved iterations yet.</p>';
    return;
  }
  let html = "";
  for (const it of r.iterations) {
    const meta = it.meta || {};
    html +=
      '<details class="hist-item">' +
      '<summary><b>' + escapeAttr(it.name) + '</b> ' +
      '<span class="hint">' + escapeAttr(meta.mode || "") + " \u00b7 " +
      escapeAttr(meta.status || "") + (meta.timestamp ? " \u00b7 " +
      escapeAttr(meta.timestamp) : "") + "</span></summary>" +
      '<div class="hist-files">' +
      '<select>' + it.files.map((f) =>
        '<option value="' + escapeAttr(f) + '">' + escapeAttr(f) + "</option>"
      ).join("") + "</select>" +
      '<pre class="pre-wrap hist-content">—</pre>' +
      "</div></details>";
  }
  list.innerHTML = html;
  list.querySelectorAll(".hist-item").forEach((item) => {
    const name = item.querySelector("summary b").textContent;
    const sel = item.querySelector("select");
    const pre = item.querySelector(".hist-content");
    sel.onchange = async () => {
      pre.textContent = "loading\u2026";
      const f = await api("/api/history/" + encodeURIComponent(name) +
        "/file/" + encodeURIComponent(sel.value));
      pre.textContent = f ? (f.content || "(empty)") : "(load failed)";
    };
  });
}

/* ---------- settings wiring ---------- */

function bindSimpleFields() {
  for (const id of ["cfgSeed", "cfgTestCase", "cfgComment", "targetPath"]) {
    $(id).addEventListener("input", scheduleConfigSave);
  }
  $("cfgAnalyzeReasoning").addEventListener("change", scheduleConfigSave);
  $("cfgResponseLanguage").addEventListener("change", scheduleConfigSave);
  $("cfgLoop").addEventListener("change", () => {
    $("loopRulesWrap").hidden = !$("cfgLoop").checked;
    scheduleConfigSave();
  });
  $("cfgLengthLimit").addEventListener("change", scheduleConfigSave);
  for (const id of ["cfgLoopCycles", "cfgRules", "cfgLengthLimitValue"]) {
    $(id).addEventListener("input", scheduleConfigSave);
  }
  $("btnModels").onclick = refreshModels;
  $("cfgEndpoint").addEventListener("input", scheduleConfigSave);
  $("cfgApiKey").addEventListener("input", scheduleConfigSave);
  $("cfgProvider").addEventListener("change", onProviderChange);
  $("btnToggleKey").onclick = () => {
    const inp = $("cfgApiKey");
    const show = inp.type === "password";
    inp.type = show ? "text" : "password";
    $("btnToggleKey").textContent = show ? "Hide" : "Show";
  };
}

/* ---------- init ---------- */

(async function init() {
  buildSlots();
  buildModes();
  bindSimpleFields();
  bindPromptLoading();
  bindCycleButtons();
  bindStage2Tabs();

  cfg = await api("/api/config");
  await loadProviders();
  if (cfg) fillConfig();
  const s = await api("/api/state");
  if (s) applyState(s);

  connectEvents();
  refreshModels();
  setInterval(refreshModels, 20000);
  loadHistory();
})();







