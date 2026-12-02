// Shared helpers for Muse Studio views.
export const $ = (sel, root = document) => root.querySelector(sel);
export const QUICK = "nhanh";
export const titles = {};   // batch name -> film title (filled from /api/overview)

// ---------- utils ----------
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("aria-") && typeof v === "boolean") { el.setAttribute(k, String(v)); continue; }
    if (k === "value" && (tag === "input" || tag === "textarea")) { el.value = v ?? ""; continue; }
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) el.append(c);
  return el;
}

export async function api(path, body) {
  // reads give up after 30 s: one hung request must not freeze the polling loop
  const opts = body === undefined ? { signal: AbortSignal.timeout(30000) } : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Studio": "1" },
    body: JSON.stringify(body),
  };
  let res;
  try { res = await fetch(path, opts); }
  catch (e) { throw new Error(e.name === "TimeoutError" ? "Studio phản hồi chậm, đang thử lại" : "Mất kết nối tới studio"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Lỗi ${res.status}`);
  return data;
}

// raw file upload (streamed to disk on the server) with progress
export function postRaw(url, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${url}${url.includes("?") ? "&" : "?"}name=${encodeURIComponent(file.name)}`);
    xhr.setRequestHeader("X-Studio", "1");
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(Math.round((e.loaded / e.total) * 100)); };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch { /* non-JSON error page */ }
      xhr.status === 200 ? resolve(data) : reject(new Error(data.error || `lỗi ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("mất kết nối tới studio"));
    xhr.send(file);
  });
}

export function toast(msg, isErr = false) {
  const t = h("div", { class: "toast" + (isErr ? " err" : ""), text: msg });
  $("#toasts").append(t);
  setTimeout(() => t.remove(), isErr ? 7000 : 4000);
}

export const clock = (since) => {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - since));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};
export const batchLabel = (name) => (name === QUICK ? "Tạo nhanh" : titles[name] || name);
export const slug = (s) => s.normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/đ/g, "d")
  .replace(/Đ/g, "D").replace(/[^0-9A-Za-z._-]+/g, "-").replace(/^[-.]+|[-.]+$/g, "").slice(0, 60);

// Any image the browser can open -> JPEG data URL, longest side <= max px. Phone photos are
// 5-15 MB each and several of them overflow the 40 MB request limit; HEIC gets a clear message.
export async function readImage(file, max = 1600) {
  let bmp;
  try { bmp = await createImageBitmap(file); }
  catch {
    throw new Error(`Không mở được ảnh ${file.name}. Dùng ảnh JPG, PNG hoặc WEBP (ảnh HEIC của iPhone hãy đổi sang JPG).`);
  }
  const k = Math.min(1, max / Math.max(bmp.width, bmp.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bmp.width * k);
  canvas.height = Math.round(bmp.height * k);
  canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
  bmp.close();
  return canvas.toDataURL("image/jpeg", 0.92);
}

// Files can also be dragged onto `zone` or pasted (Ctrl+V) while `scope` is open. This also works
// where the browser's file picker is blocked (a window driven by an automation tool).
export function takeFiles(zone, onFiles, { scope = zone, accept = "image/" } = {}) {
  const pick = (list) => { const files = [...(list || [])].filter((f) => f.type.startsWith(accept)); if (files.length) onFiles(files); };
  ["dragenter", "dragover"].forEach((ev) => zone.addEventListener(ev, (e) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    e.preventDefault(); zone.classList.add("over");
  }));
  zone.addEventListener("dragleave", (e) => { if (!zone.contains(e.relatedTarget)) zone.classList.remove("over"); });
  zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("over"); pick(e.dataTransfer.files); });
  scope.addEventListener("paste", (e) => {
    if (!zone.isConnected || zone.closest("[hidden]") || !e.clipboardData?.files.length) return;
    e.preventDefault(); pick(e.clipboardData.files);
  });
  // a <label> around a hidden input is not focusable: let Enter/Space open the picker too
  if (zone.tagName === "LABEL" && !zone.hasAttribute("tabindex")) {
    zone.tabIndex = 0;
    zone.addEventListener("keydown", (e) => {
      if ((e.key === "Enter" || e.key === " ") && e.target === zone) { e.preventDefault(); zone.querySelector("input[type=file]")?.click(); }
    });
  }
}

// Windows opened by an automation tool (Playwright, the screenshot browser) swallow file pickers.
export const automated = navigator.webdriver === true;

// Re-render a container only when its content signature changes (keeps videos playing).
export function renderOnce(container, sig, build) {
  if (container.dataset.sig === sig) return false;
  container.dataset.sig = sig;
  container.replaceChildren(...build());
  return true;
}

// ---------- lazy video tiles ----------
export const lazy = new IntersectionObserver((entries) => {
  for (const e of entries) {
    if (!e.isIntersecting) continue;
    const v = e.target;
    v.src = v.dataset.src + "#t=0.5";
    lazy.unobserve(v);
  }
}, { rootMargin: "200px" });

export function videoEl(url) {
  const v = h("video", { muted: true, playsinline: true, preload: "metadata", loop: true });
  v.muted = true;
  v.dataset.src = url;
  lazy.observe(v);
  return v;
}

export function videoTile(item) {
  const v = videoEl(item.url);
  const frame = h("button", {
    class: "tile-frame", type: "button", "data-aspect": item.aspect || "9:16",
    "aria-label": "Xem video " + item.id,
    onclick: () => openPlayer(item),
    onmouseenter: () => v.play().catch(() => {}),
    onmouseleave: () => { v.pause(); },
  }, v);
  const badge = item.kind === "final"
    ? h("span", { class: "badge final", text: "Hoàn chỉnh" })
    : item.seconds ? h("span", { class: "badge", text: `${Math.round(item.seconds)}s` }) : null;
  if (badge) frame.append(badge);
  const face = faceBadge(item.face);
  if (face) frame.append(face);
  const redo = item.onRedo && item.face != null && item.face < FACE_OK
    ? h("button", { type: "button", class: "btn sm ghost tile-redo", text: "Dựng lại cho giống mặt hơn",
        onclick: item.onRedo }) : null;
  return h("div", { class: "tile" }, frame, h("p", { text: item.prompt }), redo);
}

// face likeness (faceqc, SFace cosine): Muse clips usually score 0.15-0.45
export const FACE_GOOD = 0.3, FACE_OK = 0.18;
export function faceBadge(score) {
  if (score == null) return null;
  const [cls, text] = score >= FACE_GOOD ? ["good", "Mặt giống"] : score >= FACE_OK ? ["ok", "Mặt tạm"] : ["bad", "Mặt lệch"];
  return h("span", { class: `face-badge ${cls}`, title: `Điểm giống mặt ${score.toFixed(2)} (từ 0.30 là giống)`, text });
}

// one clip of a quick / batch / remake batch rendered again (the face check starts over)
export async function redoClip(batch, job) {
  try { await api(`/api/batches/${encodeURIComponent(batch)}/redo`, { job }); toast("Đang dựng lại clip này"); }
  catch (e) { toast(e.message, true); }
}

export function workingTile(job) {
  const waiting = job.status === "pending";
  const frame = h("div", { class: "tile-frame developing" + (waiting ? " waiting" : ""), "data-aspect": job.aspect },
    h("span", { class: "state", text: job.state || (waiting ? "Chờ lượt" : "Muse đang dựng") }),
    h("span", { class: "clock", "data-since": waiting ? "" : (job.submitted_at || ""),
                text: waiting ? "…" : clock(job.submitted_at || Date.now() / 1000) }));
  return h("div", { class: "tile" }, frame, h("p", { text: job.prompt }));
}

export function failedTile(job) {
  const frame = h("div", { class: "tile-frame developing waiting", "data-aspect": job.aspect },
    h("span", { class: "state", text: "Không tạo được" }));
  return h("div", { class: "tile" }, frame,
    h("p", { class: "err", text: shortError(job.error) }));
}

export const shortError = (e) => {
  if (!e) return "Lỗi không rõ";
  if (/模型未生成媒体|仅返回文本/.test(e)) return "Muse từ chối mô tả này. Thử viết khác đi.";
  if (/额度|quota/i.test(e)) return "Hết lượt tạo video, sẽ tự thử lại.";
  if (/超时/.test(e)) return "Muse phản hồi quá lâu.";
  return e.length > 120 ? e.slice(0, 120) + "…" : e;
};

// ---------- player ----------
export function openPlayer(item) {
  const dlg = $("#player");
  const v = $("#player-video");
  v.src = item.url;
  $("#player-prompt").textContent = item.prompt;
  $("#player-meta").textContent = [batchLabel(item.batch || ""), item.seconds ? `${item.seconds.toFixed(1)} giây` : ""]
    .filter(Boolean).join(", ");
  const dl = $("#player-download");
  dl.href = item.url;
  dl.setAttribute("download", `${item.id}.mp4`);
  $("#player-copy").onclick = () => navigator.clipboard.writeText(item.prompt).then(() => toast("Đã chép mô tả"));
  dlg.showModal();
  v.play().catch(() => {});
}
$("#player-close").onclick = () => $("#player").close();
$("#player").addEventListener("close", () => { const v = $("#player-video"); v.pause(); v.removeAttribute("src"); v.load(); });
$("#player").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });


// ---------- character picker (Tạo video, Hàng loạt) ----------
// Library characters as chips. A chip lights up by itself when its name is in the prompt
// ("Lan", "@Lan"): the server recognises the same names and attaches that face.
const escRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// same rule as characters.find_cast: written as a name (same capitals), or "@name" in any case,
// because Vietnamese names are also ordinary words ("ngữ điệu linh hoạt", "thông minh")
const nameRe = (name, flags) => new RegExp(`(^|[^\\p{L}\\p{N}_])${escRe(name)}(?![\\p{L}\\p{N}_])`, flags);
const mentions = (name, text) => nameRe(name, "u").test(text) || nameRe("@" + name, "iu").test(text);
export function castPicker(box, picked, { text = () => "", onChange = () => {}, empty = "" } = {}) {
  let chars = null;
  const named = (c) => c.name.trim().length >= 2 && mentions(c.name.trim(), text() || "");
  const render = () => {
    if (!chars) return;
    for (const id of [...picked]) if (!chars.some((c) => c.id === id)) picked.delete(id);   // deleted since
    box.replaceChildren(...(chars.length ? chars.map((c) => {
      const auto = named(c) && !picked.has(c.id);
      return h("button", { type: "button", class: "cast-option" + (auto ? " auto" : ""),
        "aria-pressed": picked.has(c.id) || auto,
        title: auto ? "Tự nhận vì tên có trong mô tả" : picked.has(c.id) ? "Bấm để bỏ" : "Bấm để giữ mặt nhân vật này",
        onclick: () => { picked.has(c.id) ? picked.delete(c.id) : picked.add(c.id); render(); onChange(); } },
        h("span", { class: "face sm" }, h("img", { src: c.photo_urls?.[0] || c.sheet_url, alt: "" })),
        h("span", { text: c.name + (auto ? " · tự nhận" : "") }));
    }) : [h("a", { class: "hint", href: "#nhan-vat", text: empty || "Chưa có nhân vật. Thêm ở mục Nhân vật để giữ mặt." })]));
  };
  const reload = async () => {
    try { chars = (await api("/api/characters")).characters; } catch { chars = chars || []; }
    render();
  };
  return { render, reload };
}
