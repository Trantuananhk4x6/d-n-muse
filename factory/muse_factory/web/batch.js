// Batch builder ("Hàng loạt"): media tray (images, source videos, audio) + one row per video.
// The draft lives in localStorage so a refresh never loses work.
import { $, h, api, toast, slug, readImage, castPicker } from "./core.js";

const KEY = "muse-batch-draft";
const MAX_REFS = 10;
const KIND = { image: "Ảnh", video: "Video", audio: "Âm thanh" };
const ASPECTS = [["9:16", "Dọc"], ["16:9", "Ngang"], ["1:1", "Vuông"]];
const DEFAULT_PROMPT = {
  image: "Làm [Ảnh 1] chuyển động tự nhiên, máy quay đẩy vào chậm, ánh sáng điện ảnh",
  video: "Làm lại [Video 1] sắc nét hơn, giữ nguyên nội dung, góc máy và nhịp dựng",
  audio: "Video minh hoạ khớp nhịp và cảm xúc của [Âm thanh 1]",
};

let media = [];                 // tray items from the server, newest first
const byId = new Map();
const selected = new Set();
const uploads = new Map();      // temp id -> {name, pct}
let pickerRow = null;
let onOpenBatch = () => {};
const draft = load();
const DOC_RE = /\.(docx|xlsx|pptx|pdf|txt|md|tsv|doc|xls|ppt)$/i;
const MAX_ROWS = 500;
const ai = { writer: "Muse", lanes: 1, busy: 0, undo: null };   // Claude writes when its key is saved

function load() {
  try {
    const d = JSON.parse(localStorage.getItem(KEY) || "{}");
    return { rows: Array.isArray(d.rows) ? d.rows : [], join: !!d.join, chain: !!d.chain, name: d.name || "",
             cast: Array.isArray(d.cast) ? d.cast : [] };
  } catch { return { rows: [], join: false, chain: false, name: "", cast: [] }; }
}
const save = () => localStorage.setItem(KEY, JSON.stringify(draft));
const newRow = (over = {}) => ({ key: crypto.randomUUID(), prompt: "", media: [], aspect: "9:16", duration: 10, count: 1, ...over });
const fmtTime = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;

// "[Ảnh 2]" for the 2nd image among this row's media
function tokenFor(row, id) {
  const kind = byId.get(id)?.kind;
  const n = row.media.filter((m) => byId.get(m)?.kind === kind).indexOf(id) + 1;
  return kind ? `[${KIND[kind]} ${n}]` : "";
}

// ---------- tray ----------
export async function refreshMedia() {
  try { media = (await api("/api/media")).items; } catch { media = []; }
  byId.clear();
  for (const m of media) byId.set(m.id, m);
  renderTray();
  renderRows();
}

function thumb(m) {
  if (m.kind === "audio") {
    return h("span", { class: "thumb audio", "aria-hidden": "true" }, noteIcon());
  }
  return h("img", { class: "thumb", src: m.thumb_url || m.url, alt: "", loading: "lazy" });
}
// h() makes HTML elements; an icon has to be built in the SVG namespace to render
function noteIcon() {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  for (const [tag, attrs] of [["path", { d: "M9 18V5l11-2v13" }], ["circle", { cx: 6, cy: 18, r: 3 }],
                              ["circle", { cx: 17, cy: 16, r: 3 }]]) {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    svg.append(el);
  }
  return svg;
}

function mediaTile(m, pressed, onclick) {
  return h("button", { type: "button", class: `tile-media kind-${m.kind}`, "aria-pressed": pressed, onclick,
                       title: m.name },
    thumb(m),
    h("span", { class: "kind", text: m.kind === "image" ? "Ảnh" : `${KIND[m.kind]} ${m.seconds ? fmtTime(m.seconds) : ""}`.trim() }),
    h("span", { class: "name", text: m.name }));
}

function renderTray() {
  const tray = $("#tray");
  const ups = [...uploads.entries()].map(([k, u]) => h("div", { class: "tile-media uploading", key: k },
    h("span", { class: "thumb" }), h("span", { class: "name", text: u.name }),
    h("span", { class: "up-bar" }, h("i", { style: `width:${u.pct}%` }))));
  const tiles = media.map((m) => mediaTile(m, selected.has(m.id), () => {
    selected.has(m.id) ? selected.delete(m.id) : selected.add(m.id);
    renderTray();
  }));
  tray.replaceChildren(...ups, ...tiles);
  if (!tiles.length && !ups.length) {
    tray.append(h("div", { class: "tray-empty" },
      h("strong", { text: "Kéo mọi thứ vào đây: Word, Excel, PowerPoint, PDF, ảnh, video, âm thanh" }),
      h("span", { text: "Thả nhiều file cùng lúc. Tài liệu được tách thành từng video, ảnh bên trong tự vào kho. Video dài hơn 2 phút tự cắt còn 2 phút." })));
  }
  const counts = ["image", "video", "audio"].map((k) => [k, media.filter((m) => m.kind === k).length]).filter(([, n]) => n);
  $("#tray-meta").textContent = counts.map(([k, n]) => `${n} ${KIND[k].toLowerCase()}`).join(", ")
    + (selected.size ? `, đang chọn ${selected.size}` : "");
  $("#tray-actions").classList.toggle("has-selection", selected.size > 0);
  $("#rows-from-media").textContent = selected.size ? `Mỗi tư liệu một video (${selected.size})` : "Mỗi tư liệu một video";
  $("#attach-all").disabled = !selected.size;
  $("#tray-clear").hidden = !selected.size;
  $("#tray-delete").hidden = !selected.size;
}

function uploadOne(file) {
  return new Promise((resolve) => {
    const tmp = crypto.randomUUID();
    uploads.set(tmp, { name: file.name, pct: 0 });
    renderTray();
    const done = (item, err) => { uploads.delete(tmp); if (err) toast(`${file.name}: ${err}`, true); resolve(item); };
    const send = (body, name) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/media?name=${encodeURIComponent(name)}`);
      xhr.setRequestHeader("X-Studio", "1");
      xhr.upload.onprogress = (e) => {
        if (!e.lengthComputable) return;
        uploads.get(tmp).pct = Math.round((e.loaded / e.total) * 100);
        const bar = $(`[key="${tmp}"] .up-bar i`);
        if (bar) bar.style.width = `${uploads.get(tmp).pct}%`;
      };
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch { /* non-JSON error page */ }
        xhr.status === 200 ? done(data) : done(null, data.error || `lỗi ${xhr.status}`);
      };
      xhr.onerror = () => done(null, "mất kết nối tới studio");
      xhr.send(body);
    };
    // very large phone photos: shrink in the browser, keep normal ones untouched
    if (file.type.startsWith("image/") && (file.size > 15 * 1024 * 1024 || !/jpe?g|png|webp/.test(file.type))) {
      readImage(file, 2400)
        .then((url) => fetch(url).then((r) => r.blob()))
        .then((blob) => send(blob, file.name.replace(/\.[^.]+$/, "") + ".jpg"))
        .catch((e) => done(null, e.message));
    } else send(file, file.name);
  });
}

async function addFiles(files) {
  const list = [...files];
  const csv = list.filter((f) => /\.csv$/i.test(f.name));
  const docs = list.filter((f) => DOC_RE.test(f.name));
  const rest = list.filter((f) => !/\.csv$/i.test(f.name) && !DOC_RE.test(f.name));
  for (const f of docs) importDoc(f);                 // runs alongside the media uploads
  const queue = [...rest];
  const added = [];
  const worker = async () => { while (queue.length) { const item = await uploadOne(queue.shift()); if (item) added.push(item); } };
  await Promise.all([worker(), worker()]);            // two uploads at a time
  await refreshMedia();
  if (added.length) {
    added.forEach((m) => selected.add(m.id));
    renderTray();
    toast(`Đã thêm ${added.length} tư liệu. Bấm "Mỗi tư liệu một video" hoặc gắn vào từng dòng.`);
  }
  for (const f of csv) {
    const text = await f.text();
    hasPromptColumn(text) ? importCsv(text) : importDoc(f);   // a plain table: let the writer read it
  }
}

// ---------- documents -> rows (Claude or Muse writes the prompts) ----------
function status(text, undo) {
  const box = $("#ai-status");
  box.hidden = !text;
  box.replaceChildren(...(text ? [h("span", { class: ai.busy ? "pulse" : "" }), h("span", { text })] : []),
    ...(undo ? [h("button", { type: "button", class: "btn ghost sm", text: "Hoàn tác", onclick: undo })] : []));
}

// run jobs `lanes` at a time, hand results over in order as soon as every earlier job is done
async function inOrder(jobs, lanes, onResult) {
  const results = new Array(jobs.length);
  let next = 0, flushed = 0;
  const flush = () => { while (flushed < jobs.length && results[flushed] !== undefined) onResult(results[flushed], flushed++); };
  const worker = async () => {
    while (next < jobs.length) {
      const i = next++;
      try { results[i] = { ok: await jobs[i]() }; } catch (e) { results[i] = { error: e }; }
      flush();
    }
  };
  await Promise.all(Array.from({ length: Math.min(lanes, jobs.length) }, worker));
}

function shape() {
  const last = draft.rows.at(-1);
  return { aspect: last?.aspect || "9:16", duration: last?.duration || 10, brief: $("#ai-brief").value.trim(),
           cast: draft.cast || [] };
}

async function importDoc(file) {
  ai.busy++;
  await loadWriter();                              // a key saved after the page opened counts too
  status(`Đang đọc ${file.name}…`);
  let doc;
  try {
    const res = await fetch(`/api/batches/import?name=${encodeURIComponent(file.name)}`,
      { method: "POST", headers: { "X-Studio": "1" }, body: file });
    doc = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(doc.error || `Lỗi ${res.status}`);
  } catch (e) {
    ai.busy--; status(""); toast(`${file.name}: ${e.message}`, true); return;
  }
  if (doc.images) refreshMedia();
  const size = 12;
  const chunks = [];
  for (let i = 0; i < doc.units.length; i += size) chunks.push(doc.units.slice(i, i + size));
  const at = draft.rows.length;                    // this document's rows stay together, in document order
  let made = 0, done = 0;
  const warnings = [];
  const { aspect, duration, brief, cast } = shape();
  status(`${ai.writer} đang viết prompt cho ${doc.units.length} mục trong ${file.name}…`);
  await inOrder(chunks.map((units) => () => api("/api/batches/ideas", { units, brief, aspect, duration, cast })), ai.lanes,
    (r, i) => {
      done++;
      const rows = r.ok ? r.ok.rows : chunks[i].map((u) => ({ prompt: u.text, media: u.media, aspect, duration, count: 1 }));
      if (r.ok?.warning) warnings.push(r.ok.warning);
      if (r.error) warnings.push(r.error.message);
      draft.rows.splice(at + made, 0, ...rows.map((row) => newRow(row)));
      made += rows.length;
      save(); renderRows();
      status(`${ai.writer} đang viết prompt cho ${file.name}: ${done}/${chunks.length} phần, đã có ${made} video`);
    });
  ai.busy--;
  status(`${file.name}: ${made} video từ ${doc.units.length} mục`
    + (doc.images ? `, ${doc.images} ảnh trong tài liệu đã vào kho và gắn đúng video` : "")
    + (warnings.length ? `. ${warnings[0]}` : ""));
  if (draft.rows.length > MAX_ROWS) toast(`Danh sách có ${draft.rows.length} dòng, một lô chạy tối đa ${MAX_ROWS}. Chia thành nhiều lô.`, true);
}

async function polishRows() {
  if (!draft.rows.length) { toast("Chưa có dòng nào để viết lại", true); return; }
  if (ai.busy) { toast("Đợi AI làm xong việc đang chạy đã", true); return; }
  ai.busy++;
  await loadWriter();
  const btn = $("#rows-polish");
  btn.disabled = true;
  const before = new Map(draft.rows.map((r) => [r.key, r.prompt]));
  const rows = [...draft.rows];
  const size = 10;
  const chunks = [];
  for (let i = 0; i < rows.length; i += size) chunks.push(rows.slice(i, i + size));
  const { aspect, duration, brief, cast } = shape();
  let done = 0, changed = 0, failed = 0;
  status(`${ai.writer} đang viết lại ${rows.length} prompt…`);
  await inOrder(chunks.map((part) => () => api("/api/batches/polish",
    { rows: part.map(({ prompt, media: m }) => ({ prompt, media: m })), brief, aspect, duration, cast })), ai.lanes,
    (r, i) => {
      done++;
      if (r.error) failed += chunks[i].length;
      else chunks[i].forEach((row, k) => {
        const text = r.ok.prompts[k];
        if (text && text !== row.prompt && before.get(row.key) === row.prompt) { row.prompt = text; changed++; }
      });
      save(); renderRows();
      status(`${ai.writer} đang viết lại: ${done}/${chunks.length} phần, đã sửa ${changed} prompt`);
    });
  ai.busy--;
  btn.disabled = false;
  const undo = () => {
    for (const row of draft.rows) if (before.has(row.key)) row.prompt = before.get(row.key);
    save(); renderRows(); status("Đã trả lại prompt cũ");
  };
  status(`Đã viết lại ${changed}/${rows.length} prompt` + (failed ? `, ${failed} dòng lỗi giữ nguyên` : ""), changed ? undo : null);
}

async function loadWriter() {
  try {
    const c = await api("/api/claude");
    ai.writer = c.configured ? "Claude" : "Muse";
    ai.lanes = c.configured ? 3 : 1;               // Claude takes parallel calls; Muse chat is one account
  } catch { /* keep Muse */ }
  $("#ai-writer").textContent = `(${ai.writer} viết)`;
}

// ---------- rows ----------
function rowCard(row, i) {
  const prompt = h("textarea", { class: "row-prompt", rows: 2, maxlength: 4000,
    placeholder: "Mô tả video. Bấm vào tư liệu bên trái để chèn [Ảnh 1], [Video 1]…",
    "aria-label": `Mô tả video ${i + 1}`, text: row.prompt,
    oninput: (e) => { row.prompt = e.target.value; save(); renderSummary(); batchPicker.render(); } });
  const chips = row.media.map((id) => {
    const m = byId.get(id);
    if (!m) return h("span", { class: "chip-media missing", title: "Tư liệu đã bị xoá" }, "?");
    return h("span", { class: "chip-media" },
      h("button", { type: "button", class: "chip-insert", title: `Chèn ${tokenFor(row, id)} vào mô tả`,
        onmousedown: () => { prompt.dataset.caret = document.activeElement === prompt ? "1" : ""; },
        onclick: () => insertAt(prompt, tokenFor(row, id), row) }, thumb(m), h("span", { text: tokenFor(row, id) })),
      h("button", { type: "button", class: "chip-x", "aria-label": `Bỏ ${tokenFor(row, id)}`, text: "×",
        onclick: () => { row.media = row.media.filter((x) => x !== id); save(); renderRows(); } }));
  });
  const sel = (label, value, options, set) => h("select", { class: "row-select", "aria-label": label,
    onchange: (e) => { set(e.target.value); save(); renderSummary(); } },
    options.map(([v, t]) => h("option", { value: v, text: t, selected: String(value) === String(v) })));
  return h("li", { class: "row" },
    h("span", { class: "row-no", text: i + 1 }),
    h("div", { class: "row-media" }, chips,
      row.media.length < MAX_REFS ? h("button", { type: "button", class: "chip-add", "aria-label": "Thêm tư liệu",
        onclick: () => openPicker(row) }, "+", h("span", { text: row.media.length ? "" : "Tư liệu" })) : null),
    h("div", { class: "row-body" }, prompt,
      h("div", { class: "row-opts" },
        sel("Khung hình", row.aspect, ASPECTS, (v) => { row.aspect = v; }),
        sel("Thời lượng", row.duration, [[5, "5 giây"], [8, "8 giây"], [10, "10 giây"]], (v) => { row.duration = Number(v); }),
        draft.chain ? null : sel("Số bản", row.count, [[1, "1 bản"], [2, "2 bản"], [3, "3 bản"], [4, "4 bản"]],
          (v) => { row.count = Number(v); }),
        h("span", { class: "row-spacer" }),
        h("button", { type: "button", class: "btn ghost sm", text: "Nhân đôi", onclick: () => {
          draft.rows.splice(i + 1, 0, newRow({ ...row, media: [...row.media], key: crypto.randomUUID() }));
          save(); renderRows(); } }),
        h("button", { type: "button", class: "btn ghost sm", text: "Xoá", onclick: () => {
          draft.rows.splice(i, 1); save(); renderRows(); } }))));
}

function insertAt(textarea, token, row) {
  const { value } = textarea;
  const typing = document.activeElement === textarea || textarea.dataset.caret;
  const a = typing ? textarea.selectionStart : value.length;      // not placed a caret yet: append
  const b = typing ? textarea.selectionEnd : value.length;
  const pad = a > 0 && !/\s$/.test(value.slice(0, a)) ? " " : "";
  textarea.value = value.slice(0, a) + pad + token + " " + value.slice(b);
  row.prompt = textarea.value;
  save();
  textarea.focus();
  textarea.selectionStart = textarea.selectionEnd = a + pad.length + token.length + 1;
}

function renderRows() {
  const list = $("#rows");
  const focused = document.activeElement?.closest?.("#rows") ? [...list.children].indexOf(document.activeElement.closest(".row")) : -1;
  list.replaceChildren(...draft.rows.map(rowCard));
  if (!draft.rows.length) {
    list.append(h("li", { class: "rows-empty" },
      h("strong", { text: "Chưa có video nào" }),
      h("span", { text: "Thả Word, Excel, PowerPoint, PDF vào kho phía trên, chọn ảnh rồi bấm \"Mỗi tư liệu một video\", hoặc Dán prompt." })));
  }
  if (focused >= 0) list.children[focused]?.querySelector("textarea")?.focus();
  $("#rows-meta").textContent = draft.rows.length ? `${draft.rows.length} dòng` : "";
  renderSummary();
}

function renderSummary() {
  const rows = draft.rows;
  const videos = rows.reduce((n, r) => n + (draft.chain ? 1 : Number(r.count) || 1), 0);
  const seconds = rows.reduce((n, r) => n + (Number(r.duration) || 10), 0);
  const parts = [];
  if (videos) {
    parts.push(`${videos} video, tốn ${videos} lượt`);
    if (draft.join) parts.push(`ghép thành ${draft.chain ? 1 : Math.max(...rows.map((r) => r.count || 1))} video dài khoảng ${fmtTime(seconds)}`);
  }
  $("#run-summary").textContent = parts.join(", ");
  $("#run-batch").disabled = !videos;
  $("#opt-join").checked = draft.join;
  $("#opt-chain").checked = draft.chain;
  $("#opt-chain").disabled = !draft.join;
}

// ---------- picker (media for one row) ----------
function openPicker(row) {
  pickerRow = row;
  renderPicker();
  $("#media-picker").showModal();
}
function renderPicker() {
  const row = pickerRow;
  if (!row) return;
  $("#picker-hint").textContent = media.length
    ? `Đã chọn ${row.media.length}/${MAX_REFS}. Thứ tự chọn là thứ tự [Ảnh 1], [Ảnh 2]…`
    : "Kho tư liệu đang trống. Đóng hộp này và tải tư liệu lên trước.";
  $("#picker-tray").replaceChildren(...media.map((m) => mediaTile(m, row.media.includes(m.id), () => {
    if (row.media.includes(m.id)) row.media = row.media.filter((x) => x !== m.id);
    else if (row.media.length < MAX_REFS) row.media.push(m.id);
    else toast(`Mỗi video tối đa ${MAX_REFS} tư liệu`, true);
    save(); renderPicker();
  })));
}
$("#media-picker").addEventListener("close", () => { pickerRow = null; renderRows(); });

// ---------- CSV import (same columns as the CLI) ----------
const ALIAS = { prompt: "prompt", "noi_dung": "prompt", "nội dung": "prompt", aspect: "aspect", "khung": "aspect",
  "tỉ lệ": "aspect", "ty_le": "aspect", duration: "duration", "thoi_luong": "duration", "giây": "duration",
  images: "images", image: "images", "anh": "images", "ảnh": "images", media: "images", "tu_lieu": "images",
  count: "count", "so_ban": "count", "số bản": "count" };

function parseCsv(text) {
  const sep = [",", ";", "\t"].sort((a, b) => text.split("\n")[0].split(b).length - text.split("\n")[0].split(a).length)[0];
  const rows = [[]];
  let cell = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') quoted = false; else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === sep) { rows.at(-1).push(cell); cell = ""; }
    else if (c === "\n") { rows.at(-1).push(cell.replace(/\r$/, "")); cell = ""; rows.push([]); }
    else cell += c;
  }
  rows.at(-1).push(cell);
  return rows.filter((r) => r.some((v) => v.trim()));
}

function hasPromptColumn(text) {
  const head = parseCsv(text.replace(/^﻿/, ""))[0] || [];
  return head.some((c) => ALIAS[c.trim().toLowerCase()] === "prompt");
}

function importCsv(text) {
  const [head, ...lines] = parseCsv(text.replace(/^﻿/, ""));
  if (!head) { toast("File CSV trống", true); return; }
  const cols = head.map((c) => c.trim().toLowerCase());
  const byName = new Map(media.map((m) => [m.name.toLowerCase(), m.id]));
  let missing = 0;
  const added = lines.map((cells) => {
    const raw = Object.fromEntries(cols.map((c, i) => [c, (cells[i] || "").trim()]));
    const std = Object.fromEntries(Object.entries(raw).map(([k, v]) => [ALIAS[k] || k, v]));
    const fill = (t) => t.replace(/\{([^{}]+)\}/g, (all, k) => raw[k.trim().toLowerCase()] ?? all);
    const ids = (std.images || "").split("|").map((s) => s.trim()).filter(Boolean).map((s) => {
      const id = byId.has(s) ? s : byName.get(s.toLowerCase().replace(/\.[^.]+$/, ""));
      if (!id) missing++;
      return id;
    }).filter(Boolean);
    return newRow({ prompt: fill(std.prompt || ""), media: ids.slice(0, MAX_REFS),
      aspect: ASPECTS.some(([a]) => a === std.aspect) ? std.aspect : "9:16",
      duration: [5, 8, 10].includes(Number(std.duration)) ? Number(std.duration) : 10,
      count: Math.min(4, Math.max(1, Number(std.count) || 1)) });
  }).filter((r) => r.prompt);
  draft.rows.push(...added);
  save(); renderRows();
  toast(`Đã nhập ${added.length} dòng từ CSV` + (missing ? `. ${missing} tên tư liệu không có trong kho, hãy tải lên trước.` : ""), missing > 0);
}

// ---------- run ----------
async function run() {
  const err = $("#build-error");
  err.hidden = true;
  const name = slug(draft.name || $("#batch-name").value) || `lo-${new Date().toISOString().slice(5, 16).replace(/[-T:]/g, "")}`;
  const empty = draft.rows.findIndex((r) => !r.prompt.trim());
  if (empty >= 0) { err.textContent = `Dòng ${empty + 1} chưa có mô tả`; err.hidden = false; return; }
  const btn = $("#run-batch");
  btn.disabled = true;
  try {
    const res = await api("/api/batches/build", { name, join: draft.join, chain: draft.chain, cast: draft.cast,
      rows: draft.rows.map(({ prompt, media: m, aspect, duration, count }) => ({ prompt, media: m, aspect, duration, count })) });
    toast(res.new || res.changed ? `Lô ${res.name}: dựng ${res.new + res.changed} video, giữ ${res.kept} video đã xong`
      : `Lô ${res.name}: không có gì thay đổi`);
    draft.name = res.name; $("#batch-name").value = res.name; save();
    onOpenBatch(res.name);
  } catch (e) { err.textContent = e.message; err.hidden = false; }
  finally { btn.disabled = !draft.rows.length; }
}

// Reopen a finished batch in the editor: only rows that change get rendered again.
export function loadDraft(name, saved) {
  draft.rows = (saved.rows || []).map((r) => newRow(r));
  draft.join = !!saved.join; draft.chain = !!saved.chain; draft.name = name;
  draft.cast = Array.isArray(saved.cast) ? saved.cast : [];
  batchCast.clear(); draft.cast.forEach((id) => batchCast.add(id)); batchPicker.render();
  $("#batch-name").value = name;
  save(); renderRows();
  $("#rows").scrollIntoView({ behavior: "smooth", block: "start" });
  toast(`Đã mở lại lô ${name}. Sửa rồi bấm Chạy lô: chỉ dòng đã sửa được dựng lại.`);
}

// characters for rows that name nobody (rows naming a character use just that one)
const batchCast = new Set(draft.cast);
const batchPicker = castPicker($("#batch-cast"), batchCast, {
  text: () => draft.rows.map((r) => r.prompt).join(" | "),
  onChange: () => { draft.cast = [...batchCast]; save(); } });
export function reloadBatchCast() { return batchPicker.reload(); }

export function initBatch(openBatch) {
  onOpenBatch = openBatch;
  const tray = $("#tray");
  ["dragenter", "dragover"].forEach((ev) => tray.addEventListener(ev, (e) => { e.preventDefault(); tray.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => tray.addEventListener(ev, () => tray.classList.remove("over")));
  tray.addEventListener("drop", (e) => { e.preventDefault(); if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files); });
  $("#media-input").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  $("#csv-input").addEventListener("change", async (e) => { if (e.target.files[0]) importCsv(await e.target.files[0].text()); e.target.value = ""; });
  $("#doc-input").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  $("#rows-polish").addEventListener("click", polishRows);
  loadWriter();

  $("#rows-from-media").addEventListener("click", () => {
    const pool = selected.size ? media.filter((m) => selected.has(m.id)) : media;
    const ids = [...pool].sort((a, b) => a.created - b.created).map((m) => m.id);   // upload order
    if (!ids.length) { toast("Tải tư liệu lên trước", true); return; }
    const tpl = $("#tray-template").value.trim();
    for (const id of ids) {
      const m = byId.get(id);
      const prompt = tpl ? tpl.replaceAll("{ten}", m.name) : DEFAULT_PROMPT[m.kind];
      draft.rows.push(newRow({ prompt, media: [id] }));
    }
    selected.clear(); save(); renderTray(); renderRows();
    toast(`Đã thêm ${ids.length} dòng. Sửa mô tả từng dòng nếu cần rồi bấm Chạy lô.`);
  });
  $("#attach-all").addEventListener("click", () => {
    if (!draft.rows.length) { toast("Chưa có dòng nào để gắn", true); return; }
    let full = 0;
    for (const row of draft.rows) for (const id of selected) {
      if (row.media.includes(id)) continue;
      if (row.media.length >= MAX_REFS) { full++; continue; }
      row.media.push(id);
    }
    save(); renderRows();
    toast(full ? `Đã gắn, ${full} chỗ bỏ qua vì dòng đã đủ ${MAX_REFS} tư liệu` : `Đã gắn ${selected.size} tư liệu vào mọi dòng`, full > 0);
  });
  $("#tray-clear").addEventListener("click", () => { selected.clear(); renderTray(); });
  $("#tray-delete").addEventListener("click", async () => {
    const used = draft.rows.filter((r) => r.media.some((id) => selected.has(id))).length;
    if (!confirm(`Xoá ${selected.size} tư liệu khỏi kho?` + (used ? ` ${used} dòng đang dùng chúng sẽ mất tư liệu này.` : ""))) return;
    try {
      const res = await api("/api/media/delete", { ids: [...selected] });
      for (const row of draft.rows) row.media = row.media.filter((id) => !selected.has(id));
      selected.clear(); save();
      toast(`Đã xoá ${res.deleted} tư liệu`);
      refreshMedia();
    } catch (e) { toast(e.message, true); }
  });

  $("#row-add").addEventListener("click", () => {
    const last = draft.rows.at(-1);
    draft.rows.push(newRow(last ? { aspect: last.aspect, duration: last.duration } : {}));
    save(); renderRows();
    $("#rows").lastElementChild?.querySelector("textarea")?.focus();
  });
  $("#paste-open").addEventListener("click", (e) => {
    const box = $("#paste-box");
    box.hidden = !box.hidden;
    e.currentTarget.setAttribute("aria-expanded", String(!box.hidden));
    if (!box.hidden) $("#paste-lines").focus();
  });
  $("#paste-add").addEventListener("click", () => {
    const lines = $("#paste-lines").value.split("\n").map((l) => l.trim()).filter(Boolean);
    if (!lines.length) { $("#paste-lines").focus(); return; }
    draft.rows.push(...lines.map((prompt) => newRow({ prompt })));
    $("#paste-lines").value = ""; $("#paste-box").hidden = true;
    save(); renderRows();
    toast(`Đã thêm ${lines.length} dòng`);
  });
  $("#rows-clear").addEventListener("click", () => {
    if (draft.rows.length && !confirm(`Xoá cả ${draft.rows.length} dòng khỏi danh sách? Tư liệu trong kho vẫn giữ.`)) return;
    draft.rows = []; draft.name = ""; $("#batch-name").value = ""; save(); renderRows();
  });

  $("#batch-name").value = draft.name;
  $("#batch-name").addEventListener("input", (e) => { draft.name = e.target.value; save(); });
  $("#opt-join").addEventListener("change", (e) => { draft.join = e.target.checked; if (!draft.join) draft.chain = false; save(); renderRows(); });
  $("#opt-chain").addEventListener("change", (e) => { draft.chain = e.target.checked; save(); renderRows(); });
  $("#run-batch").addEventListener("click", run);
  renderRows();
}
