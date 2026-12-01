// Sample library ("Kho mẫu"): folders of reference videos -> learn style, recreate as real video.
import { $, h, api, toast, renderOnce, openPlayer } from "./core.js";

let folders = [];
let current = null;          // selected folder id
let remakeTarget = null;     // { folder, sample }
const remakeForm = { cast: new Set() };
const uploads = new Map();   // name -> percent

const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
const post = async (path, body = {}, okMsg) => {
  try { const r = await api(path, body); if (okMsg) toast(okMsg); return r; }
  catch (e) { toast(e.message, true); return null; }
};

export async function loadFolders() {
  try { folders = (await api("/api/samples")).folders; } catch { folders = []; }
  return folders;
}

export async function refreshSamples(force = false) {
  await loadFolders();
  if (!folders.find((f) => f.id === current)) current = folders[0]?.id || null;
  const tabs = $("#sample-folders");
  if (force) { tabs.dataset.sig = ""; $("#sample-panel").dataset.sig = ""; }
  renderOnce(tabs, JSON.stringify([current, folders.map((f) => [f.id, f.name, f.samples.length])]), () =>
    folders.map((f) => h("button", { class: "chip", type: "button", role: "tab", "aria-selected": f.id === current,
      text: `${f.name} (${f.samples.length})`, onclick: () => { current = f.id; refreshSamples(true); } })));
  const folder = folders.find((f) => f.id === current);
  const panel = $("#sample-panel");
  if (!folder) {
    renderOnce(panel, "empty", () => [h("div", { class: "empty" }, h("strong", { text: "Chưa có bộ mẫu" }),
      "Tạo bộ mẫu theo chủ đề (ví dụ: Tổng tài, Xuyên không, Video thô) rồi kéo video mẫu vào.")]);
    return;
  }
  const sig = JSON.stringify([folder.id, folder.samples.map((s) => [s.id, s.status, (s.remakes || []).map((r) => [r.counts, r.url, r.running])]),
                              [...uploads.entries()]]);
  const editing = document.activeElement?.closest?.("#sample-panel .folder-head");
  if (editing && panel.dataset.sig) {   // keep typing undisturbed; only refresh the cards
    const grid = $(".sample-grid", panel);
    if (grid && grid.dataset.sig !== sig) { grid.dataset.sig = sig; grid.replaceChildren(...sampleCards(folder)); }
    return;
  }
  renderOnce(panel, sig, () => buildPanel(folder));
}

function buildPanel(folder) {
  const name = h("input", { class: "folder-name", value: folder.name, "aria-label": "Tên bộ mẫu" });
  const notes = h("textarea", { class: "folder-notes", rows: 2, "aria-label": "Mô tả phong cách",
    placeholder: "Mô tả phong cách: ánh sáng, màu, góc máy, nhịp dựng, kiểu thoại…", text: folder.notes || "" });
  const save = () => post(`/api/samples/${folder.id}/save`, { name: name.value, notes: notes.value });
  name.addEventListener("change", save);
  notes.addEventListener("change", save);

  const input = h("input", { type: "file", accept: "video/*", multiple: true, hidden: true,
    onchange: (e) => { [...e.target.files].forEach((f) => upload(folder.id, f)); e.target.value = ""; } });
  const drop = h("label", { class: "drop small" }, input,
    h("span", { class: "drop-art", "aria-hidden": "true" }, h("i"), h("i"), h("i")),
    h("strong", { text: "Kéo video mẫu vào đây" }),
    h("span", { text: "Video mẫu, video đối thủ bạn được phép dùng, hoặc video thô tự quay. Tối đa 2 GB mỗi file." }));
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); [...e.dataTransfer.files].forEach((f) => upload(folder.id, f)); });

  const grid = h("div", { class: "sample-grid" }, sampleCards(folder));
  return [
    h("div", { class: "folder-head" }, name, notes,
      folder.style ? h("p", { class: "folder-style", text: `Studio đã học: ${folder.style}` }) : null,
      h("div", { class: "folder-actions" },
        h("button", { class: "btn sm ghost", type: "button", text: "Xoá bộ mẫu", onclick: async () => {
          if (confirm(`Xoá bộ mẫu "${folder.name}" và mọi video trong đó?`) && await post(`/api/samples/${folder.id}/delete`, {}, "Đã xoá")) {
            current = null; refreshSamples(true);
          } } }))),
    drop, grid];
}

function sampleCards(folder) {
  const pending = [...uploads.entries()].filter(([k]) => k.startsWith(folder.id + "/"))
    .map(([k, pct]) => h("article", { class: "sample-card uploading" },
      h("div", { class: "sample-sheet" }, h("span", { text: `Đang tải lên ${pct}%` })),
      h("div", { class: "sample-body" }, h("strong", { text: k.split("/").slice(1).join("/") }))));
  const cards = folder.samples.map((s) => sampleCard(folder, s));
  return pending.length || cards.length ? [...pending, ...cards]
    : [h("div", { class: "empty" }, h("strong", { text: "Bộ mẫu trống" }), "Kéo video vào khung ở trên.")];
}

function sampleCard(folder, s) {
  const ready = s.status === "ready";
  const meta = ready ? `${mmss(s.duration)}, ${s.shots} cảnh, ${s.segments.length} đoạn 10s, khung ${s.aspect}`
    : s.status === "failed" ? `Lỗi: ${s.error || ""}` : "Đang phân tích nhịp dựng và chia đoạn";
  return h("article", { class: "sample-card" },
    h("button", { class: "sample-sheet" + (ready ? "" : " learning"), type: "button", "aria-label": `Xem ${s.name}`,
      onclick: () => s.video_url && openPlayer({ id: s.name, url: s.video_url, prompt: s.name }) },
      s.sheet_url ? h("img", { src: s.sheet_url, alt: "", loading: "lazy" }) : null),
    h("div", { class: "sample-body" },
      h("strong", { text: s.name }),
      h("span", { class: "sample-meta" + (s.status === "failed" ? " bad" : ""), text: meta }),
      h("div", { class: "char-actions" },
        h("button", { class: "btn sm primary glow", type: "button", disabled: !ready, text: "Tái tạo",
          onclick: () => openRemake(folder, s) }),
        s.status === "failed" ? h("button", { class: "btn sm", type: "button", text: "Phân tích lại",
          onclick: async () => { await post(`/api/samples/${folder.id}/${s.id}/analyse`); refreshSamples(true); } }) : null,
        h("button", { class: "btn sm ghost", type: "button", text: "Xoá", onclick: async () => {
          if (confirm(`Xoá video mẫu "${s.name}"?`) && await post(`/api/samples/${folder.id}/${s.id}/delete`, {}, "Đã xoá")) refreshSamples(true);
        } })),
      (s.remakes || []).length ? h("ul", { class: "remakes" }, s.remakes.slice().reverse().map(remakeRow)) : null));
}

function remakeRow(r) {
  const c = r.counts || {};
  const label = r.url ? "Xong" : r.running ? `Đang dựng ${c.done || 0}/${r.total}` : `${c.done || 0}/${r.total} đoạn`;
  return h("li", {},
    h("span", { class: "remake-text", text: [r.cast?.join(", "), r.instruction].filter(Boolean).join(": ") || "Tái tạo giữ nguyên" }),
    h("span", { class: "remake-state" + (r.running ? " live" : ""), text: label }),
    r.url ? h("button", { class: "btn sm", type: "button", text: "Xem bản mới",
      onclick: () => openPlayer({ id: r.batch, url: r.url, prompt: r.instruction || "Bản tái tạo", batch: r.batch }) })
      : !r.running && (c.pending || c.failed) ? h("button", { class: "btn sm", type: "button", text: c.failed ? "Thử lại" : "Chạy tiếp",
        onclick: async () => { await post(`/api/batches/${r.batch}/${c.failed ? "retry" : "start"}`, {}, "Đang chạy"); refreshSamples(true); } }) : null);
}

function upload(fid, file) {
  const key = `${fid}/${file.name}`;
  uploads.set(key, 0);
  refreshSamples(true);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", `/api/samples/${fid}/upload?name=${encodeURIComponent(file.name)}`);
  xhr.setRequestHeader("X-Studio", "1");
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    uploads.set(key, Math.round((e.loaded / e.total) * 100));
    const grid = $(".sample-grid");
    if (grid) { grid.dataset.sig = ""; refreshSamples(); }
  };
  xhr.onloadend = () => {
    uploads.delete(key);
    let msg = "";
    try { msg = JSON.parse(xhr.responseText).error || ""; } catch { /* not json */ }
    if (xhr.status === 200) toast(`Đã tải ${file.name}, đang phân tích`); else toast(msg || `Tải ${file.name} lỗi`, true);
    refreshSamples(true);
  };
  xhr.send(file);
}

// ---------- folders ----------
$("#new-folder-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#new-folder-name");
  if (!input.value.trim()) { input.focus(); return; }
  const f = await post("/api/samples", { name: input.value }, "Đã tạo bộ mẫu");
  if (f) { input.value = ""; current = f.id; refreshSamples(true); }
});

// ---------- remake dialog ----------
async function openRemake(folder, sample) {
  remakeTarget = { folder, sample };
  remakeForm.cast = new Set();
  let chars = [];
  try { chars = (await api("/api/characters")).characters; } catch { /* none */ }
  $("#remake-title").textContent = `Tái tạo: ${sample.name}`;
  const n = sample.segments.length;
  $("#remake-info").textContent = `${n} đoạn, mỗi đoạn là 1 lượt video Muse. Dựng khoảng ${n * 2} phút với 1 tài khoản, rồi tự ghép lại thành 1 video dài ${mmss(sample.duration)}.`;
  const render = () => $("#remake-cast").replaceChildren(...(chars.length ? chars.map((c) =>
    h("button", { type: "button", class: "cast-option", "aria-pressed": remakeForm.cast.has(c.id),
      onclick: () => { remakeForm.cast.has(c.id) ? remakeForm.cast.delete(c.id) : remakeForm.cast.add(c.id); render(); } },
      h("span", { class: "face sm" }, h("img", { src: c.photo_urls?.[0] || c.sheet_url, alt: "" })), h("span", { text: c.name })))
    : [h("span", { class: "hint", text: "Chưa có nhân vật. Vẫn tái tạo được, giữ người như video mẫu." })]));
  render();
  $("#remake-form").reset();
  $("#remake-dialog").showModal();
}

$("#remake-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!remakeTarget) return;
  const fd = new FormData(e.target);
  const { folder, sample } = remakeTarget;
  const btn = e.submitter; btn.disabled = true;
  const res = await post(`/api/samples/${folder.id}/${sample.id}/remake`, {
    cast: [...remakeForm.cast], instruction: fd.get("instruction"),
    keep_dialogue: fd.get("keep_dialogue") === "on", chain: fd.get("chain") === "on" });
  btn.disabled = false;
  if (res) { toast(`Đang tái tạo ${res.segments} đoạn`); $("#remake-dialog").close(); refreshSamples(true); }
});
