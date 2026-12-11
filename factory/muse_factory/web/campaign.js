// Quảng cáo: purpose + tagged references (NV / SP / BC) + idea -> AI shot plan -> Muse images or videos.
import { $, h, api, toast, readImage, takeFiles } from "./core.js";

const ROLES = {
  character: { prefix: "NV", label: "Nhân vật", hint: "mỗi khung một người" },
  product: { prefix: "SP", label: "Sản phẩm / vật liệu", hint: "giữ đúng hình dáng, logo, nhãn" },
  place: { prefix: "BC", label: "Bối cảnh", hint: "nơi diễn ra" },
};
const ROLE_ICONS = {
  character: '<circle cx="12" cy="8" r="3.4"/><path d="M5 20c1.1-3.5 3.8-5.4 7-5.4s5.9 1.9 7 5.4"/>',
  product: '<path d="M4 8.5 12 4l8 4.5v7L12 20l-8-4.5z"/><path d="M4 8.5 12 13l8-4.5M12 13v7"/>',
  place: '<path d="M3 19h18M5 19V9l7-5 7 5v10"/><path d="M10 19v-5h4v5"/>',
};
const PURPOSE_ICONS = {
  "san-pham": '<path d="M5 8h14l-1.2 11H6.2z"/><path d="M9 8V6.5a3 3 0 0 1 6 0V8"/>',
  "thoi-trang": '<path d="M9 4 4 7l2 4 2-1v10h8V10l2 1 2-4-5-3a3 3 0 0 1-6 0z"/>',
  "mang-xa-hoi": '<rect x="4" y="4" width="16" height="16" rx="4"/><circle cx="12" cy="12" r="3.5"/><circle cx="16.8" cy="7.2" r=".6"/>',
  thumbnail: '<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="m10.5 9.5 4 2.5-4 2.5z"/>',
  poster: '<rect x="6" y="3" width="12" height="18" rx="1.5"/><path d="M9 7h6M9 10h4"/><path d="m6 17 4-4 3 3 2-2 3 3"/>',
  concept: '<path d="M12 3a5 5 0 0 1 3 9v2H9v-2a5 5 0 0 1 3-9z"/><path d="M9.5 17h5M10.5 20h3"/>',
  "cau-chuyen": '<path d="M4 5.5C6.5 4.5 9 4.5 12 6c3-1.5 5.5-1.5 8-.5v13c-2.5-1-5-1-8 .5-3-1.5-5.5-1.5-8-.5z"/><path d="M12 6v13.5"/>',
  "mon-an": '<path d="M4 13h16a8 8 0 0 1-16 0z"/><path d="M9 9c0-1.5 1-1.5 1-3M13 9c0-1.5 1-1.5 1-3"/>',
};
const STATUS_TEXT = { queued: "Đang chờ lượt", working: null, failed: "Chưa tạo được", draft: "Chưa tạo" };
// framing the planner assigned to each shot (campaign.FRAMES)
const FRAME_LABELS = {
  hero: "Ảnh chủ đạo", lifestyle: "Khoảnh khắc thật", detail: "Cận chi tiết", flatlay: "Từ trên xuống",
  emotion: "Cảm xúc", pov: "Góc nhìn người dùng", space: "Khoảng trống cho chữ", wide: "Toàn cảnh",
  full: "Toàn thân", three: "Ba phần tư", face: "Gương mặt lớn", turn: "Nhiều tư thế",
  setup: "Mở đầu", turnpoint: "Bước ngoặt", payoff: "Kết",
};
const TOOL_ICONS = {
  redo: '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4v4h4"/>',
  download: '<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>',
  open: '<path d="M14 4h6v6M20 4l-8 8M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  trash: '<path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12"/>',
};
const svg = (paths, cls = "") => {
  const el = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  el.setAttribute("viewBox", "0 0 24 24");
  el.setAttribute("aria-hidden", "true");
  if (cls) el.setAttribute("class", cls);
  el.innerHTML = paths;
  return el;
};
const ratio = (a) => a.replace(":", " / ");

let options = null;
let campaigns = [];
let current = null;
let openId = null;
let characters = [];
let uploadRole = "product";
const form = { purpose: "san-pham", output: "image", seconds: 10, count: 6, text: "none", aspect: "1:1",
               style: "chan-thuc", refs: [], length: 30, product_kind: "" };
const LENGTHS = [10, 20, 30, 40, 50, 60, 90, 120, 180];   // shown even before the server sends its list
const fmtLeft = (sec) => sec < 50 ? "dưới 1 phút" : `khoảng ${Math.round(sec / 60)} phút`;
const fmtLength = (s) => s < 60 ? `${s} giây` : s % 60 ? `${Math.floor(s / 60)} phút ${s % 60}s` : `${s / 60} phút`;
const cards = new Map();      // shot key -> card element
const dirty = new Set();      // shot keys edited since the last save
let saveTimer = 0;
let saving = null;

// ---------------- brief form ----------------
function nextTag(role) {
  const used = new Set(form.refs.filter((r) => r.role === role).map((r) => Number(r.tag.slice(2))));
  let n = 1;
  while (used.has(n)) n += 1;
  return ROLES[role].prefix + n;
}

function setRadio(container, attr, value) {
  container.querySelectorAll(`[data-${attr}]`).forEach((b) => b.setAttribute("aria-checked", b.dataset[attr] === String(value)));
}

function renderForm() {
  $("#qc-purposes").replaceChildren(...options.purposes.map((p) => h("button", {
    type: "button", role: "radio", class: "qc-purpose", "aria-checked": p.key === form.purpose,
    onclick: () => { form.purpose = p.key; renderForm(); },
  }, svg(PURPOSE_ICONS[p.key] || PURPOSE_ICONS["san-pham"]), h("span", { text: p.label }))));
  setRadio($("#qc-output"), "output", form.output);
  const video = form.output === "video";
  $("#qc-length-row").hidden = !video;
  $("#qc-length").replaceChildren(...(options.lengths || LENGTHS).map((s) => h("button", {
    type: "button", role: "radio", "aria-checked": s === form.length, text: fmtLength(s),
    onclick: () => { form.length = s; renderForm(); } })));
  const clips = Math.max(1, Math.round(form.length / 9.5));
  $("#qc-length-help").hidden = !video;
  $("#qc-length-help").textContent = `${clips} cảnh 10 giây dựng song song rồi tự ghép thành một video: hook 3 giây đầu, `
    + "sản phẩm xuất hiện sớm, nhân vật gọi đúng tên sản phẩm, phụ đề đọc được khi tắt tiếng, khung kết kêu gọi mua.";
  $("#qc-count").closest(".qc-row").hidden = video;
  $("#qc-voice").hidden = !video;
  $("#qc-count").value = form.count;
  $("#qc-count").textContent = form.count;
  $("#qc-count-label").textContent = video ? "Số video" : "Số ảnh";
  const kinds = $("#qc-product-kind");
  if (!kinds.options.length) kinds.replaceChildren(h("option", { value: "", text: "Loại: tự nhận từ tên" }),
    ...(options.product_kinds || []).map((k) => h("option", { value: k.key, text: k.label })));
  kinds.value = form.product_kind || "";
  $("#qc-text-row").hidden = video;
  setRadio($("#qc-text"), "text", form.text);
  const aspects = video ? options.video_aspects : options.image_aspects;
  if (!aspects.includes(form.aspect)) form.aspect = aspects[0];
  $("#qc-aspects").replaceChildren(...aspects.map((a) => {
    const [w, hh] = a.split(":").map(Number);
    const k = 18 / Math.max(w, hh);
    return h("button", { type: "button", role: "radio", class: "qc-aspect", "aria-checked": a === form.aspect,
      onclick: () => { form.aspect = a; renderForm(); } },
    h("i", { style: `width:${Math.round(w * k)}px;height:${Math.round(hh * k)}px` }), h("span", { text: a }));
  }));
  $("#qc-styles").replaceChildren(...options.styles.map((st) => h("button", {
    type: "button", role: "radio", "aria-checked": st.key === form.style, text: st.label,
    onclick: () => { form.style = st.key; renderForm(); } })));
  $("#qc-go span").textContent = current && openId ? "Phân tích thành chiến dịch mới" : "Phân tích và lên kịch bản";
  $("#qc-writer").textContent = options.writer === "claude"
    ? "Claude xem ảnh tham chiếu và viết từng cảnh."
    : "Muse viết từng cảnh. Thêm key Claude ở Tài khoản để kịch bản hay hơn.";
  renderRefs();
}

function renderRefs() {
  $("#qc-refs").replaceChildren(...Object.entries(ROLES).map(([role, meta]) => {
    const items = form.refs.filter((r) => r.role === role);
    const zone = h("div", { class: `qc-group qc-${role}` },
      h("div", { class: "qc-group-head" },
        svg(ROLE_ICONS[role]),
        h("strong", { text: meta.label }),
        h("span", { class: "qc-codes", text: `${meta.prefix}1, ${meta.prefix}2…` }),
        h("span", { class: "qc-group-hint", text: meta.hint })),
      h("div", { class: "qc-tiles" },
        ...items.map(refTile),
        h("button", { type: "button", class: "qc-add", onclick: () => { uploadRole = role; $("#qc-file").click(); } },
          svg('<path d="M12 5v14M5 12h14"/>'), h("span", { text: "Tải ảnh" })),
        role === "character" ? h("button", { type: "button", class: "qc-add", onclick: openCharacterPicker },
          svg(ROLE_ICONS.character), h("span", { text: "Từ thư viện" })) : null));
    takeFiles(zone, (files) => upload(role, files), { scope: $("#view-quang-cao") });
    return zone;
  }));
}

function refTile(ref) {
  const remove = () => { form.refs = form.refs.filter((r) => r !== ref); renderRefs(); };
  return h("div", { class: "qc-tile" + (ref.uploading ? " uploading" : "") + (ref.missing ? " missing" : "") },
    h("div", { class: "qc-thumb" },
      ref.thumb ? h("img", { src: ref.thumb, alt: ref.name || ref.tag, loading: "lazy" }) : svg(ROLE_ICONS[ref.role]),
      h("span", { class: `qc-tag qc-tag-${ref.role}`, text: ref.tag }),
      ref.uploading ? h("span", { class: "qc-up" }, h("i", { style: `width:${ref.pct || 0}%` })) : null,
      h("button", { type: "button", class: "qc-x", "aria-label": `Bỏ ${ref.tag}`, text: "×", onclick: remove })),
    h("input", { class: "qc-name", value: ref.name || "", maxlength: "60", "aria-label": `Tên ${ref.tag}`,
      placeholder: ref.role === "product" ? "Tên sản phẩm" : ref.role === "place" ? "Tên nơi" : "Tên",
      oninput: (e) => { ref.name = e.target.value; } }),
    // an uploaded NV photo can be a pet or a mascot object: say so, or Muse turns it into a person
    ref.role === "character" && ref.source === "media" ? h("select", { class: "qc-subject",
      "aria-label": `${ref.tag} là người, con vật hay đồ vật`, onchange: (e) => { ref.subject = e.target.value; } },
      [["", "Tự nhận"], ["nguoi", "Người"], ["con-vat", "Con vật"], ["do-vat", "Đồ vật"]].map(([v, t]) =>
        h("option", { value: v, text: t, selected: (ref.subject || "") === v }))) : null);
}

function upload(role, files) {
  for (const file of files) {
    const ref = { tag: nextTag(role), role, source: "media", id: "", name: "", uploading: true, pct: 0,
                  thumb: URL.createObjectURL(file) };
    form.refs.push(ref);
    const done = (item, err) => {
      ref.uploading = false;
      if (!item) { form.refs = form.refs.filter((r) => r !== ref); toast(`${file.name}: ${err}`, true); }
      else Object.assign(ref, { id: item.id, thumb: item.thumb_url || item.url, name: ref.name });
      renderRefs();
    };
    const send = (body, name) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/media?name=${encodeURIComponent(name)}`);
      xhr.setRequestHeader("X-Studio", "1");
      xhr.upload.onprogress = (e) => {
        if (!e.lengthComputable) return;
        ref.pct = Math.round((e.loaded / e.total) * 100);
        const bars = document.querySelectorAll(".qc-tile.uploading .qc-up i");
        bars.forEach((b) => { if (b.closest(".qc-tile").querySelector(".qc-tag").textContent === ref.tag) b.style.width = `${ref.pct}%`; });
      };
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch { /* non-JSON error page */ }
        xhr.status === 200 ? done(data) : done(null, data.error || `lỗi ${xhr.status}`);
      };
      xhr.onerror = () => done(null, "mất kết nối tới studio");
      xhr.send(body);
    };
    if (file.size > 15 * 1024 * 1024 || !/jpe?g|png|webp/.test(file.type)) {
      readImage(file, 2400).then((url) => fetch(url).then((r) => r.blob()))
        .then((blob) => send(blob, file.name.replace(/\.[^.]+$/, "") + ".jpg"))
        .catch((e) => done(null, e.message));
    } else send(file, file.name);
  }
  renderRefs();
}

async function openCharacterPicker() {
  const dlg = $("#qc-char-picker");
  try { characters = (await api("/api/characters")).characters; } catch (e) { toast(e.message, true); return; }
  const render = () => $("#qc-char-list").replaceChildren(...(characters.length ? characters.map((c) => {
    const chosen = form.refs.some((r) => r.source === "char" && r.id === c.id);
    return h("button", { type: "button", class: "qc-char", "aria-pressed": chosen, onclick: () => {
      if (chosen) form.refs = form.refs.filter((r) => !(r.source === "char" && r.id === c.id));
      else form.refs.push({ tag: nextTag("character"), role: "character", source: "char", id: c.id, name: c.name,
                            thumb: c.sheet_url });
      render(); renderRefs();
    } }, c.sheet_url ? h("img", { src: c.sheet_url, alt: "" }) : svg(ROLE_ICONS.character), h("span", { text: c.name }));
  }) : [h("p", { class: "hint", text: "Chưa có nhân vật. Tạo ở mục Nhân vật trước." })]));
  render();
  dlg.showModal();
}

function brief() {
  return { ...form, idea: $("#qc-idea").value, brand: $("#qc-brand").value, product: $("#qc-product").value,
           product_kind: $("#qc-product-kind").value, voice: $("#qc-voice").value,
           refs: form.refs.map(({ tag, role, source, id, name, subject }) => ({ tag, role, source, id, name, subject })) };
}

function fillForm(c) {
  Object.assign(form, { purpose: c.purpose, output: c.output, seconds: c.seconds, count: c.count, text: c.text,
                        aspect: c.aspect, style: c.style, length: c.length || 30, product_kind: c.product_kind || "",
                        refs: c.refs.map((r) => ({ ...r })) });
  $("#qc-idea").value = c.idea || "";
  $("#qc-brand").value = c.brand || "";
  $("#qc-product").value = c.product || "";
  $("#qc-voice").value = c.voice || "";
  renderForm();
}

function showError(msg) {
  const el = $("#qc-error");
  el.hidden = !msg;
  el.textContent = msg || "";
}

async function submit(e) {
  e.preventDefault();
  if (form.refs.some((r) => r.uploading)) return showError("Chờ ảnh tải lên xong đã.");
  if (!form.refs.length && !$("#qc-idea").value.trim()) return showError("Thêm ảnh tham chiếu hoặc viết ý tưởng.");
  showError("");
  const btn = $("#qc-go");
  btn.disabled = true;
  try {
    const c = await api("/api/campaigns", brief());
    current = c;
    openId = c.id;
    location.hash = `#quang-cao/${c.id}`;   // through the router: keeps state.arg in sync
    await loadList();
    renderBoard();
    $("#qc-board").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) { showError(err.message); }
  finally { btn.disabled = false; }
}

// ---------------- board ----------------
function purposeLabel(key) { return options.purposes.find((p) => p.key === key)?.label || ""; }
function styleLabel(key) { return options.styles.find((s) => s.key === key)?.label || ""; }

function renderRecent() {
  $("#qc-recent").replaceChildren(...campaigns.slice(0, 12).map((c) => h("a", {
    class: "qc-recent-card", href: `#quang-cao/${c.id}`, "aria-current": c.id === openId ? "page" : false },
  c.cover ? h("img", { src: c.cover, alt: "", loading: "lazy" }) : h("span", { class: "qc-recent-icon" },
    svg(PURPOSE_ICONS[c.purpose] || PURPOSE_ICONS["san-pham"])),
  h("span", { class: "qc-recent-text" }, h("strong", { text: c.title }),
    h("small", { text: `${c.count} ${c.output === "video" ? "video" : "ảnh"}` })))));
  $("#qc-recent").hidden = !campaigns.length;
}

function counts(c) {
  const by = { done: 0, working: 0, queued: 0, failed: 0, draft: 0 };
  for (const s of c.shots) by[s.status in by ? s.status : "draft"] += 1;
  return by;
}

function renderBoard() {
  const board = $("#qc-board");
  if (!current) {
    cards.clear();
    board.replaceChildren(h("div", { class: "qc-empty" },
      svg('<rect x="3" y="4" width="18" height="16" rx="2.5"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>'),
      h("strong", { text: "Kết quả hiện ở đây" }),
      h("p", { text: "Chọn mục đích, thêm ảnh tham chiếu, viết ý tưởng rồi bấm Phân tích. AI viết từng cảnh, bạn sửa lại nếu muốn, rồi bấm Tạo." })));
    return;
  }
  const c = current;
  const video = c.output === "video";
  const n = counts(c);
  const left = c.shots.length - n.done;
  const busy = n.working + n.queued;
  $(".qc-layout").classList.toggle("has-shots", c.shots.length > 0);
  let head = board.querySelector(".qc-board-head");
  if (!head || head.dataset.id !== c.id) {
    cards.clear();
    head = h("header", { class: "qc-board-head", "data-id": c.id });
    board.replaceChildren(head, h("div", { class: "qc-overall", hidden: true }), h("div", { class: "qc-note", hidden: true }),
      h("div", { class: "qc-final", hidden: true }), h("div", { class: "qc-shots" }));
  }
  renderOverall(board.querySelector(".qc-overall"), c, n);
  renderFinal(board.querySelector(".qc-final"), c, n);
  const [aw, ah] = c.aspect.split(":").map(Number);
  board.querySelector(".qc-shots").className = `qc-shots ${aw < ah ? "portrait" : aw > ah ? "landscape" : ""}`.trim();
  const unit = video ? "video" : "ảnh";
  head.replaceChildren(
    h("div", { class: "qc-board-title" },
      h("h2", { text: c.title }),
      h("div", { class: "qc-pills" },
        h("span", { class: "qc-pill", text: purposeLabel(c.purpose) }),
        h("span", { class: "qc-pill", text: video ? (c.length ? `Quảng cáo ${fmtLength(c.length)}, ${c.aspect}`
          : `Video ${c.aspect}, ${c.seconds} giây`) : `Ảnh ${c.aspect}` }),
        h("span", { class: "qc-pill", text: styleLabel(c.style) }),
        ...(c.shots.length ? [h("span", { class: "qc-pill strong", text: `${n.done}/${c.shots.length} xong` + (n.failed ? `, ${n.failed} lỗi` : "") })] : []))),
    h("div", { class: "qc-board-actions" },
      h("button", { type: "button", class: "btn primary", disabled: !left || left === busy || c.plan_status === "working" || !c.shots.length,
        onclick: () => render(null),
        text: left && left === busy ? "Đang dựng…" : c.length && video ? (n.done && left ? `Dựng ${left} cảnh còn lại` : left ? `Dựng quảng cáo (${c.shots.length} cảnh)`
          : "Đã dựng đủ cảnh")
          : n.done && left ? `Tạo ${left} ${unit} còn lại` : left ? `${video ? "Dựng" : "Tạo"} ${c.shots.length} ${unit}` : `Đã xong ${c.shots.length} ${unit}` }),
      h("button", { type: "button", class: "btn", onclick: addShot, disabled: c.plan_status === "working", text: "Thêm cảnh" }),
      h("button", { type: "button", class: "btn ghost", onclick: replan, disabled: c.plan_status === "working", text: "Lên lại kịch bản" }),
      h("button", { type: "button", class: "icon-btn danger", onclick: removeCampaign, title: "Xoá chiến dịch",
        "aria-label": "Xoá chiến dịch" }, svg(TOOL_ICONS.trash))));
  const note = board.querySelector(".qc-note");
  if (c.plan_status === "working") {
    note.hidden = false;
    note.className = "qc-note working";
    note.replaceChildren(h("span", { class: "pulse" }), `AI đang xem ${c.refs.length ? "ảnh tham chiếu" : "ý tưởng"} và viết ${c.count} cảnh…`);
  } else if (c.plan_error) {
    note.hidden = false;
    note.className = "qc-note warn";
    note.textContent = c.plan_error;
  } else note.hidden = true;
  const grid = board.querySelector(".qc-shots");
  if (c.plan_status === "working" && !c.shots.length) {
    cards.clear();
    grid.replaceChildren(...Array.from({ length: c.count }, () => h("div", { class: "qc-shot skeleton" },
      h("div", { class: "qc-frame", style: `aspect-ratio:${ratio(c.aspect)}` }), h("div", { class: "qc-shot-body" },
        h("i"), h("i"), h("i")))));
    return;
  }
  if (grid.querySelector(".skeleton")) grid.replaceChildren();
  const keys = new Set(c.shots.map((s) => s.key));
  for (const [key, el] of cards) if (!keys.has(key)) { el.remove(); cards.delete(key); }
  c.shots.forEach((shot, i) => {
    let card = cards.get(shot.key);
    if (!card) { card = shotCard(shot); cards.set(shot.key, card); }
    updateCard(card, shot, i);
    if (grid.children[i] !== card) grid.insertBefore(card, grid.children[i] || null);
  });
}

// ---------------- progress ----------------
// Muse gives no percentage: progress = time spent / the measured median render time (capped below 100 until
// the clip is really in). A one-second ticker moves the bars between two polls.
function progressPct(elapsed, expect) {
  const k = elapsed / Math.max(1, expect);
  return k < 0.9 ? k * 100 : 90 + 8 * (1 - Math.exp(-(k - 0.9) * 3));   // slows down instead of stopping at 100
}

function progressBar(shot, c) {
  if (shot.status === "queued") {
    return h("div", { class: "qc-progress wait", role: "progressbar", "aria-label": "Đang chờ tài khoản" },
      h("div", { class: "qc-track" }, h("i")), h("span", { text: "Chờ tài khoản Muse rảnh" }));
  }
  const bar = h("div", { class: "qc-progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" },
    h("div", { class: "qc-track" }, h("i")), h("span"));
  stamp(bar, shot, c);
  return bar;
}

function stamp(bar, shot, c) {
  bar.dataset.elapsed = shot.elapsed ?? 0;
  bar.dataset.expect = c.expect || (c.output === "video" ? 150 : 75);
  bar.dataset.at = Date.now();
  bar.dataset.verb = c.output === "video" ? "Muse đang dựng" : "Muse đang vẽ";
  tickBar(bar);
}

function tickBar(bar) {
  const elapsed = Number(bar.dataset.elapsed) + (Date.now() - Number(bar.dataset.at)) / 1000;
  const expect = Number(bar.dataset.expect);
  const pct = Math.round(progressPct(elapsed, expect));
  bar.querySelector("i").style.width = `${pct}%`;
  bar.setAttribute("aria-valuenow", String(pct));
  const left = expect - elapsed;
  bar.querySelector("span").textContent = `${bar.dataset.verb} · ${pct}% · ` + (left > 5 ? `còn ${fmtLeft(left)}` : "sắp xong");
}

setInterval(() => document.querySelectorAll(".qc-progress:not(.wait)").forEach(tickBar), 1000);

// Whole campaign: one segment per shot + an honest time left (running ones + queued ones over the free slots).
function renderOverall(box, c, n) {
  const total = c.shots.length;
  const busy = n.working + n.queued;
  box.hidden = !total || !(busy || n.done || n.failed);
  if (box.hidden) return;
  const expect = c.expect || (c.output === "video" ? 150 : 75);
  const running = c.shots.filter((s) => s.status === "working");
  const runLeft = Math.max(0, ...running.map((s) => expect - (s.elapsed || 0)));
  const waves = Math.ceil(n.queued / Math.max(1, c.slots || running.length || 1));
  const eta = busy ? runLeft + waves * expect : 0;
  box.replaceChildren(
    h("div", { class: "qc-overall-bar", role: "img",
      "aria-label": `${n.done} trên ${total} cảnh xong` },
      ...c.shots.map((s) => {
        const seg = h("i", { class: `seg-${s.status || "draft"}`, title: s.title });
        if (s.status === "working") seg.style.setProperty("--fill", `${Math.round(progressPct(s.elapsed || 0, expect))}%`);
        return seg;
      })),
    h("span", { class: "qc-overall-text", text: busy
      ? `${n.done}/${total} cảnh xong · ${n.working} đang dựng${n.queued ? `, ${n.queued} chờ lượt` : ""} · còn ${fmtLeft(eta)}`
      : `${n.done}/${total} cảnh xong` + (n.failed ? ` · ${n.failed} cảnh lỗi, bấm Thử lại trên cảnh đó` : "") }));
}

// The joined ad (long video ads): player + download, or what is happening / what went wrong.
function renderFinal(box, c, n) {
  const ad = c.output === "video" && c.length;
  box.hidden = !ad || !(c.final_url || c.final_status || c.final_error || n.done);
  if (box.hidden) return;
  const sig = `${c.final_url}|${c.final_status}|${c.final_error}|${n.done}|${n.working + n.queued}`;
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  const busy = n.working + n.queued > 0;
  const join = h("button", { type: "button", class: "btn", disabled: busy || !n.done || Boolean(c.final_status),
    text: c.final_url ? "Ghép lại" : "Ghép các cảnh đã xong",
    onclick: async () => { try { current = await api(`/api/campaigns/${c.id}/assemble`, {}); renderBoard(); }
                           catch (e) { toast(e.message, true); } } });
  const [aw, ah] = c.aspect.split(":").map(Number);
  box.replaceChildren(
    h("div", { class: "qc-final-head" },
      h("strong", { text: `Quảng cáo hoàn chỉnh ${fmtLength(c.length)}` }),
      h("span", { class: "qc-final-state", text: c.final_status || (busy ? "Tự ghép khi các cảnh dựng xong" : "") }),
      c.final_url ? h("a", { class: "btn primary", href: c.final_url, download: "", text: "Tải về" }) : null, join),
    c.final_status ? h("div", { class: "qc-progress wait" }, h("div", { class: "qc-track" }, h("i")),
      h("span", { text: "Đang ghép, in phụ đề và nâng 1080p…" })) : null,
    c.final_error ? h("p", { class: "qc-shot-error", text: c.final_error }) : null,
    c.final_url ? h("video", { class: aw < ah ? "portrait" : "", src: c.final_url, controls: true, preload: "metadata",
      playsinline: true }) : null);
}

// Picture first (framing badge + tools on it), then title, headline, references; the prompt folds away.
function shotCard(shot) {
  const card = h("article", { class: "qc-shot", "data-key": shot.key },
    h("div", { class: "qc-frame" },
      h("div", { class: "qc-media" }),
      h("span", { class: "qc-badge" }, h("b"), h("span")),
      h("div", { class: "qc-tools" })),
    h("div", { class: "qc-shot-body" },
      h("div", { class: "qc-shot-head" },
        h("input", { class: "qc-shot-title", maxlength: "60", "aria-label": "Tên cảnh", oninput: edited }),
        h("button", { type: "button", class: "icon-btn qc-del", title: "Bỏ cảnh này", "aria-label": "Bỏ cảnh này",
          onclick: () => removeShot(shot.key) }, svg(TOOL_ICONS.trash))),
      h("input", { class: "qc-headline", maxlength: "80", placeholder: "Tiêu đề in trên ảnh (sửa là in lại ngay)",
        "aria-label": "Tiêu đề in trên ảnh", oninput: edited }),
      h("div", { class: "qc-line", hidden: true },
        h("select", { class: "qc-speaker", "aria-label": "Ai nói", onchange: edited }),
        h("input", { class: "qc-line-text", maxlength: "200", placeholder: "Lời thoại (để trống = không thoại)",
          "aria-label": "Lời thoại", oninput: edited })),
      h("div", { class: "qc-tags" }),
      h("details", { class: "qc-more" },
        h("summary", {}, h("span")),
        h("textarea", { class: "qc-prompt", rows: "6", maxlength: "1500", "aria-label": "Mô tả cảnh cho Muse", oninput: edited })),
      h("p", { class: "qc-shot-error", hidden: true }),
      h("div", { class: "qc-shot-actions" })));
  return card;
}

function edited(e) {
  const card = e.target.closest(".qc-shot");
  dirty.add(card.dataset.key);
  if (e.target.classList.contains("qc-prompt")) card.querySelector(".qc-more summary span").textContent = e.target.value;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, 900);
}

const tool = (icon, label, attrs) => h(attrs.href ? "a" : "button", {
  class: "qc-tool", title: label, "aria-label": label, ...(attrs.href ? {} : { type: "button" }), ...attrs }, svg(TOOL_ICONS[icon]));

function updateCard(card, shot, i) {
  const c = current;
  const video = c.output === "video";
  const badge = card.querySelector(".qc-badge");
  badge.querySelector("b").textContent = String(i + 1);
  badge.querySelector("span").textContent = (shot.beat && options.beats?.[shot.beat]) || FRAME_LABELS[shot.frame] || `Cảnh ${i + 1}`;
  const frame = card.querySelector(".qc-frame");
  const media = card.querySelector(".qc-media");
  frame.style.aspectRatio = ratio(c.aspect);
  const sig = `${shot.status}|${shot.url || ""}`;
  if (frame.dataset.sig !== sig) {
    frame.dataset.sig = sig;
    frame.className = `qc-frame ${shot.status}`;
    if (shot.url && video) {
      media.replaceChildren(h("video", { src: shot.url, controls: true, preload: "metadata", playsinline: true }));
    } else if (shot.url) {
      media.replaceChildren(h("a", { href: shot.url, target: "_blank", rel: "noopener", "aria-label": "Mở ảnh cỡ lớn" },
        h("img", { src: shot.url, alt: shot.title, loading: "lazy" })));
    } else if (shot.status === "working" || shot.status === "queued") {
      media.replaceChildren(progressBar(shot, c));
    } else {
      media.replaceChildren(h("span", { class: "qc-frame-state" }, STATUS_TEXT[shot.status] || "Chưa tạo"));
    }
  } else if (shot.status === "working") {
    const bar = media.querySelector(".qc-progress");
    if (bar) stamp(bar, shot, c);    // fresh elapsed from the server at every poll
  }
  const editing = dirty.has(shot.key) || card.contains(document.activeElement);
  if (!editing) {
    card.querySelector(".qc-shot-title").value = shot.title;
    card.querySelector(".qc-prompt").value = shot.prompt;
    card.querySelector(".qc-more summary span").textContent = shot.prompt;
    card.querySelector(".qc-headline").value = shot.headline || "";
    card.dataset.refs = JSON.stringify(shot.refs || []);
    const who = card.querySelector(".qc-speaker");
    const people = c.refs.filter((r) => r.role === "character");
    who.replaceChildren(h("option", { value: "", text: "Không thoại" }),
      h("option", { value: options.narrator, text: "Giọng đọc" }),
      ...people.map((r) => h("option", { value: r.tag, text: r.name || r.tag })));
    who.value = shot.speaker || "";
    card.querySelector(".qc-line-text").value = shot.line || "";
  }
  card.querySelector(".qc-line").hidden = !(video && shot.beat);
  card.querySelector(".qc-headline").hidden = video || c.text !== "title";
  const chosen = new Set(JSON.parse(card.dataset.refs || "[]"));
  card.querySelector(".qc-tags").replaceChildren(...c.refs.map((r) => h("button", {
    type: "button", class: `qc-chip qc-tag-${r.role}`, "aria-pressed": chosen.has(r.tag),
    title: r.name || r.tag, onclick: () => {
      chosen.has(r.tag) ? chosen.delete(r.tag) : chosen.add(r.tag);
      card.dataset.refs = JSON.stringify([...chosen]);
      dirty.add(shot.key);
      updateCard(card, shot, i);
      clearTimeout(saveTimer);
      saveTimer = setTimeout(save, 600);
    } }, r.thumb ? h("img", { src: r.thumb, alt: "" }) : null, h("span", { text: r.tag }))));
  const err = card.querySelector(".qc-shot-error");
  err.hidden = !shot.error;
  err.textContent = shot.error || "";
  const busy = shot.status === "working" || shot.status === "queued";
  // a finished picture keeps its tools on the picture; an unfinished one gets one clear button
  card.querySelector(".qc-tools").replaceChildren(...(shot.url ? [
    tool("redo", video ? "Dựng lại cảnh này" : "Vẽ lại ảnh này", { disabled: busy, onclick: () => render([shot.key]) }),
    tool("download", "Tải về", { href: shot.url, download: "" }),
    ...(video ? [] : [tool("open", "Mở ảnh cỡ lớn", { href: shot.url, target: "_blank", rel: "noopener" })]),
  ] : []));
  const label = shot.status === "failed" ? "Thử lại" : video ? "Dựng cảnh này" : "Tạo ảnh này";
  card.querySelector(".qc-shot-actions").replaceChildren(...(shot.url || busy ? [] : [
    h("button", { type: "button", class: "btn primary", text: label, onclick: () => render([shot.key]) })]));
}

function collect() {
  return [...$("#qc-board").querySelectorAll(".qc-shot[data-key]")].map((card) => ({
    key: card.dataset.key,
    title: card.querySelector(".qc-shot-title").value,
    prompt: card.querySelector(".qc-prompt").value,
    headline: card.querySelector(".qc-headline").value,
    refs: JSON.parse(card.dataset.refs || "[]"),
    ...(card.querySelector(".qc-line").hidden ? {} : {
      line: card.querySelector(".qc-line-text").value, speaker: card.querySelector(".qc-speaker").value }),
  }));
}

async function save(extra) {
  clearTimeout(saveTimer);
  if (!current) return;
  const shots = extra || collect();
  const sent = new Set(dirty);
  saving = api(`/api/campaigns/${current.id}/save`, { shots });
  try {
    current = await saving;
    sent.forEach((k) => dirty.delete(k));
    renderBoard();
  } catch (e) { toast(e.message, true); }
  finally { saving = null; }
}

async function render(keys) {
  if (!current) return;
  clearTimeout(saveTimer);
  if (saving) await saving.catch(() => {});
  try {
    current = await api(`/api/campaigns/${current.id}/render`, { shots: collect(), keys: keys || [] });
    dirty.clear();
    renderBoard();
  } catch (e) { toast(e.message, true); }
}

async function addShot() {
  const shots = collect();
  const tags = current.refs.map((r) => r.tag);
  shots.push({ title: `Cảnh ${shots.length + 1}`, prompt: `${current.idea || "Mô tả cảnh mới"}. ${tags.join(", ")}`.trim(), refs: tags });
  await save(shots);
  const last = [...cards.values()].pop();
  last?.querySelector(".qc-prompt").focus();
  last?.querySelector(".qc-prompt").select();
}

async function removeShot(key) {
  await save(collect().filter((s) => s.key !== key));
}

async function replan() {
  if (!confirm("AI viết lại toàn bộ cảnh theo phần bên trái. Ảnh và video đã tạo của chiến dịch này sẽ không còn hiện ở đây. Tiếp tục?")) return;
  try {
    current = await api(`/api/campaigns/${current.id}/plan`, brief());
    cards.clear();
    $("#qc-board").replaceChildren();
    renderBoard();
  } catch (e) { toast(e.message, true); }
}

async function removeCampaign() {
  if (!confirm(`Xoá chiến dịch "${current.title}" cùng toàn bộ ảnh của nó?`)) return;
  try {
    await api(`/api/campaigns/${current.id}/delete`, {});
    current = null;
    openId = null;
    location.hash = "#quang-cao";
    await loadList();
    renderBoard();
  } catch (e) { toast(e.message, true); }
}

// ---------------- entry ----------------
async function loadList() {
  const data = await api("/api/campaigns");
  options = data.options;
  campaigns = data.items;
  renderRecent();
}

let wired = false;
function wire() {
  wired = true;
  $("#qc-form").addEventListener("submit", submit);
  $("#qc-output").addEventListener("click", (e) => {
    const b = e.target.closest("[data-output]");
    if (b) { form.output = b.dataset.output; renderForm(); }
  });
  $("#qc-text").addEventListener("click", (e) => {
    const b = e.target.closest("[data-text]");
    if (b) { form.text = b.dataset.text; renderForm(); }
  });
  document.querySelectorAll(".qc-stepper [data-step]").forEach((b) => b.addEventListener("click", () => {
    form.count = Math.max(1, Math.min(options.max_shots, form.count + Number(b.dataset.step)));
    renderForm();
  }));
  $("#qc-file").addEventListener("change", (e) => { upload(uploadRole, [...e.target.files]); e.target.value = ""; });
  $("#qc-brief-toggle").addEventListener("click", (e) => {   // narrow screens: the desk folds under the board
    const open = $(".qc-layout").classList.toggle("desk-open");
    e.currentTarget.setAttribute("aria-expanded", String(open));
  });
  $("#qc-new").addEventListener("click", () => {
    current = null;
    openId = null;
    form.refs = [];
    $("#qc-idea").value = "";
    $("#qc-brand").value = "";
    location.hash = "#quang-cao";
    renderForm(); renderRecent(); renderBoard();
    $("#qc-idea").focus();
  });
}

export async function refreshCampaigns(arg) {
  try {
    if (!options || !wired) await loadList();
    else if (current?.running || current?.plan_status === "working") await loadList();
    if (!wired) { wire(); renderForm(); }
    if (arg && arg !== openId) {
      openId = arg;
      current = await api(`/api/campaigns/${arg}`);
      fillForm(current);
      renderRecent();
    } else if (!arg && openId) {
      openId = null;
      current = null;
      renderRecent();
    } else if (openId && !saving && !dirty.size) {
      current = await api(`/api/campaigns/${openId}`);
    }
  } catch (e) {
    if (openId && /404|Không tìm thấy/.test(e.message)) { openId = null; current = null; location.hash = "#quang-cao"; }
    else toast(e.message, true);
  }
  renderBoard();
}
