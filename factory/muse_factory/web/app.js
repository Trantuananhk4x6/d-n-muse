// Vector AI front end. No framework: small render helpers + polling.
import { $, QUICK, titles, h, api, toast, clock, batchLabel, renderOnce, videoEl, videoTile,
         workingTile, failedTile, shortError, openPlayer, readImage, automated, faceBadge,
         redoClip, postRaw } from "./core.js";
import { refreshFilms, refreshCharacters } from "./films.js";
import { refreshSamples } from "./samples.js";
import { initBatch, loadDraft, refreshMedia, reloadBatchCast } from "./batch.js";
import { refreshCampaigns } from "./campaign.js";
import { initRemix } from "./remix.js";
import { refreshMusic, reloadMusicCast } from "./music.js";
import { refreshQueue, queueBadge } from "./queue.js";
import { initAccountsExtra, refreshBrain } from "./brain.js";

const VIEWS = ["tao", "phim", "nhan-vat", "kho-mau", "loat", "nhac", "quang-cao", "hang-doi", "thu-vien", "tai-khoan"];

const state = {
  view: "tao",
  overview: null,
  aspect: "9:16",
  duration: 10,
  count: 1,
  refs: [],            // image data URLs
  media: [],           // uploaded videos/audio: {id, kind, name, thumb_url} (busy while uploading)
  docs: [],            // documents: {name, text, chars} (busy while reading)
  cast: [],            // characters picked from Nhân vật: {id, name, description, face, voice}
  libFilter: "all",
  openBatch: null,
};

// ---------- router ----------
function show(route) {
  const [view, arg] = route.split("/");
  state.view = VIEWS.includes(view) ? view : "tao";
  state.arg = arg || null;
  document.querySelectorAll("dialog[open]").forEach((d) => d.close());
  for (const v of VIEWS) $(`#view-${v}`).hidden = v !== state.view;
  if (state.view === "loat") {
    reloadBatchCast();
    const open = sessionStorage.getItem("open-batch");    // "Xem từng cảnh" from Nhạc & Giọng
    if (open) { sessionStorage.removeItem("open-batch"); state.openBatch = open; }
  }
  if (state.view === "nhac") reloadMusicCast();
  document.querySelectorAll(".nav a").forEach((a) => {
    if (a.dataset.view === state.view) {
      a.setAttribute("aria-current", "page");
      if (matchMedia("(max-width: 820px)").matches) a.scrollIntoView({ inline: "nearest", block: "nearest" });   // phone bar scrolls sideways
    }
    else a.removeAttribute("aria-current");
  });
  refreshView();
}
window.addEventListener("hashchange", () => show(location.hash.slice(1)));

// ---------- overview + health ----------
async function refreshOverview() {
  try {
    state.overview = await api("/api/overview");
    Object.assign(titles, state.overview.titles || {});
    queueBadge(state.overview);
  } catch (e) {
    state.overview = { server: { ok: false, error: e.message }, batches: [] };
  }
  const { server } = state.overview;
  const health = $("#health");
  health.classList.toggle("ok", server.ok && server.accounts > 0);
  health.classList.toggle("bad", !server.ok || !server.accounts);
  const alerts = state.overview.account_alerts || [];          // broken or out-of-quota accounts
  const broken = alerts.filter((a) => a.state === "broken");
  health.classList.toggle("warn", server.ok && alerts.length > 0 && !broken.length);
  if (broken.length) health.classList.replace("ok", "bad");
  $(".health-text", health).textContent = !server.ok ? "Server chưa chạy"
    : !server.accounts ? "Chưa có tài khoản"
    : alerts.length ? `${server.accounts} tài khoản, ${broken.length ? `${broken.length} hỏng` : `${alerts.length} hết lượt`}`
    : `Sẵn sàng, ${server.accounts} tài khoản`;

  const banner = $("#banner");
  if (!server.ok) {
    banner.replaceChildren(h("span", { text: "Server Muse chưa chạy. Mở start.bat trong thư mục muse ai." }));
    banner.hidden = false;
  } else if (!server.accounts && state.view !== "tai-khoan") {
    banner.replaceChildren(h("span", { text: "Chưa có tài khoản Muse nào." }),
      h("a", { class: "btn", href: "#tai-khoan", text: "Thêm tài khoản" }));
    banner.hidden = false;
  } else if (broken.length && state.view !== "tai-khoan") {
    banner.replaceChildren(h("span", { text: `Tài khoản Muse hỏng: ${broken.map((a) => `${a.label} (${a.reason})`).join("; ")}` }),
      h("a", { class: "btn", href: "#tai-khoan", text: "Xem tài khoản" }));
    banner.hidden = false;
  } else banner.hidden = true;
}

// ---------- view: tạo ----------
async function refreshCreate() {
  let data = { jobs: [] };
  try { data = await api(`/api/batches/${QUICK}`); } catch { /* no quick jobs yet */ }
  const long = data.long || {};
  const finals = Object.fromEntries((data.finals || []).map((f) => [f.name, f.url]));
  const live = (j) => j.status === "running" || j.status === "pending";
  const working = [];
  const recent = [];                       // [sortKey, item]
  for (const j of data.jobs) {
    if (j.group && long[j.group]) continue;  // parts of a long video: shown as one tile below
    (live(j) ? working : recent).push([j.id, j]);
  }
  for (const [id, m] of Object.entries(long)) {
    const parts = data.jobs.filter((j) => j.group === id).sort((a, b) => a.order - b.order);
    const done = parts.filter((j) => j.status === "done").length;
    const base = { id, aspect: m.aspect, prompt: m.prompt, status: "running", submitted_at: m.created };
    if (m.planning) working.push([id, { ...base, state: m.docs ? "Muse đọc tài liệu" : `Muse chia ${m.parts} đoạn` }]);
    else if (finals[id]) recent.push([id, { ...base, status: "done", url: finals[id], kind: "final", seconds: m.seconds }]);
    else if (parts.some(live)) {
      const cur = parts.find((j) => j.status === "running") || parts.find(live);
      working.push([id, { ...cur, prompt: m.prompt, state: `Đoạn ${done + 1}/${parts.length}` }]);
    } else if (parts.length && done === parts.length) working.push([id, { ...base, state: "Đang nối video" }]);
    else if (parts.length) {
      const bad = parts.find((j) => j.status === "failed");
      recent.push([id, { ...base, status: "failed", error: `Đoạn ${bad?.order}: ${bad?.error || ""}` }]);
    }
  }
  const byNewest = (a, b) => b[0].localeCompare(a[0]);
  const work = working.sort(byNewest).map(([, j]) => j);
  $("#working-block").hidden = !work.length;
  renderOnce($("#working"), JSON.stringify(work.map((j) => [j.id, j.status, j.submitted_at, j.state])),
    () => work.map(workingTile));

  const done = recent.sort(byNewest).slice(0, 24).map(([, j]) => j);
  renderOnce($("#recent"), JSON.stringify(done.map((j) => [j.id, j.status, j.url, j.face])), () =>
    done.length ? done.map((j) => j.status === "done"
      ? videoTile({ ...j, batch: QUICK, kind: j.kind || "clip", onRedo: () => redoClip(QUICK, j.id).then(tick) }) : failedTile(j))
      : [h("div", { class: "empty" }, h("strong", { text: "Chưa có video nào" }),
          "Viết mô tả ở trên rồi bấm Tạo video.")]);
}

document.querySelectorAll("#composer .frame").forEach((b) => b.addEventListener("click", () => {
  state.aspect = b.dataset.aspect;
  document.querySelectorAll("#composer .frame").forEach((x) => x.setAttribute("aria-checked", x === b));
}));
function bindSeg(attr, key) {
  document.querySelectorAll(`[data-${attr}]`).forEach((b) => b.addEventListener("click", () => {
    state[key] = Number(b.dataset[attr]);
    document.querySelectorAll(`[data-${attr}]`).forEach((x) => x.setAttribute("aria-checked", x === b));
  }));
}
bindSeg("duration", "duration");
const minutes = (s) => (s >= 60 ? `${Math.round(s / 60)} phút` : `${s} giây`);
function renderLengthHint() {
  const parts = Math.ceil(state.duration / 10);
  const el = $("#length-hint");
  el.hidden = parts < 2;
  el.textContent = `Video ${minutes(state.duration)}: Muse chia thành ${parts} đoạn 10 giây nối liền nhau, `
    + `dựng lần lượt (khoảng ${parts * 2} phút), rồi tự ghép thành một video.`;
}
document.querySelectorAll("[data-duration]").forEach((b) => b.addEventListener("click", renderLengthHint));
bindSeg("count", "count");

// ---- attachments: images (data URLs), videos/audio (uploaded to the media tray), documents (text)
const MAX_REFS = 10;   // muse2api: at most 10 images + videos + audio per video
const DOC_RE = /\.(docx?|xlsx?|pptx?|pdf|txt|md|csv|tsv|srt|vtt|json)$/i;
const AV_RE = /\.(mp4|mov|webm|m4v|mkv|avi|mp3|wav|m4a|aac|ogg)$/i;
const refCount = () => state.refs.length + state.media.length + state.cast.length;   // each character takes >= 1 slot
const MAX_CAST = 4;

async function attachOne(file) {
  const isDoc = DOC_RE.test(file.name);
  const isAv = !isDoc && (/^(video|audio)\//.test(file.type) || AV_RE.test(file.name));
  if (!isDoc && refCount() >= MAX_REFS) { toast(`Tối đa ${MAX_REFS} ảnh, video, âm thanh. Bỏ qua ${file.name}.`, true); return; }
  if (!isDoc && !isAv) { state.refs.push(await readImage(file)); return; }
  const item = { name: file.name, pct: 0, busy: true, kind: isDoc ? "doc" : "media" };
  (isDoc ? state.docs : state.media).push(item);
  renderRefs();
  try {
    const res = await postRaw(isDoc ? "/api/doc" : "/api/media", file, (p) => {
      item.pct = p;
      const el = $(`[data-up="${CSS.escape(file.name)}"] span`);
      if (el) el.textContent = `Đang tải ${p}%`;
    });
    Object.assign(item, res, { busy: false });
  } catch (err) {
    const list = isDoc ? state.docs : state.media;
    list.splice(list.indexOf(item), 1);
    throw new Error(`${file.name}: ${err.message}`);
  }
}

async function attachFiles(files) {
  for (const file of files) {
    try { await attachOne(file); } catch (err) { toast(err.message, true); }
    renderRefs();
  }
}

$("#ref-input").addEventListener("change", (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  attachFiles(files);
});
const composer = $("#composer");
composer.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); composer.classList.add("drop"); } });
composer.addEventListener("dragleave", (e) => { if (!composer.contains(e.relatedTarget)) composer.classList.remove("drop"); });
composer.addEventListener("drop", (e) => {
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  composer.classList.remove("drop");
  attachFiles([...e.dataTransfer.files]);
});

function renderRefs() {
  const box = $("#refs");
  const drop = (list, i) => h("button", { type: "button", "aria-label": "Bỏ tệp đính kèm", text: "×",
    onclick: () => { list.splice(i, 1); renderRefs(); } });
  const images = state.refs.map((src, i) => h("div", { class: "ref" },
    h("img", { src, alt: `Ảnh ${i + 1}` }), h("span", { class: "tag", text: `Ảnh ${i + 1}` }), drop(state.refs, i)));
  const counters = { video: 0, audio: 0 };
  const media = state.media.map((m, i) => {
    if (m.busy) return h("div", { class: "ref file busy", "data-up": m.name },
      h("strong", { text: m.name }), h("span", { text: `Đang tải ${m.pct}%` }));
    const label = m.kind === "audio" ? `Âm thanh ${++counters.audio}` : `Video ${++counters.video}`;
    return m.thumb_url
      ? h("div", { class: "ref", title: m.name }, h("img", { src: m.thumb_url, alt: label }),
          h("span", { class: "tag", text: label }), drop(state.media, i))
      : h("div", { class: "ref file", title: m.name }, h("strong", { text: m.name }),
          h("span", { text: label }), drop(state.media, i));
  });
  const docs = state.docs.map((d, i) => d.busy
    ? h("div", { class: "ref file busy", "data-up": d.name }, h("strong", { text: d.name }), h("span", { text: "Đang đọc…" }))
    : h("div", { class: "ref file", title: d.name }, h("strong", { text: d.name }),
        h("span", { text: `Tài liệu, ${d.chars.toLocaleString("vi-VN")} ký tự` }), drop(state.docs, i)));
  const cast = state.cast.map((c, i) => h("div", { class: "ref cast", title: `${c.name}: giữ đúng mặt${c.voice ? " và giọng" : ""}` },
    c.face ? h("img", { src: c.face, alt: "" }) : h("span", { class: "initial", text: c.name.charAt(0) }),
    h("span", { class: "tag", text: c.name }), drop(state.cast, i)));
  const all = [...cast, ...images, ...media, ...docs];
  box.hidden = !all.length;
  box.replaceChildren(...all);
  const badge = $("#cast-badge");
  badge.hidden = !state.cast.length;
  badge.textContent = state.cast.length || "";
}

// ---- characters from Nhân vật: their face photos (and voice) ride along, locked by name
async function openCastPicker() {
  let list = [];
  try { list = (await api("/api/characters")).characters; } catch (e) { toast(e.message, true); return; }
  const grid = $("#cast-grid");
  const render = () => grid.replaceChildren(...(list.length ? list.map((c) => {
    const on = state.cast.some((x) => x.id === c.id);
    const face = c.sheet_url || c.photo_urls?.[0] || "";
    return h("button", { type: "button", class: "cast-card", "aria-pressed": on, onclick: () => {
      if (on) state.cast = state.cast.filter((x) => x.id !== c.id);
      else if (state.cast.length >= MAX_CAST) { toast(`Tối đa ${MAX_CAST} nhân vật cho một video`, true); return; }
      else if (refCount() >= MAX_REFS) { toast(`Đã đủ ${MAX_REFS} tư liệu, bỏ bớt ảnh hoặc video đính kèm`, true); return; }
      else state.cast.push({ id: c.id, name: c.name, description: c.description || "", face, voice: Boolean(c.voice_url) });
      render(); renderRefs();
    } },
      face ? h("img", { src: face, alt: "", loading: "lazy" }) : h("span", { class: "initial", text: c.name.charAt(0) }),
      h("strong", { text: c.name }),
      h("span", { text: [c.voice_url ? "Có giọng" : "", c.busy ? "Đang vẽ góc" : ""].filter(Boolean).join(", ") || " " }));
  }) : [h("div", { class: "empty" }, h("strong", { text: "Chưa có nhân vật nào" }),
        "Vào Nhân vật, thêm ảnh người, thú cưng hay sản phẩm rồi quay lại đây.")]));
  render();
  $("#cast-picker").showModal();
}
$("#cast-btn").addEventListener("click", openCastPicker);

// ---- "Viết cho xịn": the writer (Claude or Muse) rewrites the idea like a director, undo-able
const castNote = () => (state.cast.length ? `Nhân vật trong video (giữ đúng tên, gọi tên khi họ xuất hiện): ${
  state.cast.map((c) => c.name + (c.description ? ` (${c.description})` : "")).join(", ")}.` : "");
$("#prompt-polish").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const before = $("#prompt").value;
  if (!before.trim() && !state.cast.length && !state.media.length) { $("#prompt").focus(); toast("Viết vài chữ ý tưởng trước đã", true); return; }
  btn.disabled = true;
  btn.querySelector("span").textContent = "Đang viết…";
  try {
    const r = await api("/api/batches/polish", { rows: [{ prompt: before, media: state.media.map((m) => m.id) }],
      brief: castNote(), aspect: state.aspect, duration: Math.min(state.duration, 10) });
    const text = r.prompts?.[0];
    if (!text || text === before) toast("AI giữ nguyên mô tả này");
    else {
      $("#prompt").value = text;
      const undo = $("#prompt-undo");
      undo.hidden = false;
      undo.onclick = () => { $("#prompt").value = before; undo.hidden = true; };
    }
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; btn.querySelector("span").textContent = "Viết cho xịn"; }
});
$("#prompt").addEventListener("input", () => { $("#prompt-undo").hidden = true; });

$("#prompt").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("#composer").requestSubmit();
});
$("#composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const prompt = $("#prompt").value.trim();
  const docs = state.docs.filter((d) => !d.busy);
  if (!prompt && !docs.length && !state.cast.length) { $("#prompt").focus(); return; }
  if ([...state.media, ...state.docs].some((m) => m.busy)) { toast("Đợi tải tệp đính kèm xong đã.", true); return; }
  const btn = $("#create-btn");
  btn.disabled = true;
  try {
    const res = await api("/api/quick", { prompt, aspect: state.aspect, duration: state.duration,
                                          count: state.count, images: state.refs, camera: $("#camera").value,
                                          multi: multiShot(),
                                          media: state.media.map((m) => m.id),
                                          cast: state.cast.map((c) => c.id),
                                          docs: docs.map((d) => ({ name: d.name, text: d.text })) });
    const kept = res.cast?.length ? ` Giữ mặt: ${res.cast.join(", ")}.` : "";
    if (res.film) {   // "Nhiều cảnh": the film page shows the script being written, then the shots
      toast(`AI đang viết ${res.scenes} cảnh rồi tự dựng thành phim.${kept}`);
      location.hash = `#phim/${res.film}`;
      return;
    }
    toast((docs.length ? `Muse đang đọc tài liệu rồi lên nội dung. Video sẵn sàng sau khoảng ${(res.parts || 1) * 2 + 1} phút.`
      : res.parts ? `Muse đang chia thành ${res.parts} đoạn. Video sẵn sàng sau khoảng ${res.parts * 2} phút.`
      : res.ids.length > 1 ? `Đã gửi ${res.ids.length} bản. Mỗi bản mất khoảng 2 phút.`
      : "Đã gửi. Video sẵn sàng sau khoảng 2 phút.") + kept);
    refreshCreate();
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; }
});

// "Nhiều cảnh" (Seedance-style multi-shot) only means something past one 10 s clip
const multiShot = () => $("#multi").getAttribute("aria-pressed") === "true" && state.duration > 10;
$("#multi").addEventListener("click", (e) => {
  const on = e.currentTarget.getAttribute("aria-pressed") !== "true";
  e.currentTarget.setAttribute("aria-pressed", String(on));
  if (on && state.duration <= 10) toast("Chọn từ 30 giây trở lên để chia thành nhiều cảnh");
});

// ---------- view: hàng loạt ----------
function batchRow(b) {
  const c = b.counts;
  const pct = (n) => `${b.total ? (n / b.total) * 100 : 0}%`;
  const actions = [];
  const act = (verb, label, icon) => h("button", {
    class: "icon-btn sm", type: "button", title: label, "aria-label": label,
    onclick: async (e) => {
      e.stopPropagation();
      try { const r = await api(`/api/batches/${b.name}/${verb}`, {});
        toast(verb === "join" ? `Đã nối ${r.made} video` : label); tick(); }
      catch (err) { toast(err.message, true); }
    } }, icon());
  if (b.running) actions.push(act("stop", "Tạm dừng", iconPause));
  else if (c.pending) actions.push(act("start", "Chạy tiếp", iconPlay));
  if (c.failed && !b.running) actions.push(act("retry", "Thử lại video lỗi", iconRetry));

  const sub = b.running ? (b.last ? b.last.replace(/^\S+\s/, "") : "Đang chạy")
    : c.done === b.total ? "Đã xong" : c.failed ? `${c.failed} video lỗi` : "Tạm dừng";
  const row = h("div", { class: "batch-row", onclick: () => toggleBatch(b.name) },
    h("div", { class: "batch-cover" }, b.cover ? videoEl(b.cover) : null),
    h("div", {}, h("div", { class: "batch-name", text: batchLabel(b.name) }),
      h("div", { class: "batch-sub" + (b.running ? " live" : ""), text: sub })),
    h("div", { class: "progress" },
      h("span", { text: `${c.done}/${b.total} video` }),
      h("div", { class: "bar", role: "img", "aria-label": `${c.done} xong, ${c.failed} lỗi` },
        h("span", { class: "d", style: `width:${pct(c.done)}` }),
        h("span", { class: "r", style: `width:${pct(c.running)}` }),
        h("span", { class: "f", style: `width:${pct(c.failed)}` }))),
    h("div", { class: "batch-actions" }, actions));
  const detail = h("div", { class: "batch-detail", id: `detail-${b.name}`, hidden: state.openBatch !== b.name });
  return h("li", { class: "batch" }, row, detail);
}

async function toggleBatch(name) {
  state.openBatch = state.openBatch === name ? null : name;
  $("#batches").dataset.sig = "";
  refreshBatches();
}

async function refreshBatches() {
  const batches = state.overview?.batches || [];
  const list = $("#batches");
  const changed = renderOnce(list, JSON.stringify([state.openBatch, batches.map((b) =>
    [b.name, b.counts, b.running, b.cover, b.last])]), () =>
    batches.length ? batches.map(batchRow)
      : [h("li", { class: "empty" }, h("strong", { text: "Chưa có lô nào" }),
          "Soạn danh sách video ở trên rồi bấm Chạy lô. Lô đã chạy hiện ở đây.")]);
  if (state.openBatch) await renderDetail(state.openBatch, changed);
}

async function renderDetail(name, force) {
  const box = $(`#detail-${CSS.escape(name)}`);
  if (!box) return;
  let d;
  try { d = await api(`/api/batches/${name}`); } catch (e) { box.textContent = e.message; return; }
  const sig = JSON.stringify([d.jobs.map((j) => [j.id, j.status, j.error, j.face]), d.finals.map((f) => f.url), d.log.length]);
  if (!force && box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  const groups = new Set(d.jobs.map((j) => j.group).filter(Boolean));
  const parts = [];
  if (d.finals.length) {
    parts.push(h("div", { class: "finals" }, d.finals.map((f) =>
      videoTile({ id: f.name, url: f.url, prompt: f.name, kind: "final", batch: name }))));
  }
  if (d.draft) {
    parts.push(h("button", { class: "btn", type: "button", style: "margin:0 8px 16px 0", text: "Mở lại để sửa",
      onclick: () => loadDraft(name, d.draft) }));
  }
  if (groups.size && !d.running) {
    parts.push(h("button", { class: "btn", type: "button", style: "margin-bottom:16px", text: "Nối video theo nhóm",
      onclick: async () => { try { const r = await api(`/api/batches/${name}/join`, {}); toast(`Đã nối ${r.made} video`); renderDetail(name, true); } catch (e) { toast(e.message, true); } } }));
  }
  const label = { done: "Xong", running: "Đang dựng", pending: "Chờ", failed: "Lỗi" };
  parts.push(h("table", { class: "jobs" }, h("tbody", {}, d.jobs.map((j) => h("tr", {},
    h("td", { text: j.id }),
    h("td", {}, h("span", { class: `state-chip ${j.status}`, text: label[j.status] || j.status })),
    h("td", {}, j.prompt, j.error && j.status !== "done" ? h("div", { class: "err", text: shortError(j.error) }) : null),
    h("td", { class: "job-face" }, faceBadge(j.face)),
    h("td", {}, j.url ? h("a", { class: "link", href: "#", text: "Xem",
      onclick: (e) => { e.preventDefault(); openPlayer({ ...j, batch: name }); } }) : null,
      (j.status === "done" || j.status === "failed") && !name.startsWith("phim-")
        ? h("a", { class: "link", href: "#", text: " · Dựng lại",
            onclick: (e) => { e.preventDefault(); if (confirm("Dựng lại clip này? Sẽ tốn một lượt Muse.")) redoClip(name, j.id).then(() => renderDetail(name, true)); } })
        : null))))));
  if (d.log.length) parts.push(h("div", { class: "log", text: d.log.join("\n") }));
  box.replaceChildren(...parts);
}

initBatch((name) => {
  state.openBatch = name;
  tick();
  $("#batches").scrollIntoView({ behavior: "smooth", block: "start" });
});

// ---------- view: thư viện ----------
async function refreshLibrary() {
  let items = [];
  try { items = (await api("/api/library")).items; } catch (e) { toast(e.message, true); }
  const names = [...new Set(items.map((i) => i.batch))];
  renderOnce($("#lib-filter"), JSON.stringify([names, state.libFilter]), () =>
    ["all", ...names].map((n) => h("button", {
      class: "chip", role: "tab", "aria-selected": state.libFilter === n, text: n === "all" ? "Tất cả" : batchLabel(n),
      onclick: () => { state.libFilter = n; refreshLibrary(); } })));
  const shown = state.libFilter === "all" ? items : items.filter((i) => i.batch === state.libFilter);
  renderOnce($("#library"), JSON.stringify(shown.map((i) => i.url)), () =>
    shown.length ? shown.map(videoTile)
      : [h("div", { class: "empty" }, h("strong", { text: "Thư viện trống" }), "Video làm xong sẽ hiện ở đây.")]);
}

// ---------- view: tài khoản ----------
// Claude writer: key + model (the key itself never comes back, only a masked hint)
async function refreshClaude() {
  let c;
  try { c = await api("/api/claude"); } catch { return; }
  const state = $("#claude-state");
  state.classList.toggle("ok", c.configured);
  $("#claude-state-text").textContent = c.configured ? `Đang dùng Claude viết kịch bản, key ${c.masked}` : "Chưa có key, Muse đang viết kịch bản";
  $("#claude-key").placeholder = c.configured ? "Dán key mới để thay" : "Dán API key Claude (sk-ant-…)";
  $("#claude-clear").hidden = !c.configured;
  const select = $("#claude-model");
  if (!select.options.length) select.replaceChildren(...c.models.map((m) => h("option", { value: m.id, text: m.label })));
  select.value = c.model;
}

$("#claude-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const key = $("#claude-key").value.trim();
  try {
    await api("/api/claude", { api_key: key || null, model: $("#claude-model").value });
    $("#claude-key").value = "";
    toast(key ? "Đã lưu key Claude. Bấm Kiểm tra để thử." : "Đã đổi mô hình Claude");
    refreshClaude();
  } catch (err) { toast(err.message, true); }
});

$("#claude-test").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true; btn.textContent = "Đang kiểm tra";
  try { const r = await api("/api/claude/test", {}); toast(r.message, !r.ok); }
  catch (err) { toast(err.message, true); }
  btn.disabled = false; btn.textContent = "Kiểm tra";
});

$("#claude-clear").addEventListener("click", async () => {
  try { await api("/api/claude", { clear: true }); toast("Đã xoá key. Muse viết kịch bản như cũ."); refreshClaude(); }
  catch (err) { toast(err.message, true); }
});

function renderSpeed(speed, healthy) {
  const line = $("#speed-line");
  line.hidden = !speed || !healthy;
  if (line.hidden) return;
  line.replaceChildren(
    h("strong", { text: `Dựng song song tối đa ${speed.capacity} video` }),
    ` = ${healthy} tài khoản × ${speed.per_account} video mỗi tài khoản. Đang dựng ${speed.running}. `,
    "Thêm tài khoản là tốc độ tăng theo.");
}

async function refreshAccounts() {
  refreshClaude();
  let accounts = [];
  try {
    const data = await api("/api/accounts");
    accounts = data.accounts;
    renderSpeed(data.speed, accounts.filter(a => a.enabled && a.ok !== false).length);
  }
  catch (e) {
    $("#accounts").replaceChildren(h("div", { class: "empty" }, h("strong", { text: "Không đọc được tài khoản" }), e.message));
    $("#accounts").dataset.sig = "";
    return;
  }
  renderAccountAlert(accounts);
  renderOnce($("#accounts"), JSON.stringify(accounts), () => accounts.length ? accounts.map(accountCard)
    : [h("div", { class: "empty" }, h("strong", { text: "Chưa có tài khoản" }), "Dán email vào ô Đăng nhập bên dưới.")]);
}

// summary above the cards: which accounts need the user, and what to do
function renderAccountAlert(accounts) {
  const box = $("#account-alert");
  const bad = accounts.filter((a) => ["broken", "limit"].includes(a.health?.state));
  box.hidden = !bad.length;
  box.classList.toggle("broken", bad.some((a) => a.health.state === "broken"));
  box.replaceChildren(...(bad.length ? [
    h("strong", { text: `${bad.length}/${accounts.length} tài khoản đang không dựng được video` }),
    h("ul", {}, bad.map((a) => h("li", {}, h("b", { text: `${a.label}: ` }), a.health.reason))),
    h("span", { text: bad.some((a) => a.health.state === "broken")
      ? "Tài khoản hỏng: đăng nhập lại muse.ai rồi nhập cookie mới ở dưới, hoặc bấm Xoá nếu không dùng nữa."
      : "Studio vẫn chạy bằng các tài khoản còn lại và tự dùng lại tài khoản này khi có lượt." }),
  ] : []));
}

const STATE_CLASS = { ok: "ok", warn: "warn", limit: "warn", broken: "bad", off: "" };

function accountCard(a) {
  const health = a.health || { state: a.ok === false ? "broken" : "ok", label: a.ok === false ? "Hỏng" : "Hoạt động", reason: "" };
  const good = health.state === "ok";
  const bad = health.state === "broken";
  const stateText = health.label;
  const expires = a.expires_at ? new Date(a.expires_at * 1000).toLocaleDateString("vi-VN") : null;
  const testBtn = h("button", { class: "btn", type: "button", text: "Kiểm tra", onclick: async () => {
    testBtn.disabled = true; testBtn.textContent = "Đang kiểm tra";
    try { const r = await api(`/api/accounts/${encodeURIComponent(a.id)}/test`, {}); toast(r.message, !r.ok); }
    catch (e) { toast(e.message, true); }
    $("#accounts").dataset.sig = ""; refreshAccounts();
  } });
  let armed = null;                                    // two clicks to delete: no accidental loss
  const delBtn = h("button", { class: "btn ghost sm danger", type: "button", text: "Xoá", onclick: async () => {
    if (!armed) {
      delBtn.textContent = "Bấm lần nữa để xoá";
      armed = setTimeout(() => { armed = null; delBtn.textContent = "Xoá"; }, 4000);
      return;
    }
    clearTimeout(armed);
    delBtn.disabled = true; delBtn.textContent = "Đang xoá";
    try {
      await api(`/api/accounts/${encodeURIComponent(a.id)}/delete`, {});
      toast(`Đã xoá tài khoản ${a.label}`);
      refreshOverview();
    } catch (e) { toast(e.message, true); }
    $("#accounts").dataset.sig = ""; refreshAccounts();
  } });
  const card = h("article", { class: `account state-${health.state}` },
    h("div", { class: "account-head" },
      h("span", { class: "avatar", text: (a.label || "M").trim().charAt(0).toUpperCase() }),
      h("div", { style: "min-width:0" },
        h("div", { class: "account-name", text: a.label }),
        h("div", { class: "account-state " + (STATE_CLASS[health.state] || "") },
          h("span", { class: "dot" }), stateText)),
      testBtn),
    !good && health.reason ? h("p", { class: "account-reason", text: health.reason }) : null);
  if (a.used !== null && a.used !== undefined) {
    card.append(h("div", { class: "quota" },
      h("div", { class: "quota-row" }, h("span", { text: a.plan || "Lượt tuần" }), h("span", { text: `Đã dùng ${a.used}%` })),
      h("div", { class: "bar" }, h("span", { style: `width:${Math.min(100, a.used)}%` })),
      a.reset ? h("span", { text: `Làm mới ${a.reset}` }) : null));
  }
  card.append(proxyRow(a));
  card.append(h("div", { class: "account-foot" },
    h("span", { text: expires ? `Phiên đăng nhập đến ${expires}` : "" }), delBtn));
  return card;
}

// One proxy per account (Meta blocks video by region): tested before it is saved.
function proxyRow(a) {
  const input = h("input", { class: "proxy-input", value: a.proxy || "", spellcheck: "false", autocomplete: "off",
    placeholder: "Proxy, ví dụ socks5://tên:mật-khẩu@máy:cổng", "aria-label": `Proxy cho ${a.label}` });
  const save = h("button", { class: "btn sm", type: "button", text: a.proxy ? "Đổi" : "Lưu", onclick: async () => {
    save.disabled = true; save.textContent = "Đang thử proxy";
    try {
      const r = await api(`/api/accounts/${encodeURIComponent(a.id)}/proxy`, { server: input.value.trim() });
      toast(r.message);
    } catch (e) { toast(e.message, true); }
    save.disabled = false;
    $("#accounts").dataset.sig = ""; refreshAccounts();
  } });
  return h("div", { class: "proxy-row" + (a.no_video || a.proxy ? "" : " quiet") },
    h("span", { class: "proxy-label", text: a.proxy ? "Proxy đang dùng" : "Proxy" }), input, save);
}

$("#cookie-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/accounts", { cookie: $("#cookie").value, label: $("#acc-label").value });
    $("#cookie").value = ""; $("#acc-label").value = "";
    toast("Đã thêm tài khoản. Bấm Kiểm tra để xác nhận.");
    $("#accounts").dataset.sig = ""; refreshAccounts(); refreshOverview();
  } catch (err) { toast(err.message, true); }
});

// ---------- icons ----------
const svg = (d) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true"); s.innerHTML = d; return s; };
const iconPause = () => svg('<path d="M9 6v12M15 6v12"/>');
const iconPlay = () => svg('<path d="M8 5.5v13l10-6.5z"/>');
const iconRetry = () => svg('<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4v4h4"/>');

// ---------- loop ----------
async function refreshView() {
  if (state.view === "tao") await refreshCreate();
  else if (state.view === "loat") { if (!mediaLoaded) { mediaLoaded = true; refreshMedia(); } await refreshBatches(); }
  else if (state.view === "thu-vien") await refreshLibrary();
  else if (state.view === "tai-khoan") { await refreshAccounts(); refreshBrain(); }
  else if (state.view === "phim") await refreshFilms(state.arg);
  else if (state.view === "nhan-vat") await refreshCharacters();
  else if (state.view === "kho-mau") await refreshSamples();
  else if (state.view === "quang-cao") await refreshCampaigns(state.arg);
  else if (state.view === "nhac") await refreshMusic();
  else if (state.view === "hang-doi") await refreshQueue();
}
let mediaLoaded = false;   // tray loads once; uploads refresh it themselves
let ticking = false;
async function tick() {
  if (ticking) return;
  ticking = true;
  try { await refreshOverview(); if (!["thu-vien", "tai-khoan"].includes(state.view)) await refreshView(); }
  finally { ticking = false; }
}
setInterval(() => { if (!document.hidden) tick(); }, 4000);
setInterval(() => document.querySelectorAll(".clock[data-since]").forEach((c) => {
  if (c.dataset.since) c.textContent = clock(Number(c.dataset.since));
}), 1000);

show(location.hash.slice(1) || "tao");
refreshOverview();

// File pickers do not open in a window driven by an automation tool: say so instead of failing silently.
if (automated) {
  document.body.prepend(h("div", { class: "auto-warn", role: "status" },
    "Cửa sổ này do công cụ tự động mở nên nút chọn file bị trình duyệt chặn. Hãy mở ",
    h("a", { href: location.href, target: "_blank", rel: "noopener", text: "127.0.0.1:18620" }),
    " trong Chrome hoặc Edge của bạn, hoặc kéo-thả / dán ảnh (Ctrl+V)."));
}
initRemix();
initAccountsExtra(() => { $("#accounts").dataset.sig = ""; refreshAccounts(); refreshOverview(); });
