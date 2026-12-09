"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const state = {
  items: new Map(),       // id -> data
  order: [],
  sel: null,
  filter: "all",
  busy: false,
  settings: {},
};
let api = null;

/* ---------------- helpers ---------------- */
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function fmtSize(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  return (n / 1048576).toFixed(2) + " MB";
}
function toast(msg, kind = "") {
  const t = el("div", "toast " + kind, msg);
  $("#toasts").appendChild(t);
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 320); }, 2600);
}

/* ---------------- segmented controls ---------------- */
function initSeg(seg, value, onChange) {
  let thumb = $(".thumb", seg);
  if (!thumb) { thumb = el("span", "thumb"); seg.prepend(thumb); }
  const set = (v, silent) => {
    const btns = $$("button", seg);
    const b = btns.find(x => x.dataset.v === v) || btns[0];
    btns.forEach(x => x.classList.toggle("on", x === b));
    thumb.style.left = b.offsetLeft + "px";
    thumb.style.width = b.offsetWidth + "px";
    if (!silent) onChange && onChange(b.dataset.v);
  };
  $$("button", seg).forEach(b => b.addEventListener("click", () => set(b.dataset.v)));
  requestAnimationFrame(() => set(value, true));
  seg._set = set;
  return set;
}

/* ---------------- theme ---------------- */
function applyTheme(t) {
  const dark = t === "dark" || (t === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
}

/* ---------------- rendering ---------------- */
function counts() {
  let meta = 0, stealth = 0, done = 0;
  for (const it of state.items.values()) {
    if (it.has_meta && it.status !== "done") meta++;
    if (it.stealth && it.status !== "done") stealth++;
    if (it.status === "done") done++;
  }
  const n = state.items.size;
  $("#cntAll").textContent = n + "장";
  const cm = $("#cntMeta"); cm.hidden = !meta; cm.textContent = "메타 " + meta;
  const cs = $("#cntStealth"); cs.hidden = !stealth; cs.textContent = "숨김 " + stealth;
  const cd = $("#cntDone"); cd.hidden = !done; cd.textContent = "완료 " + done;
  $("#drop").style.display = n ? "none" : "";
  $("#grid").classList.toggle("show", n > 0);
  const pending = targets().length;
  const all = runnable().length;
  const go = $("#btnGo");
  if (!state.busy) {
    go.disabled = all === 0;
    $(".go-label", go).textContent = pending || !all ? "메타데이터 제거" : "다시 제거";
    $("#goSub").textContent = n === 0 ? "이미지를 추가하세요"
      : pending ? `${pending}장 정리하기` : all ? `${all}장 다시 저장하기` : "처리할 이미지가 없어요";
  }
}

// images not cleaned yet
function targets() {
  return runnable().filter(id => state.items.get(id).status !== "done");
}
// every image that can be processed (used to re-run after everything is done)
function runnable() {
  return state.order.filter(id => {
    const it = state.items.get(id);
    return it && !it.error;
  });
}

function badgeList(it) {
  const out = [];
  if (it.error) out.push(["오류", "danger"]);
  else if (it.status === "done") out.push(["정리됨", "ok"]);
  else {
    const n = it.entries.length;
    if (n) out.push([`메타 ${n}`, "warn"]);
    if (it.stealth) out.push(["숨김 LSB", "danger"]);
    if (!n && !it.stealth) out.push(["깨끗함", "clean"]);
  }
  out.push([it.fmt || "?", ""]);
  return out;
}

function renderCard(it) {
  let c = document.getElementById("c_" + it.id);
  if (!c) {
    c = el("div", "card");
    c.id = "c_" + it.id;
    const img = el("img"); img.src = it.thumb; img.loading = "lazy"; img.draggable = false;
    c.append(img, el("div", "shade"), el("div", "bdg"), el("div", "nm"));
    const st = el("div", "state"); st.appendChild(el("div", "spinner")); c.appendChild(st);
    const x = el("button", "x", "×"); x.title = "목록에서 빼기";
    x.addEventListener("click", e => { e.stopPropagation(); removeItem(it.id); });
    c.appendChild(x);
    c.addEventListener("click", () => select(it.id));
    c.addEventListener("dblclick", () => api.reveal(it.dst || it.path));
    $("#grid").appendChild(c);
  }
  $(".nm", c).textContent = it.name;
  const b = $(".bdg", c); b.replaceChildren();
  badgeList(it).forEach(([t, k]) => b.appendChild(el("span", "tag " + k, t)));
  c.classList.toggle("working", it.status === "working");
  c.classList.toggle("done", it.status === "done");
  c.classList.toggle("err", it.status === "error" || it.status === "warn");
  c.classList.toggle("sel", state.sel === it.id);
  c.style.display = visible(it) ? "" : "none";
}
function visible(it) {
  if (state.filter === "meta") return it.has_meta && it.status !== "done";
  if (state.filter === "done") return it.status === "done";
  return true;
}

async function select(id) {
  state.sel = id;
  $$(".card").forEach(c => c.classList.toggle("sel", c.id === "c_" + id));
  const it = state.items.get(id);
  if (!it) { $("#insp").hidden = true; $("#inspEmpty").hidden = false; return; }
  $("#inspEmpty").hidden = true; $("#insp").hidden = false;
  $("#inspImg").src = it.thumb;
  $("#inspName").textContent = it.name;
  let info = `${it.fmt} · ${it.width}×${it.height} · ${fmtSize(it.size)}`;
  if (it.status === "done" && it.after) info += ` → ${fmtSize(it.after)}`;
  $("#inspInfo").textContent = info;
  const bd = $("#inspBadges"); bd.replaceChildren();
  badgeList(it).forEach(([t, k]) => bd.appendChild(el("span", "tag " + k, t)));
  if (it.stealth && it.status !== "done") bd.appendChild(el("span", "tag", it.stealth.magic));
  if (/\d{6,}/.test(it.name) && it.status !== "done") bd.appendChild(el("span", "tag warn", "파일명에 시드 포함?"));
  $("#inspPrompt").textContent = it.prompt || "";
  $("#inspNeg").textContent = it.negative || "";
  $("#inspSeed").textContent = it.seed || "";
  const raw = $("#inspRaw"); raw.replaceChildren();
  const full = await api.get_full_meta(id) || it;
  (full.entries || []).forEach(e => {
    const kv = el("div", "kv"); kv.append(el("b", "", `${e.key}  ·  ${e.kind}`), el("span", "", e.value)); raw.appendChild(kv);
  });
  if (full.stealth) {
    const kv = el("div", "kv"); kv.append(el("b", "", `알파 LSB 숨김 데이터 · ${full.stealth.magic}`), el("span", "", full.stealth.text)); raw.appendChild(kv);
  }
  if (!raw.children.length) raw.appendChild(el("div", "kv", "메타데이터 없음"));
  if (it.dst) { const kv = el("div", "kv"); kv.append(el("b", "", "저장 위치"), el("span", "", it.dst)); raw.appendChild(kv); }
}

async function removeItem(id) {
  if (state.busy) return;
  await api.remove_item(id);
  state.items.delete(id);
  state.order = state.order.filter(x => x !== id);
  document.getElementById("c_" + id)?.remove();
  if (state.sel === id) select(state.order[0] || null);
  counts();
}

/* ---------------- python -> js events ---------------- */
window.onPy = (ev, d) => {
  if (ev === "scan_start") {
    if (d.count === 0) toast("추가할 새 이미지가 없어요");
    else $("#goSub").textContent = `${d.count}장 분석 중…`;
  } else if (ev === "item") {
    d.status = d.error ? "error" : "idle";
    state.items.set(d.id, d); state.order.push(d.id);
    renderCard(d);
    if (!state.sel) select(d.id);
    counts();
  } else if (ev === "scan_done") {
    if (d.count) toast(`${d.count}장 추가됨`);
    counts();
  } else if (ev === "progress") {
    const it = state.items.get(d.id);
    if (it) {
      it.status = d.state;
      if (d.dst) { it.dst = d.dst; it.after = d.after; }
      if (d.state === "error") it.errmsg = d.msg;
      renderCard(it);
      if (d.state === "working") document.getElementById("c_" + d.id)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      if (state.sel === d.id && d.state !== "working") select(d.id);
    }
    if (d.state !== "working") {
      $("#progText").textContent = `${d.i}/${d.total}`;
      $("#ring").style.strokeDashoffset = 100.5 * (1 - d.i / d.total);
    }
  } else if (ev === "finished") {
    setBusy(false);
    if (d.cancelled) toast("중단했어요");
    if (d.ok) toast(`✓ ${d.ok}장 메타데이터 제거 완료 · ${fmtSize(Math.max(0, d.saved))} 절약`, "ok");
    if (d.fail) toast(`${d.fail}장 실패 — 카드를 눌러 확인하세요`, "err");
    $("#btnOpenOut").hidden = !d.out_dir;
    counts();
  }
};

function setBusy(b, total = 0) {
  state.busy = b;
  const go = $("#btnGo");
  go.classList.toggle("stop", b);
  go.disabled = false;
  $(".go-label", go).textContent = b ? "중단" : "메타데이터 제거";
  $("#progress").hidden = !b;
  if (b) { $("#progText").textContent = "0/" + total; $("#ring").style.strokeDashoffset = 100.5; $("#goSub").textContent = "처리 중…"; }
  counts();
}

/* ---------------- output folder ---------------- */
function updateOutDir() {
  const custom = $("#segOut .on")?.dataset.v === "custom";
  const btn = $("#btnOutDir");
  const dir = state.settings.custom_dir || "";
  btn.hidden = !custom;
  btn.classList.toggle("need", custom && !dir);
  $("#outDirText").textContent = dir || "폴더 선택";
  btn.title = dir ? dir + "\n(눌러서 바꾸기)" : "저장할 폴더를 고르세요";
}
async function chooseOutDir() {
  const p = await api.pick_output_dir();
  if (p) { state.settings.custom_dir = p; toast("저장 폴더: " + p); }
  updateOutDir();
  return p;
}
async function onOutMode(v) {
  if (v === "custom" && !state.settings.custom_dir) await chooseOutDir();
  persist();
  updateOutDir();
}

/* ---------------- actions ---------------- */
function collectSettings() {
  return {
    out_mode: $("#segOut .on")?.dataset.v, rename: $("#segRename .on")?.dataset.v,
    stealth_mode: $("#segStealth .on")?.dataset.v,
    scrub_rgb_lsb: $("#tgRgb").checked, keep_icc: $("#tgIcc").checked,
    keep_mtime: $("#tgMtime").checked, recursive: $("#tgRec").checked,
    folder_name: $("#txtFolder").value.trim().replace(/[\\/:*?"<>|]/g, "") || "cleaned",
    custom_dir: state.settings.custom_dir || "",
    theme: state.settings.theme,
  };
}
function persist() { state.settings = { ...state.settings, ...collectSettings() }; api.save_settings(state.settings); }

async function go() {
  if (state.busy) { api.stop(); return; }
  const pending = targets();
  const ids = pending.length ? pending : runnable();   // nothing left → re-run everything
  if (!ids.length) return;
  let s = collectSettings();
  if (s.out_mode === "custom" && !s.custom_dir) {
    if (!(await chooseOutDir())) { toast("저장 폴더를 먼저 골라주세요", "err"); return; }
    s = collectSettings();
  }
  if (s.out_mode === "overwrite" && !confirm(`원본 ${ids.length}장을 덮어써요. 되돌릴 수 없어요. 계속할까요?`)) return;
  setBusy(true, ids.length);
  $("#btnOpenOut").hidden = true;
  const ok = await api.start(ids, s);
  if (!ok) { setBusy(false); toast("시작하지 못했어요 — 저장 폴더를 확인해 주세요", "err"); }
}

async function paste() {
  const r = await api.paste();
  if (!r.ok) toast(r.msg, "err");
}

async function copy(kind, btn) {
  const it = state.items.get(state.sel);
  const txt = it && it[kind];
  if (!txt) return;
  try { await navigator.clipboard.writeText(txt); } catch { await api.copy_text(txt); }
  btn.textContent = "복사됨"; btn.classList.add("copied");
  setTimeout(() => { btn.textContent = "복사"; btn.classList.remove("copied"); }, 1200);
}

function move(delta) {
  const vis = state.order.filter(id => visible(state.items.get(id)));
  if (!vis.length) return;
  let i = vis.indexOf(state.sel);
  i = Math.max(0, Math.min(vis.length - 1, i + delta));
  select(vis[i]);
  document.getElementById("c_" + vis[i])?.scrollIntoView({ block: "nearest" });
}

/* ---------------- init ---------------- */
async function init() {
  api = window.pywebview.api;
  state.settings = await api.get_settings();
  const s = state.settings;
  applyTheme(s.theme);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(state.settings.theme));

  initSeg($("#segOut"), s.out_mode, onOutMode);
  $("#btnOutDir").onclick = chooseOutDir;
  requestAnimationFrame(updateOutDir);
  initSeg($("#segRename"), s.rename, persist);
  initSeg($("#segStealth"), s.stealth_mode, persist);
  initSeg($("#filterSeg"), "all", v => { state.filter = v; state.items.forEach(renderCard); });
  $("#tgRgb").checked = s.scrub_rgb_lsb; $("#tgIcc").checked = s.keep_icc;
  $("#tgMtime").checked = s.keep_mtime; $("#tgRec").checked = s.recursive;
  $("#txtFolder").value = s.folder_name;
  $$("#sheetBack input").forEach(i => i.addEventListener("change", persist));

  $("#btnFiles").onclick = () => api.pick_files();
  $("#btnFolder").onclick = () => api.pick_folder();
  $("#drop").onclick = () => api.pick_files();
  $("#btnPaste").onclick = paste;
  $("#btnGo").onclick = go;
  $("#btnOpenOut").onclick = () => api.open_output();
  $("#btnClear").onclick = async () => {
    if (state.busy) return;
    await api.clear(); state.items.clear(); state.order = []; $("#grid").replaceChildren(); select(null); counts();
  };
  $("#btnTheme").onclick = () => {
    const cur = document.documentElement.dataset.theme;
    state.settings.theme = cur === "dark" ? "light" : "dark";
    applyTheme(state.settings.theme); persist();
  };
  $("#btnMore").onclick = () => { $("#sheetBack").hidden = false; requestAnimationFrame(() => $("#segStealth")._set($("#segStealth .on")?.dataset.v || s.stealth_mode, true)); };
  $("#btnSheetClose").onclick = () => { persist(); $("#sheetBack").hidden = true; };
  $("#sheetBack").onclick = e => { if (e.target.id === "sheetBack") { persist(); $("#sheetBack").hidden = true; } };
  $("#btnReveal").onclick = () => { const it = state.items.get(state.sel); it && api.reveal(it.dst || it.path); };
  $("#btnRemove").onclick = () => state.sel && removeItem(state.sel);
  $$("[data-copy]").forEach(b => b.addEventListener("click", () => copy(b.dataset.copy, b)));

  // pointer-follow highlight on capsules
  document.addEventListener("pointermove", e => {
    const p = e.target.closest?.(".pill"); if (!p) return;
    const r = p.getBoundingClientRect();
    p.style.setProperty("--mx", (e.clientX - r.left) + "px"); p.style.setProperty("--my", (e.clientY - r.top) + "px");
  });

  // drag & drop visuals (paths are resolved on the Python side)
  let depth = 0;
  const ov = $("#dragOverlay");
  window.addEventListener("dragenter", e => { e.preventDefault(); depth++; ov.classList.add("on"); });
  window.addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; ov.classList.remove("on"); } });
  window.addEventListener("dragover", e => e.preventDefault());
  window.addEventListener("drop", e => { e.preventDefault(); depth = 0; ov.classList.remove("on"); });

  document.addEventListener("keydown", e => {
    if (e.target.matches("input.txt")) return;
    const k = e.key.toLowerCase();
    if (e.ctrlKey && k === "v") { e.preventDefault(); paste(); }
    else if (e.ctrlKey && e.shiftKey && k === "o") { e.preventDefault(); api.pick_folder(); }
    else if (e.ctrlKey && k === "o") { e.preventDefault(); api.pick_files(); }
    else if (e.ctrlKey && k === "enter") { e.preventDefault(); go(); }
    else if (k === "delete" && state.sel) removeItem(state.sel);
    else if (k === "escape") { if (!$("#sheetBack").hidden) $("#sheetBack").hidden = true; else if (state.busy) api.stop(); }
    else if (k === "arrowright" || k === "arrowdown") { e.preventDefault(); move(1); }
    else if (k === "arrowleft" || k === "arrowup") { e.preventDefault(); move(-1); }
  });
  window.addEventListener("resize", () => $$(".seg").forEach(sg => sg._set && sg._set($(".on", sg)?.dataset.v, true)));
  counts();
}

window.addEventListener("pywebviewready", init);
