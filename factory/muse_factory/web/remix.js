// Tạo video > "Dựng từ video có sẵn": the user's video stays the backbone (and keeps its sound);
// illustration shots made by Muse or taken from the user's own material are laid over it or inserted.
import { $, h, api, toast, readImage, takeFiles } from "./core.js";

const BUSY = new Set(["analysing", "planning", "rendering", "assembling"]);
const STATUS = { analysing: "Đang đọc video", ready: "Sẵn sàng lên kế hoạch", planning: "AI đang lên kế hoạch",
                 planned: "Đã có kế hoạch", rendering: "Đang dựng cảnh chèn", assembling: "Đang ghép",
                 done: "Đã xong", failed: "Có lỗi" };
const ITEM_STATUS = { draft: "Chưa dựng", queued: "Chờ lượt", working: "Muse đang dựng", done: "Đã dựng",
                      failed: "Lỗi", ready: "Tư liệu của bạn" };
const ASPECTS = [["goc", "Giữ nguyên"], ["9:16", "Dọc"], ["16:9", "Ngang"], ["1:1", "Vuông"]];
const DENSITY = [["it", "Ít"], ["vua", "Vừa"], ["nhieu", "Nhiều"]];
const icon = (d) => {
  const el = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  el.setAttribute("viewBox", "0 0 24 24");
  el.setAttribute("aria-hidden", "true");
  el.innerHTML = d;
  return el;
};
const UP = '<path d="M12 16V5M7 10l5-5 5 5M5 19h14"/>';
const clock = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`;
const kids = (...xs) => xs.flat().filter(Boolean);

let root;
let list = [];
let proj = null;          // open project (server view)
let items = [];           // local edit list (truth while editing)
let dirty = false;
let saveTimer = 0;
let saving = null;
let showFinal = false;
let uploading = null;     // {name, pct}

// ---------------- data ----------------
async function loadList() {
  try { list = (await api("/api/remix")).items; } catch (e) { toast(e.message, true); }
}

async function open(id) {
  try {
    proj = await api(`/api/remix/${id}`);
    items = proj.items.map((i) => ({ ...i }));
    dirty = false;
    showFinal = !!proj.final_url;
    sessionStorage.setItem("remix-open", id);
    render();
  } catch (e) { sessionStorage.removeItem("remix-open"); toast(e.message, true); }
}

function close() {
  proj = null;
  items = [];
  sessionStorage.removeItem("remix-open");
  loadList().then(render);
}

function brief() {
  return { script: $("#rx-script")?.value ?? proj.script, aspect: proj.aspect, density: proj.density,
           refs: proj.refs.map(({ tag, id, name }) => ({ tag, id, name })) };
}
const plain = () => items.map(({ key, kind, mode, at, seconds, title, prompt, asset, refs }) =>
  ({ key, kind, mode, at, seconds, title, prompt, asset, refs }));

function touch(structural = false) {
  dirty = true;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => save(), 900);
  if (structural) renderItems();
  renderTimeline();
  renderRunbar();
}

function adopt(view, force = false) {
  const editing = root.querySelector(".rx-items")?.contains(document.activeElement);
  const old = proj;
  proj = view;
  if (force || (!dirty && !editing)) items = view.items.map((i) => ({ ...i }));
  else {
    const by = new Map(view.items.map((i) => [i.key, i]));
    for (const it of items) {
      const s = by.get(it.key);
      if (s) Object.assign(it, { status: s.status, url: s.url, error: s.error });
    }
  }
  if (!old || old.status !== view.status || old.final_url !== view.final_url || force
      || (old.refs.length !== view.refs.length) || old.preview_url !== view.preview_url) {
    if (view.final_url && old?.final_url !== view.final_url) showFinal = true;
    render();
  } else { renderHead(); renderItems(); renderTimeline(); renderRunbar(); }
}

async function save(extra = {}, verb = "save") {
  clearTimeout(saveTimer);
  if (!proj) return null;
  if (saving) await saving.catch(() => {});
  const sent = JSON.stringify(plain());
  saving = api(`/api/remix/${proj.id}/${verb}`, { ...brief(), items: plain(), ...extra });
  try {
    const view = await saving;
    const unchanged = JSON.stringify(plain()) === sent;
    if (unchanged) dirty = false;
    adopt(view, verb !== "save" && unchanged);
    return view;
  } catch (e) { toast(e.message, true); return null; }
  finally { saving = null; }
}

// ---------------- uploads ----------------
function send(url, body, onPct) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("X-Studio", "1");
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onPct(Math.round((e.loaded / e.total) * 100)); };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch { /* non-JSON error page */ }
      xhr.status === 200 ? resolve(data) : reject(new Error(data.error || `Lỗi ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("Mất kết nối tới studio"));
    xhr.send(body);
  });
}

async function uploadSource(file) {
  if (!file || uploading) return;
  if (!file.type.startsWith("video/") && !/\.(mp4|mov|webm|m4v|mkv|avi)$/i.test(file.name)) {
    toast("Hãy chọn một file video (MP4, MOV, WEBM, MKV).", true);
    return;
  }
  uploading = { name: file.name, pct: 0 };
  render();
  try {
    const view = await send(`/api/remix?name=${encodeURIComponent(file.name)}`, file, (pct) => {
      uploading.pct = pct;
      const bar = root.querySelector(".rx-drop .rx-bar i");
      if (bar) bar.style.width = `${pct}%`;
      const label = root.querySelector(".rx-drop .rx-pct");
      if (label) label.textContent = pct < 100 ? `Đang tải lên ${pct}%` : "Đang đọc video…";
    });
    uploading = null;
    await open(view.id);
  } catch (e) { uploading = null; toast(e.message, true); render(); }
}

async function uploadAssets(files) {
  for (const file of files) {
    if (!/^(image|video)\//.test(file.type) && !/\.(mkv|mov|avi)$/i.test(file.name)) {
      toast(`${file.name}: chỉ nhận ảnh hoặc video`, true);
      continue;
    }
    const tile = h("div", { class: "rx-ref uploading" }, h("div", { class: "rx-ref-thumb" }, h("span", { class: "rx-bar" }, h("i"))),
      h("span", { class: "rx-ref-name", text: file.name }));
    root.querySelector(".rx-refs")?.prepend(tile);
    try {
      let body = file;
      let name = file.name;
      if (file.type.startsWith("image/") && (file.size > 15 * 1024 * 1024 || !/jpe?g|png|webp/.test(file.type))) {
        body = await (await fetch(await readImage(file, 2400))).blob();
        name = name.replace(/\.[^.]+$/, "") + ".jpg";
      }
      const item = await send(`/api/media?name=${encodeURIComponent(name)}`, body,
        (pct) => { tile.querySelector("i").style.width = `${pct}%`; });
      if (!proj.refs.some((r) => r.id === item.id)) proj.refs.push({ tag: "", id: item.id, name: item.name || "" });
    } catch (e) { toast(`${file.name}: ${e.message}`, true); }
    tile.remove();
  }
  await save();
  renderBrief();
  renderItems();
}

// ---------------- render: landing ----------------
function renderLanding() {
  const drop = h("label", { class: "rx-drop" + (uploading ? " busy" : "") },
    h("input", { type: "file", accept: "video/*,.mkv,.mov,.avi", hidden: true, disabled: !!uploading,
      onchange: (e) => { uploadSource(e.target.files[0]); e.target.value = ""; } }),
    icon(UP),
    uploading
      ? kids(h("strong", { text: uploading.name }), h("span", { class: "rx-pct", text: `Đang tải lên ${uploading.pct}%` }),
          h("span", { class: "rx-bar" }, h("i", { style: `width:${uploading.pct}%` })))
      : kids(h("strong", { text: "Kéo video gốc vào đây, hoặc bấm để chọn" }),
          h("span", { text: "Video bạn đã quay sẵn: bài nói, review, vlog… tối đa 30 phút. Tiếng gốc được giữ nguyên." })));
  takeFiles(drop, (files) => uploadSource(files[0]), { scope: root, accept: "video/" });
  const how = h("ol", { class: "rx-how" },
    ...[["Tải video gốc", "Studio đọc video, tìm chỗ ngắt cảnh và quãng nghỉ giữa các câu."],
        ["AI lên kế hoạch", "Dán kịch bản hoặc ý muốn, thêm ảnh và clip của bạn. AI chọn chỗ chèn cảnh minh hoạ."],
        ["Dựng và ghép", "Muse dựng cảnh còn thiếu, Studio ghép lại. Người nói, giọng nói và lời thoại vẫn là bản gốc."]]
      .map(([t, d]) => h("li", {}, h("strong", { text: t }), h("span", { text: d }))));
  const recent = list.length ? h("div", { class: "rx-recent" },
    h("h2", { class: "subtitle", text: "Dự án gần đây" }),
    h("div", { class: "rx-cards" }, ...list.map((p) => h("button", { type: "button", class: "rx-card", onclick: () => open(p.id) },
      p.cover ? h("img", { src: p.cover, alt: "", loading: "lazy" }) : h("span", { class: "rx-card-blank" }),
      h("span", { class: "rx-card-text" }, h("strong", { text: p.title }),
        h("small", { text: `${clock(p.seconds)} · ${STATUS[p.status] || ""}` })))))) : null;
  root.replaceChildren(...kids(drop, how, recent));
}

// ---------------- render: project ----------------
function render() {
  if (!root) return;
  if (!proj) return renderLanding();
  root.replaceChildren(
    h("header", { class: "rx-head" }),
    h("div", { class: "rx-main" },
      h("div", { class: "rx-stage" }),
      h("aside", { class: "rx-brief" })),
    h("section", { class: "rx-list", "aria-label": "Cảnh chèn" },
      h("div", { class: "rx-list-head" }),
      h("ol", { class: "rx-items" })),
    h("div", { class: "rx-runbar" }));
  renderHead(); renderStage(); renderBrief(); renderItems(); renderRunbar();
}

function renderHead() {
  const head = root.querySelector(".rx-head");
  if (!head) return;
  if (head.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;
  head.replaceChildren(
    h("button", { type: "button", class: "btn ghost", onclick: close, text: "‹ Video khác" }),
    h("input", { class: "rx-title", value: proj.title, maxlength: "80", "aria-label": "Tên dự án",
      onchange: (e) => save({ title: e.target.value }) }),
    h("span", { class: `rx-pill ${proj.status}`, text: (BUSY.has(proj.status) && proj.step) || STATUS[proj.status] || "" }),
    h("button", { type: "button", class: "btn ghost danger", text: "Xoá", onclick: async () => {
      if (!confirm(`Xoá dự án "${proj.title}" cùng video gốc và bản đã ghép?`)) return;
      try { await api(`/api/remix/${proj.id}/delete`, {}); close(); } catch (e) { toast(e.message, true); }
    } }));
}

function player() { return root.querySelector(".rx-video"); }
function seek(t) {
  const v = player();
  if (!v) return;
  if (showFinal) { showFinal = false; renderStage(); }
  const el = player();
  el.currentTime = Math.max(0, t);
  el.play().catch(() => {});
}

function renderStage() {
  const stage = root.querySelector(".rx-stage");
  if (!stage) return;
  const src = showFinal && proj.final_url ? proj.final_url : proj.preview_url;
  const ratio = `${proj.source.width} / ${proj.source.height}`;
  stage.replaceChildren(...kids(
    proj.final_url ? h("div", { class: "seg rx-which", role: "radiogroup", "aria-label": "Bản đang xem" },
      h("button", { type: "button", role: "radio", "aria-checked": !showFinal, text: "Bản gốc",
        onclick: () => { showFinal = false; renderStage(); } }),
      h("button", { type: "button", role: "radio", "aria-checked": showFinal, text: "Bản hoàn chỉnh",
        onclick: () => { showFinal = true; renderStage(); } })) : null,
    h("div", { class: "rx-screen", style: `aspect-ratio:${showFinal ? `${proj.out.width} / ${proj.out.height}` : ratio}` },
      src ? h("video", { class: "rx-video", src, controls: true, playsinline: true, preload: "metadata",
        ontimeupdate: movePlayhead })
        : h("div", { class: "rx-wait" }, h("span", { class: "pulse" }), proj.step || "Đang đọc video…")),
    showFinal && proj.final_url
      ? h("div", { class: "rx-final-actions" },
          h("a", { class: "btn primary", href: proj.final_url, download: `${proj.title || "video"}.mp4`, text: "Tải video về" }),
          proj.note ? h("span", { class: "rx-note", text: proj.note }) : null)
      : null,
    h("div", { class: "rx-timeline", role: "group", "aria-label": "Dòng thời gian video gốc" })));
  renderTimeline();
}

function movePlayhead() {
  const head = root.querySelector(".rx-playhead");
  const v = player();
  if (head && v && !showFinal) head.style.left = `${(v.currentTime / proj.source.seconds) * 100}%`;
}

function renderTimeline() {
  const bar = root.querySelector(".rx-timeline");
  if (!bar) return;
  const total = proj.source.seconds;
  const pct = (t) => `${Math.max(0, Math.min(100, (t / total) * 100))}%`;
  const strip = h("div", { class: "rx-strip", onclick: (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    seek(((e.clientX - r.left) / r.width) * total);
  } }, ...proj.frames.map((f) => h("img", { src: f.url, alt: "", loading: "lazy", draggable: "false" })));
  const marks = items.map((it, n) => h("button", {
    type: "button", class: `rx-mark ${it.mode} ${it.kind} ${it.status || ""}`,
    style: it.mode === "cover" ? `left:${pct(it.at)};width:calc(${pct(it.seconds)} - 1px)` : `left:${pct(it.at)}`,
    title: `${n + 1}. ${it.title || ""} (${clock(it.at)})`, "aria-label": `Cảnh chèn ${n + 1} tại ${clock(it.at)}`,
    onclick: (e) => { e.stopPropagation(); seek(it.at - 0.5); root.querySelector(`[data-key="${it.key}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" }); },
  }, h("span", { text: String(n + 1) })));
  bar.replaceChildren(
    h("div", { class: "rx-track" }, strip, ...marks, h("i", { class: "rx-playhead" })),
    h("div", { class: "rx-scale" }, h("span", { text: "0:00" }), h("span", { class: "rx-legend" },
      h("i", { class: "cover" }), "Phủ hình, giữ tiếng gốc", h("i", { class: "insert" }), "Chèn thêm"),
      h("span", { text: clock(total) })));
}

function renderBrief() {
  const box = root.querySelector(".rx-brief");
  if (!box) return;
  const keep = $("#rx-script")?.value;
  const seg = (options, value, set, label) => h("div", { class: "seg", role: "radiogroup", "aria-label": label },
    ...options.map(([k, text]) => h("button", { type: "button", role: "radio", "aria-checked": k === value, text,
      onclick: () => { set(k); renderBrief(); save(); } })));
  const refs = h("div", { class: "rx-refs" },
    ...proj.refs.map((r) => h("div", { class: "rx-ref" + (r.missing ? " missing" : "") },
      h("div", { class: "rx-ref-thumb" },
        r.thumb ? h("img", { src: r.thumb, alt: "" }) : null,
        h("span", { class: "rx-tag", text: r.tag }),
        r.kind === "video" ? h("span", { class: "rx-dur", text: `${Math.round(r.seconds || 0)}s` }) : null,
        h("button", { type: "button", class: "rx-x", "aria-label": `Bỏ ${r.tag}`, text: "×", onclick: () => {
          proj.refs = proj.refs.filter((x) => x !== r);
          save().then(() => { renderBrief(); renderItems(); });
        } })),
      h("input", { class: "rx-ref-name", value: r.name || "", maxlength: "60", placeholder: "Tên", "aria-label": `Tên ${r.tag}`,
        onchange: (e) => { r.name = e.target.value; save(); } }))),
    h("label", { class: "rx-add" },
      h("input", { type: "file", accept: "image/*,video/*,.mkv", multiple: true, hidden: true,
        onchange: (e) => { uploadAssets([...e.target.files]); e.target.value = ""; } }),
      icon('<path d="M12 5v14M5 12h14"/>'), h("span", { text: "Ảnh, clip" })));
  const ready = proj.status !== "analysing";
  box.replaceChildren(
    h("label", { class: "rx-field" }, h("span", { text: "Kịch bản hoặc điều bạn muốn" }),
      h("textarea", { id: "rx-script", rows: "7", maxlength: "8000", value: keep ?? proj.script,
        placeholder: "Dán lời nói trong video để AI đặt cảnh minh hoạ đúng câu. Hoặc viết yêu cầu: \"Chèn cảnh cận sản phẩm khi nhắc tới giá, thêm cảnh mở đầu quán cà phê buổi sáng.\"",
        onchange: () => save() })),
    h("div", { class: "rx-field" }, h("span", { text: "Tư liệu của bạn" }),
      h("small", { text: "Ảnh sản phẩm, clip quay thêm, ảnh nhân vật. AI dùng trực tiếp hoặc lấy làm mẫu để dựng cho giống." }),
      refs),
    h("div", { class: "rx-opt" }, h("span", { text: "Khung hình" }), seg(ASPECTS, proj.aspect, (k) => { proj.aspect = k; }, "Khung hình")),
    h("div", { class: "rx-opt" }, h("span", { text: "Cảnh minh hoạ" }), seg(DENSITY, proj.density, (k) => { proj.density = k; }, "Mật độ cảnh minh hoạ")),
    h("button", { type: "button", class: "btn rx-plan" + (items.length ? "" : " primary"), disabled: !ready || BUSY.has(proj.status),
      onclick: async () => {
        if (items.length && !confirm("AI lên lại toàn bộ kế hoạch. Các cảnh chèn hiện tại sẽ được thay. Tiếp tục?")) return;
        await save({}, "plan");
      } },
      icon('<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>'),
      h("span", { text: items.length ? "AI lên lại kế hoạch" : "AI lên kế hoạch chèn cảnh" })),
    h("p", { class: "rx-writer", text: proj.writer === "claude"
      ? "Claude xem các khung hình của video rồi chọn chỗ chèn."
      : "Muse lên kế hoạch. Thêm key Claude ở Tài khoản để chọn chỗ chèn chuẩn hơn." }));
  takeFiles(box.querySelector(".rx-refs"), uploadAssets, { scope: root, accept: "" });
}

function itemRow(it, n) {
  const refs = proj.refs;
  const num = (value, set, label, step, max) => h("label", { class: "rx-num" }, h("span", { text: label }),
    h("input", { type: "number", min: "0", max: String(max), step, value: String(+value.toFixed(2)),
      onchange: (e) => { set(Math.max(0, Number(e.target.value) || 0)); touch(); } }));
  const select = (options, value, set, label) => h("select", { class: "rx-select", "aria-label": label,
    onchange: (e) => { set(e.target.value); touch(true); } },
    ...options.map(([k, text]) => h("option", { value: k, selected: k === value, text })));
  const thumbRef = refs.find((r) => r.tag === it.asset);
  const media = it.kind === "ai"
    ? (it.url ? h("video", { src: `${it.url}#t=0.5`, muted: true, loop: true, playsinline: true, preload: "metadata",
        onmouseenter: (e) => e.target.play().catch(() => {}), onmouseleave: (e) => e.target.pause() })
      : h("span", { class: "rx-state" }, it.status === "working" || it.status === "queued" ? h("span", { class: "pulse" }) : null,
          ITEM_STATUS[it.status] || "Chưa dựng"))
    : (thumbRef?.thumb ? h("img", { src: thumbRef.thumb, alt: "" }) : h("span", { class: "rx-state", text: "Chọn tư liệu" }));
  const body = it.kind === "ai"
    ? kids(h("textarea", { class: "rx-prompt", rows: "3", maxlength: "1500", value: it.prompt, "aria-label": "Mô tả cảnh minh hoạ",
        placeholder: "Mô tả cảnh minh hoạ: chủ thể, hành động, bối cảnh, chuyển động máy.",
        oninput: (e) => { it.prompt = e.target.value; touch(); } }),
        refs.length ? h("div", { class: "rx-chips" }, h("span", { text: "Làm giống:" }), ...refs.map((r) => h("button", {
          type: "button", class: "rx-chip", "aria-pressed": it.refs.includes(r.tag), title: r.name || r.tag,
          onclick: () => { it.refs = it.refs.includes(r.tag) ? it.refs.filter((t) => t !== r.tag) : [...it.refs, r.tag]; touch(true); },
        }, r.thumb ? h("img", { src: r.thumb, alt: "" }) : null, h("span", { text: r.tag })))) : null)
    : [select([["", "Chọn tư liệu…"], ...refs.map((r) => [r.tag, `${r.tag} ${r.name || ""}`.trim()])], it.asset,
        (v) => { it.asset = v; }, "Tư liệu dùng cho cảnh này")];
  return h("li", { class: `rx-item ${it.status || ""}`, "data-key": it.key },
    h("div", { class: "rx-item-media" }, media, h("span", { class: "rx-item-n", text: String(n + 1) })),
    h("div", { class: "rx-item-body" },
      h("div", { class: "rx-item-top" },
        h("input", { class: "rx-item-title", value: it.title || "", maxlength: "60", "aria-label": "Tên cảnh",
          oninput: (e) => { it.title = e.target.value; touch(); } }),
        select([["cover", "Phủ hình, giữ tiếng gốc"], ["insert", "Chèn thêm vào giữa"]], it.mode, (v) => { it.mode = v; }, "Cách chèn"),
        select([["ai", "AI dựng"], ["asset", "Dùng tư liệu"]], it.kind, (v) => {
          it.kind = v;
          if (v === "asset" && !it.asset) it.asset = refs[0]?.tag || "";
        }, "Nguồn hình")),
      ...body,
      it.error ? h("p", { class: "rx-item-error", text: it.error }) : null,
      h("div", { class: "rx-item-foot" },
        num(it.at, (v) => { it.at = Math.min(v, proj.source.seconds); }, "Tại giây", "0.1", proj.source.seconds),
        num(it.seconds, (v) => { it.seconds = Math.max(1, Math.min(it.kind === "ai" ? 10 : 20, v)); }, "Dài (giây)", "0.5", 20),
        h("button", { type: "button", class: "btn sm ghost", text: "Lấy vị trí đang xem",
          onclick: () => { const v = player(); if (v && !showFinal) { it.at = +v.currentTime.toFixed(2); touch(true); } else toast("Mở Bản gốc và dừng ở chỗ muốn chèn."); } }),
        h("button", { type: "button", class: "btn sm ghost", text: "Xem chỗ này", onclick: () => seek(it.at - 1) }),
        it.kind === "ai" && (it.url || it.status === "failed") ? h("button", { type: "button", class: "btn sm ghost",
          disabled: BUSY.has(proj.status), text: it.status === "failed" ? "Thử lại" : "Dựng lại",
          onclick: () => save({ redo: [it.key] }, "render") }) : null,
        h("button", { type: "button", class: "btn sm ghost danger", text: "Bỏ",
          onclick: () => { items = items.filter((x) => x !== it); touch(true); } }))));
}

function renderItems() {
  const ol = root.querySelector(".rx-items");
  if (!ol) return;
  const headEl = root.querySelector(".rx-list-head");
  headEl.replaceChildren(
    h("h2", { class: "subtitle", text: items.length ? `Cảnh chèn (${items.length})` : "Cảnh chèn" }),
    h("button", { type: "button", class: "btn", disabled: proj.status === "analysing", text: "Thêm cảnh tại vị trí đang xem",
      onclick: () => {
        const v = player();
        const at = v && !showFinal ? +v.currentTime.toFixed(2) : 0;
        items.push({ key: `new-${Date.now()}`, kind: "ai", mode: "cover", at, seconds: 4, title: "", prompt: "", asset: "", refs: [], status: "draft" });
        items.sort((a, b) => a.at - b.at);
        dirty = true;
        renderItems(); renderTimeline(); renderRunbar();
        root.querySelector(".rx-item:last-child .rx-prompt")?.focus();
      } }));
  if (ol.contains(document.activeElement) && ["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)) {
    for (const it of items) {                         // typing: only refresh what the server changed
      const li = ol.querySelector(`[data-key="${it.key}"]`);
      if (li) li.className = `rx-item ${it.status || ""}`;
    }
    return;
  }
  if (!items.length) {
    ol.replaceChildren(h("li", { class: "rx-empty" },
      h("strong", { text: proj.status === "planning" ? "AI đang xem video và chọn chỗ chèn…" : "Chưa có cảnh chèn" }),
      h("span", { text: "Bấm \"AI lên kế hoạch chèn cảnh\", hoặc dừng video ở chỗ muốn chèn rồi bấm Thêm cảnh." })));
    return;
  }
  ol.replaceChildren(...items.map(itemRow));
}

function renderRunbar() {
  const bar = root.querySelector(".rx-runbar");
  if (!bar) return;
  const ai = items.filter((i) => i.kind === "ai");
  const todo = ai.filter((i) => i.status !== "done").length;
  const extra = items.filter((i) => i.mode === "insert").reduce((s, i) => s + i.seconds, 0);
  const busy = BUSY.has(proj.status);
  const done = ai.filter((i) => i.status === "done").length;
  bar.replaceChildren(...kids(
    h("div", { class: "rx-sum" },
      h("strong", { text: busy ? (proj.step || STATUS[proj.status]) : `${items.length} cảnh chèn: ${ai.length} AI dựng, ${items.length - ai.length} tư liệu` }),
      h("span", { text: busy && proj.status === "rendering" ? `Đã dựng ${done}/${ai.length} cảnh. Xong sẽ tự ghép.`
        : `Video ra ${proj.out.width}×${proj.out.height}, dài ${clock(proj.source.seconds + extra)}. Tiếng gốc giữ nguyên.` })),
    proj.status === "failed" && proj.error ? h("span", { class: "rx-err", text: proj.error }) : null,
    h("button", { type: "button", class: "btn primary", disabled: busy || !items.length,
      onclick: () => save({}, "render"),
      text: busy ? "Đang làm…" : proj.status === "failed" ? "Thử lại" : proj.final_url ? "Dựng lại bản hoàn chỉnh"
        : todo ? `Dựng ${todo} cảnh và ghép video` : "Ghép video hoàn chỉnh" })));
}

// ---------------- entry ----------------
async function poll() {
  if (!root || root.hidden || document.hidden || !proj || saving) return;
  if (!BUSY.has(proj.status) && !proj.running) return;
  try { adopt(await api(`/api/remix/${proj.id}`)); } catch { /* next tick */ }
}

export function initRemix() {
  root = $("#remix");
  const view = $("#view-tao");
  const modes = $("#tao-mode");
  if (!root || !modes) return;
  const set = async (mode) => {
    const on = mode === "remix";
    modes.querySelectorAll("[data-mode]").forEach((b) => b.setAttribute("aria-checked", b.dataset.mode === mode));
    view.classList.toggle("remix-mode", on);
    root.hidden = !on;
    sessionStorage.setItem("tao-mode", mode);
    if (!on) { root.querySelectorAll("video").forEach((v) => v.pause()); return; }
    const last = sessionStorage.getItem("remix-open");
    if (proj) render();
    else if (last) await open(last);
    if (!proj) { await loadList(); render(); }
  };
  modes.addEventListener("click", (e) => { const b = e.target.closest("[data-mode]"); if (b) set(b.dataset.mode); });
  if (sessionStorage.getItem("tao-mode") === "remix") set("remix");
  setInterval(poll, 3000);
}
