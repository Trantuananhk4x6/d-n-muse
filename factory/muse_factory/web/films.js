// Film studio views: characters (multi-angle faces + locked voice) and films
// (bible -> episodes -> scenes, storyboard keyframes, takes, post-production).
import { $, h, api, toast, renderOnce, videoEl, shortError, openPlayer, readImage, takeFiles } from "./core.js";

const STYLE_LABELS = {
  "dien-anh": "Điện ảnh", "phim-ngan-doc": "Drama dọc", "hoat-hinh-3d": "Hoạt hình 3D",
  "anime": "Anime", "co-trang": "Cổ trang", "quang-cao": "Quảng cáo",
};
const SIZES = ["toàn cảnh", "trung cảnh", "cận cảnh", "đặc tả", "qua vai", "góc thấp", "góc cao", "flycam",
  "góc nhìn nhân vật (POV)", "cận đồ vật (insert)", "từ trên xuống"];
const MOVES = ["máy tĩnh", "đẩy vào chậm", "kéo ra", "lia ngang", "đi theo nhân vật", "xoay quanh",
  "cầm tay rung nhẹ", "cẩu lên", "cẩu xuống", "trượt ngang song song (tracking)", "steadicam đi trước nhân vật",
  "đẩy nhanh vào mặt", "đổi tiêu cự (rack focus)", "dolly zoom", "lia nhanh chuyển cảnh (whip pan)"];
const LENSES = ["24mm góc rộng", "35mm", "50mm", "85mm chân dung", "100mm macro", "135mm tele"];
// ---- ad studio
const AD_TONES = [["cam-dong", "Cảm động"], ["hai-huoc", "Hài hước"], ["sang-trong", "Sang trọng"],
                  ["nang-dong", "Năng động"], ["chan-thuc", "Chân thực"]];
const AD_FRAMEWORKS = [["auto", "Muse tự chọn"], ["pas", "Vấn đề–Giải pháp"], ["aida", "AIDA"], ["bab", "Trước–Sau"],
                       ["story", "Kể chuyện cảm xúc"], ["ugc", "Người thật review"], ["demo", "Trình diễn"]];
const AD_SECONDS = [[15, "15s"], [30, "30s"], [45, "45s"], [60, "60s"]];
const AD_VARIANTS = [[1, "1"], [2, "2"], [3, "3"], [5, "5"]];
const BEATS = { hook: "Hook", insight: "Insight", problem: "Vấn đề", solution: "Giải pháp", proof: "Chứng minh",
                benefit: "Lợi ích", cta: "CTA" };
const adScenes = (seconds) => Math.max(2, Math.min(20, Math.round(seconds / 6)));   // mirrors ads.scenes_for
const variantLetter = (i) => String.fromCharCode(65 + i);
const isAd = (f) => f?.kind === "ad";
const TRANSITIONS = [["auto", "Thông minh"], ["fade", "Hoà tan"], ["black", "Mờ đen"], ["slide", "Trượt"], ["cut", "Cắt thẳng"]];
const SUBTITLES = [["burn", "In lên video"], ["file", "File SRT"], ["none", "Không"]];
const LOOK_CHOICES = [["dien-anh", "Điện ảnh ấm"], ["lanh", "Điện ảnh lạnh"], ["tu-nhien", "Tự nhiên"], ["off", "Không chỉnh"]];
const LENGTHS = [[1, "1 phút"], [3, "3 phút"], [5, "5 phút"], [10, "10 phút"], [30, "30 phút"], [60, "1 tiếng"],
                 [120, "2 tiếng"], ["other", "Số phút khác"]];
const SPLITS = [["auto", "Muse tự chia"], ["ep1", "~1 phút/tập"], ["ep2", "~2 phút/tập"], ["ep3", "~3 phút/tập"],
                ["ep5", "~5 phút/tập"], ["custom", "Tự nhập"]];
const SPLIT_MINUTES = { auto: 2, ep1: 1, ep2: 2, ep3: 3, ep5: 5 };
const FREE_SCENES_PER_WEEK = 35;   // ~2-3 % of the weekly allowance per 10 s clip on the Free plan
const SCENE_SECONDS = 9.7;         // a 10 s clip after trims + cross-dissolve
const MAX_TOTAL = 60 * 30;
const form = { style: "dien-anh", aspect: "9:16", cast: new Set(), minutes: 3, split: "auto", accounts: 1, novelMinutes: 2,
               sample: null, genre: "", mode: "idea",
               tone: "chan-thuc", framework: "auto", seconds: 30, variants: 3 };
let productImgs = [];                // data URLs for the ad's product photos
let sampleFolders = [];
let genres = [];

// Mirrors films.plan_length / scene_counts: ~10 s per scene, balanced episodes, max 60 x 30.
function planLength(minutes, epMinutes = 2) {
  const total = Math.min(MAX_TOTAL, Math.max(2, Math.round(minutes * 6)));
  const per = Math.min(30, Math.max(2, Math.round(epMinutes * 6)));
  if (total <= per) return { total, eps: 1, counts: [total] };
  const eps = Math.min(60, Math.ceil(total / per));
  const base = Math.floor(total / eps), extra = total % eps;
  return { total, eps, counts: Array.from({ length: eps }, (_, i) => base + (i < extra ? 1 : 0)) };
}
const span = (counts) => {
  const lo = Math.min(...counts), hi = Math.max(...counts);
  return lo === hi ? `${lo} cảnh` : `${lo}-${hi} cảnh`;
};
const duration = (min) => (min >= 60 ? `${Math.floor(min / 60)} giờ ${Math.round(min % 60) ? `${Math.round(min % 60)} phút` : ""}`.trim()
  : `${Math.max(1, Math.round(min))} phút`);
let characters = [];
let faces = [];                     // data URLs for the new character
const detail = { id: null, dirty: false, sig: "", film: null, open: { bible: false, post: false } };

const hue = (text) => [...text].reduce((a, c) => (a * 31 + c.charCodeAt(0)) % 360, 7);
const poster = (title) => `hsl(${212 + (hue(title) % 14)} 50% ${21 + (hue(title) % 6)}%)`;   // navy shades
const readFile = (file) => new Promise((ok) => { const r = new FileReader(); r.onload = () => ok(r.result); r.readAsDataURL(file); });
const ep2 = (e) => String(e).padStart(2, "0");
const baseJob = (e, sid) => `t${ep2(e)}-${sid}`;
const post = async (path, body = {}, okMsg) => {
  try { const r = await api(path, body); if (okMsg) toast(okMsg); return r; }
  catch (e) { toast(e.message, true); return null; }
};
const svg = (d) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true"); s.innerHTML = d; return s; };
const ICON = {
  up: '<path d="m6 15 6-6 6 6"/>', down: '<path d="m6 9 6 6 6-6"/>', x: '<path d="M6 6l12 12M18 6 6 18"/>',
  frame: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m21 16-5-5-8 8"/>',
  redo: '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4v4h4"/>', plus: '<path d="M12 5v14M5 12h14"/>',
  voice: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
};
const tool = (icon, label, onclick, extra = {}) =>
  h("button", { class: "icon-btn sm tool", type: "button", title: label, "aria-label": label, onclick, ...extra }, svg(ICON[icon]));

function upload(path, file, okMsg) {        // raw body upload (music), like samples.js
  return new Promise((ok) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", path);
    xhr.setRequestHeader("X-Studio", "1");
    xhr.onloadend = () => {
      let msg = "";
      try { msg = JSON.parse(xhr.responseText).error || ""; } catch { /* not json */ }
      if (xhr.status === 200) { toast(okMsg); ok(true); } else { toast(msg || "Tải lên lỗi", true); ok(false); }
    };
    xhr.send(file);
  });
}

// ---------- characters ----------
async function loadCharacters() {
  try { characters = (await api("/api/characters")).characters; } catch { characters = []; }
  return characters;
}

function face(c, size = "") {
  const src = c.photo_urls?.[0] || c.sheet_url;   // the real photo is the face; angles are Muse redrawings
  return h("span", { class: `face ${size}`, title: c.name },
    src ? h("img", { src, alt: "", loading: "lazy" }) : c.name.charAt(0));
}

const charPost = async (c, verb, body, msg) => { const r = await post(`/api/characters/${c.id}/${verb}`, body, msg); refreshCharacters(true); return r; };

const KINDS = [["nguoi", "Người"], ["con-vat", "Con vật"], ["do-vat", "Đồ vật"]];
const KIND_LABEL = Object.fromEntries(KINDS);

// SFace cosine from faceqc: >= 0.36 same person (faces.MATCH), >= 0.28 close (faces.LOOSE)
const likeness = (s) => s == null ? null : s >= 0.5 ? ["Rất giống", "good", "✓"] : s >= 0.36 ? ["Giống", "good", "✓"]
  : s >= 0.28 ? ["Hơi khác", "ok", "~"] : ["Không giống, không dùng làm mẫu", "bad", "✕"];

function faceSection(c) {
  const f = c.face || {};
  if (f.status === "offline") return h("p", { class: "face-note", text: "Bộ kiểm tra khuôn mặt chưa chạy, chưa phân tích được ảnh." });
  if (f.status === "no-face") return h("p", { class: "face-note", text: "Không thấy mặt người trong ảnh: giữ nguyên ảnh gốc (con vật, đồ vật vẫn dùng được)." });
  if (!f.human) return null;
  const pick = f.candidates?.length ? h("div", { class: "face-pick" },
    h("span", { text: `Ai là ${c.name}? Bấm đúng mặt:` }),
    h("div", { class: "face-cands" }, f.candidates.map((x) => h("button", { type: "button", class: "face-cand",
      "aria-pressed": x.chosen, title: `Ảnh ${x.photo + 1}`,
      onclick: () => !x.chosen && charPost(c, "analyze", { photo: x.photo, face: x.face }, `Đã chọn khuôn mặt của ${c.name}`) },
      h("img", { src: x.url, alt: `Khuôn mặt trong ảnh ${x.photo + 1}`, loading: "lazy" }))))) : null;
  const tips = (f.warnings || []).map((w) => h("li", { text: w }));
  return h("div", { class: "face-box" },
    tips.length ? h("ul", { class: "face-tips" }, tips) : h("p", { class: "face-note ok", text: "Đã cắt riêng khuôn mặt từ ảnh gốc để giữ đúng mặt." }),
    pick);
}

// sheet_progress: "" (face analysis, start), "i/n" (i angles drawn), "i/n: note" (angle i drawn again),
// anything else = a wait message from the Muse lane
function angleProgress(c) {
  const m = /^(\d+)\/(\d+)(?::\s*(.+))?$/.exec(c.sheet_progress || "");
  if (!m) return { pct: null, text: c.sheet_progress || "Đang phân tích khuôn mặt trong ảnh" };
  const [i, n, note] = [Number(m[1]), Number(m[2]), m[3]];
  const done = note ? i - 1 : i;
  const text = note ? `Góc ${i}/${n}: ${note}` : done >= n ? "Đang lưu các góc" : `Muse đang vẽ góc ${done + 1}/${n}`;
  return { pct: Math.round((done / n) * 100), text };
}

function paintProgress(el, c) {
  const p = angleProgress(c);
  el.querySelector(".char-progress-text").textContent = p.text;
  el.querySelector(".char-progress-pct").textContent = p.pct == null ? "" : `${p.pct}%`;
  el.querySelector(".char-progress-track").classList.toggle("indeterminate", p.pct == null);
  el.querySelector(".char-progress-track i").style.width = p.pct == null ? "" : `${Math.max(p.pct, 4)}%`;
  if (p.pct == null) el.removeAttribute("aria-valuenow"); else el.setAttribute("aria-valuenow", String(p.pct));
}

function progressBar(c) {
  const el = h("div", { class: "char-progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100",
      "aria-label": `Tiến độ vẽ góc của ${c.name}`, "data-cid": c.id },
    h("div", { class: "char-progress-head" }, h("span", { class: "char-progress-text" }), h("b", { class: "char-progress-pct" })),
    h("div", { class: "char-progress-track" }, h("i")));
  paintProgress(el, c);
  return el;
}

// clicking a thumbnail shows it in the big portrait; kept per character across re-renders
const viewing = new Map();   // character id -> image url shown large

function showLarge(c, img) {
  const card = document.querySelector(`.char-card[data-cid="${CSS.escape(c.id)}"]`);
  if (!card) return;
  const again = viewing.get(c.id) === img.url;
  if (again) viewing.delete(c.id); else viewing.set(c.id, img.url);
  const big = card.querySelector(".char-portrait > img");
  if (big) {
    big.src = again ? big.dataset.cover : img.url;
    big.alt = again ? `Chân dung ${c.name}` : `${c.name}: ${img.label}`;
  }
  card.querySelectorAll(".strip-view").forEach((b) => b.setAttribute("aria-pressed", String(!again && b.dataset.url === img.url)));
}

function refThumb(c, img, removable) {
  const score = likeness(img.score);
  return h("li", { class: (img.angle ? "angle" : img.crop ? "crop" : "") + (img.drift ? " drift" : ""),
                   title: img.drift ? "Góc này vẽ lệch mặt so với ảnh gốc nên không được dùng để giữ mặt" : null },
    h("button", { type: "button", class: "strip-view", "data-url": img.url, "aria-label": `Xem lớn ${img.label}`,
      "aria-pressed": String(viewing.get(c.id) === img.url), onclick: () => showLarge(c, img) },
      h("img", { src: img.url, alt: "", loading: "lazy" })),
    h("span", { text: img.drift ? `${img.label} · lệch` : img.label }),
    score ? h("em", { class: `match ${score[1]}`, title: `${score[0]} (điểm ${img.score})`, "aria-label": score[0],
      text: score[2] }) : null,
    img.drift && !c.busy ? h("button", { type: "button", class: "strip-redo", "aria-label": `Vẽ lại góc ${img.label}`,
      onclick: () => charPost(c, "angles", { views: [img.view] }, `Muse đang vẽ lại góc ${img.label}`) }, "↻") : null,
    removable ? h("button", { type: "button", class: "strip-x", "aria-label": `Xoá ảnh ${img.label}`,
      onclick: () => confirm("Xoá ảnh này?") && charPost(c, "image-delete", { name: img.name }, "Đã xoá ảnh") }, "×") : null);
}

const openDetails = new Set();   // cards re-render on every change: keep "Loại, ngoại hình & giọng nói" open

function characterCard(c) {
  const images = c.images || [];
  const angles = images.filter((i) => i.angle);
  const sources = images.filter((i) => !i.angle);
  const state = c.sheet_status === "failed" ? "Chưa vẽ được góc, thử lại"
    : c.angles_stale ? `Ảnh góc vẽ chưa đúng loại ${KIND_LABEL[c.kind]?.toLowerCase() || ""}, nên vẽ lại`.trim()
    : angles.length ? `Đã có ${angles.length} góc` : "Mới có ảnh gốc, chưa vẽ góc";
  const addInput = h("input", { type: "file", accept: "image/*", multiple: true, hidden: true,
    onchange: async (e) => {
      let photos = [];
      try { photos = await Promise.all([...e.target.files].slice(0, 8).map((f) => readImage(f))); }
      catch (err) { toast(err.message, true); }
      e.target.value = "";
      if (photos.length) charPost(c, "photos", { photos }, "Đã thêm ảnh");
    } });
  const voiceInput = h("input", { type: "file", accept: "audio/*", hidden: true,
    onchange: async (e) => {
      const f = e.target.files[0]; e.target.value = "";
      if (f) charPost(c, "voice", { voice: await readFile(f) }, `Đã khoá giọng cho ${c.name}`);
    } });
  const desc = h("textarea", { class: "char-desc", rows: 2, "aria-label": "Ngoại hình, trang phục",
    placeholder: "Ngoại hình, trang phục", text: c.description || "",
    onchange: (e) => charPost(c, "save", { description: e.target.value }, "Đã lưu") });
  const kindSel = h("select", { class: "char-kind", "aria-label": `${c.name} là người, con vật hay đồ vật`,
    onchange: (e) => charPost(c, "save", { kind: e.target.value },
      "Đã đổi loại. Bấm Vẽ lại các góc để ảnh tham chiếu đúng loại") },
    KINDS.map(([v, t]) => h("option", { value: v, text: t, selected: (c.kind || "nguoi") === v })));
  const voiceDesc = h("input", { class: "char-voice-desc", "aria-label": "Mô tả giọng", value: c.voice_desc || "",
    placeholder: "Giọng nữ trầm, miền Bắc…", onchange: (e) => charPost(c, "save", { voice_desc: e.target.value }, "Đã lưu") });
  // the front view Muse drew (when it still looks like the person), else the clean bust crop, else a photo
  const front = angles.find((i) => i.view === "chinh-dien" && !i.drift);
  const cover = front?.url || images.find((i) => i.crop && i.name.startsWith("vai-"))?.url || c.photo_urls?.[0] || c.sheet_url;
  const details = h("details", { class: "char-more", open: openDetails.has(c.id),
    ontoggle: (e) => e.target.open ? openDetails.add(c.id) : openDetails.delete(c.id) },
    h("summary", {}, h("span", { text: "Loại, ngoại hình & giọng nói" }),
      h("em", { class: c.voice_url ? "on" : "", text: c.voice_url ? "Giọng đã khoá" : "Chưa khoá giọng" })),
    h("label", { class: "char-kind-row" }, h("span", { text: "Nhân vật là" }), kindSel),
    desc,
    h("section", { class: "voice", "aria-label": "Giọng nói" },
      h("div", { class: "voice-head" }, svg(ICON.voice), h("strong", { text: c.voice_url ? "Giọng đã khoá" : "Chưa khoá giọng" }),
        c.voice_from ? h("span", { text: c.voice_from }) : null),
      c.voice_url ? h("audio", { src: c.voice_url, controls: true, preload: "none" }) : null,
      voiceDesc,
      h("div", { class: "char-actions" },
        h("label", { class: "btn sm" }, voiceInput, c.voice_url ? "Đổi giọng mẫu" : "Tải giọng mẫu"),
        c.voice_url ? h("button", { class: "btn sm ghost", type: "button", text: "Bỏ giọng",
          onclick: () => charPost(c, "voice", { clear: true }, "Đã bỏ giọng mẫu") }) : null)));
  const picked = images.find((i) => i.url === viewing.get(c.id));
  if (!picked) viewing.delete(c.id);   // that picture was deleted or redrawn
  return h("article", { class: "char-card" + (c.busy ? " busy" : ""), "data-cid": c.id },
    h("div", { class: "char-portrait" + (c.busy ? " learning" : "") },
      cover || picked ? h("img", { src: picked?.url || cover, "data-cover": cover || "", loading: "lazy",
        alt: picked ? `${c.name}: ${picked.label}` : `Chân dung ${c.name}` }) : null,
      c.kind && c.kind !== "nguoi" ? h("span", { class: `char-kind-badge k-${c.kind}`, text: KIND_LABEL[c.kind] }) : null,
      h("div", { class: "char-caption" },
        h("span", { class: "char-name", text: c.name }),
        c.busy ? progressBar(c) : null)),
    h("div", { class: "char-body" },
      c.busy ? null : h("div", { class: "char-state" + (c.sheet_status === "failed" ? " bad" : c.angles_stale ? " warn"
        : angles.length ? " ok" : ""),
        text: c.sheet_status === "failed" && c.sheet_error ? `${state}: ${c.sheet_error}` : state }),
      angles.length ? h("div", { class: "char-refs" },
        h("h4", { text: "Các góc Muse vẽ" }),
        h("ul", { class: "char-strip char-angles", "aria-label": "Các góc Muse vẽ" },
          angles.map((img) => refThumb(c, img, images.length > 1)))) : null,
      sources.length ? h("div", { class: "char-refs" },
        h("h4", { text: "Ảnh gốc và mặt cắt riêng" }),
        h("ul", { class: "char-strip char-sources", "aria-label": "Ảnh gốc và mặt cắt riêng" },
          sources.map((img) => refThumb(c, img, images.length > 1)))) : null,
      h("div", { class: "char-actions" },
        h("button", { class: "btn sm primary", type: "button", disabled: c.busy,
          text: c.sheet_status === "failed" ? "Thử lại" : angles.length ? "Vẽ lại các góc" : "Tạo nhiều góc",
          onclick: () => charPost(c, "angles", {}, "Muse đang vẽ các góc; góc nào chưa giống sẽ tự vẽ lại") }),
        h("label", { class: "btn sm" }, addInput, "Thêm ảnh"),
        h("button", { class: "btn sm ghost", type: "button", text: "Phân tích lại mặt", disabled: c.busy,
          onclick: () => charPost(c, "analyze", {}, "Đã phân tích lại ảnh") })),
      faceSection(c),
      (c.kind || "nguoi") === "nguoi" ? h("label", { class: "char-consent" },
        h("input", { type: "checkbox", checked: !!c.face_consent,
          onchange: (e) => charPost(c, "save", { face_consent: e.target.checked },
            e.target.checked ? "Đã cho phép ghép mặt thật" : "Đã tắt ghép mặt thật") }),
        h("span", { text: "Tôi có quyền dùng khuôn mặt này (cho phép ghép mặt thật vào video)" })) : null,
      details,
      h("div", { class: "char-foot" },
        h("button", { class: "btn sm ghost char-delete", type: "button", text: "Xoá nhân vật",
          onclick: async () => { if (confirm(`Xoá nhân vật ${c.name}?`)) charPost(c, "delete", {}, "Đã xoá"); } }))));
}

export async function refreshCharacters(force = false) {
  const list = await loadCharacters();
  const box = $("#characters");
  if (force) box.dataset.sig = "";
  // typing in a field: keep the card as it is (a focused button must not freeze the progress bar)
  if (!force && document.activeElement?.closest?.("#characters")
      && document.activeElement.matches("textarea, select, input:not([type=file])")) return;
  const fresh = renderOnce(box, JSON.stringify(list.map((c) => [c.id, c.sheet_status, c.busy, c.sheet_url,
    (c.images || []).map((i) => [i.url, i.score]), c.voice_url, c.voice_from, c.description, c.voice_desc, c.kind,
    c.angles_stale, c.face, c.face_consent])), () => list.length
    ? list.map(characterCard)
    : [h("div", { class: "empty" }, h("strong", { text: "Chưa có nhân vật" }),
        "Thêm ảnh gương mặt, Muse vẽ thêm các góc và giữ đúng mặt trong mọi cảnh.")]);
  if (!fresh) {   // progress moves every few seconds: update the bars, keep audio and open panels as they are
    for (const c of list) {
      const el = c.busy && box.querySelector(`.char-progress[data-cid="${c.id}"]`);
      if (el) paintProgress(el, c);
    }
  }
}

function renderFaceSlots() {
  $("#face-slots").replaceChildren(...faces.map((src, i) => h("span", { class: "face-slot" },
    h("img", { src, alt: `Ảnh ${i + 1}` }),
    h("button", { type: "button", "aria-label": "Bỏ ảnh", text: "×",
      onclick: (e) => { e.preventDefault(); faces.splice(i, 1); renderFaceSlots(); } }))));
}

$("#new-char-btn").addEventListener("click", () => {
  faces = []; renderFaceSlots(); $("#char-form").reset(); kindHint(); $("#char-dialog").showModal();
});
// "Tự nhận": show what the server will decide while the user types, so a cat is never silently a person
let hintTimer = 0;
async function kindHint() {
  const form = $("#char-form"), out = $("#char-kind-hint");
  if (form.elements.kind.value) { out.textContent = ""; return; }
  const name = form.elements.name.value.trim(), description = form.elements.description.value.trim();
  if (!name && !description) { out.textContent = ""; return; }
  try {
    const r = await api("/api/kind-guess", { name, description });
    out.textContent = `Sẽ nhận là: ${r.label}. Sai thì chọn lại ở trên.`;
  } catch { out.textContent = ""; }
}
for (const field of ["name", "description", "kind"]) {
  $("#char-form").elements[field].addEventListener("input", () => { clearTimeout(hintTimer); hintTimer = setTimeout(kindHint, 300); });
}
async function addFaces(files) {
  if (faces.length >= 8) { toast("Tối đa 8 ảnh gương mặt", true); return; }
  for (const f of [...files].slice(0, 8 - faces.length)) {
    try { faces.push(await readImage(f)); } catch (err) { toast(err.message, true); }
    renderFaceSlots();   // show each photo as soon as it is ready
  }
}
$("#face-input").addEventListener("change", (e) => { addFaces(e.target.files); e.target.value = ""; });
takeFiles($(".face-drop"), addFaces, { scope: $("#char-dialog") });
takeFiles($("#voice-input").closest("label"), (files) => {
  const dt = new DataTransfer(); dt.items.add(files[0]); $("#voice-input").files = dt.files;
  toast(`Đã chọn giọng mẫu ${files[0].name}`);
}, { scope: $("#voice-input").closest("label"), accept: "audio/" });
$("#char-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  if (!faces.length) { toast("Thêm ít nhất 1 ảnh nhân vật", true); return; }
  const voiceFile = $("#voice-input").files[0];
  const btn = e.submitter; btn.disabled = true;
  const res = await post("/api/characters", { name: fd.get("name"), description: fd.get("description"), kind: fd.get("kind"),
    voice_desc: fd.get("voice_desc"), voice: voiceFile ? await readFile(voiceFile) : null,
    consent: fd.get("consent") === "on", photos: faces }, "Đã tạo nhân vật. Muse đang vẽ các góc.");
  btn.disabled = false;
  if (res) { $("#char-dialog").close(); refreshCharacters(true); }
});

// ---------- film list ----------
function filmCard(f) {
  const c = f.counts;
  const status = f.script_status === "writing" ? (f.script_step || "Đang viết kịch bản")
    : f.script_status === "failed" ? "Viết kịch bản lỗi"
    : f.running ? `Đang dựng ${c.done}/${f.total_scenes} cảnh`
    : f.full ? "Trọn bộ đã xong"
    : f.rendered && c.done === f.total_scenes ? "Đã xong"
    : f.rendered ? `${c.done}/${f.total_scenes} cảnh` : "Sẵn sàng dựng";
  const pct = f.total_scenes ? (c.done / f.total_scenes) * 100 : 0;
  return h("a", { class: "film-card", href: `#phim/${f.id}` },
    h("div", { class: "film-poster", style: `background:${poster(f.title)}` },
      f.cover ? videoEl(f.cover) : f.still ? h("img", { class: "poster-still", src: f.still, alt: "", loading: "lazy" }) : null,
      h("span", { class: "poster-title", text: f.title })),
    h("div", { class: "film-meta" },
      h("strong", { text: f.title }),
      h("span", { text: isAd(f)
        ? ["Quảng cáo", `${f.episodes_planned} phiên bản`, `${f.ad?.seconds || 30}s`].join(", ")
        : [f.genre_label, STYLE_LABELS[f.style], `${f.episodes_planned} tập`,
           duration(f.episodes_planned * f.scenes_per_episode / 6)].filter(Boolean).join(", ") }),
      h("span", { class: "film-status" + (f.running || f.script_status === "writing" ? " live" : ""), text: status }),
      f.rendered ? h("div", { class: "bar" }, h("span", { class: "d", style: `width:${pct}%` })) : null));
}

async function refreshFilmList() {
  let films = [];
  try { const r = await api("/api/films"); films = r.films; genres = r.genres || genres; } catch (e) { toast(e.message, true); }
  renderOnce($("#films"), JSON.stringify(films.map((f) => [f.id, f.script_status, f.script_step, f.episodes.length, f.counts, f.running, f.cover, f.still, f.full])),
    () => films.length ? films.map(filmCard)
      : [h("div", { class: "empty" }, h("strong", { text: "Chưa có phim nào" }),
          "Tạo nhân vật trước, rồi bấm Phim mới. Muse lập dàn ý, viết từng tập, chia cảnh sẵn để dựng.")]);
}

export async function refreshFilms(id) {
  $("#films-list").hidden = Boolean(id);
  $("#film-detail").hidden = !id;
  if (id) return refreshDetail(id);
  detail.id = null;
  return refreshFilmList();
}

// ---------- new film dialog ----------
function chips(box, items, current, set) {
  box.replaceChildren(...items.map(([k, label]) => h("button", { type: "button", class: "chip", "aria-pressed": current === k,
    text: label, onclick: () => { set(k); renderFilmForm(); } })));
}

function renderFilmForm() {
  document.querySelectorAll("#film-mode [data-mode]").forEach((b) => b.setAttribute("aria-checked", b.dataset.mode === form.mode));
  const ad = form.mode === "ad";
  $("#idea-field").hidden = form.mode !== "idea";
  $("#script-field").hidden = form.mode !== "script";
  $("#novel-block").hidden = form.mode !== "novel";
  $("#length-block").hidden = form.mode !== "idea";
  chips($("#novel-minutes-chips"), NOVEL_MINUTES, form.novelMinutes, (k) => { form.novelMinutes = k; novelPreview(); });
  $("#ad-block").hidden = !ad;
  $("#genre-field").hidden = ad;
  $("#title-label").textContent = ad ? "Tên quảng cáo (tuỳ chọn)" : "Tên phim";
  $("#film-form").elements.title.placeholder = ad ? "Để trống: Quảng cáo + tên sản phẩm" : "Hẹn ước dưới mưa";
  $("#film-submit").textContent = ad ? "Viết quảng cáo" : form.mode === "script" ? "Chia cảnh kịch bản"
    : form.mode === "novel" ? "Chuyển thể truyện" : "Viết kịch bản";
  chips($("#ad-tone-chips"), AD_TONES, form.tone, (k) => { form.tone = k; });
  chips($("#ad-framework-chips"), AD_FRAMEWORKS, form.framework, (k) => { form.framework = k; });
  chips($("#ad-seconds-chips"), AD_SECONDS, form.seconds, (k) => { form.seconds = k; });
  chips($("#ad-variant-chips"), AD_VARIANTS, form.variants, (k) => { form.variants = k; });
  renderProducts();
  const per = adScenes(form.seconds);
  $("#ad-estimate").textContent = `${form.variants} phiên bản × ~${per} cảnh = ${form.variants * per} lượt video Muse.`;
  chips($("#genre-chips"), [["", "Tự do"], ...genres.map((g) => [g.key, g.label])], form.genre, (k) => { form.genre = k; });
  chips($("#style-chips"), Object.entries(STYLE_LABELS), form.style, (k) => { form.style = k; });
  document.querySelectorAll("#film-frames .frame").forEach((b) => b.setAttribute("aria-checked", b.dataset.aspect === form.aspect));
  chips($("#sample-chips"), [[null, "Không"], ...sampleFolders.map((f) => [f.id, f.name])], form.sample,
    (k) => { form.sample = k; $("#follow-row").hidden = !k; });
  $("#follow-row").hidden = !form.sample;
  chips($("#length-chips"), LENGTHS, form.minutes, (k) => { form.minutes = k; });
  chips($("#split-chips"), SPLITS, form.split, (k) => { form.split = k; });
  const custom = form.split === "custom";
  $("#minutes-field").hidden = custom || form.minutes !== "other";
  $("#length-chips").closest(".field").hidden = custom;   // with "Tự nhập" the length comes from the two numbers
  $("#custom-length").hidden = !custom;
  renderEstimate();
  $("#cast-pick").replaceChildren(...(characters.length ? characters.map((c) =>
    h("button", { type: "button", class: "cast-option", "aria-pressed": form.cast.has(c.id),
      onclick: () => { form.cast.has(c.id) ? form.cast.delete(c.id) : form.cast.add(c.id); renderFilmForm(); } },
      face(c, "sm"), h("span", { text: c.name })))
    : [h("a", { class: "link", href: "#nhan-vat", text: "Tạo nhân vật trước",
        onclick: () => $("#film-dialog").close() })]));
}
function wantedMinutes() {
  const fd = new FormData($("#film-form"));
  if (form.minutes !== "other") return Number(form.minutes);
  return Math.min(300, Math.max(1, Number(fd.get("minutes")) || 1));
}

function currentPlan() {
  const fd = new FormData($("#film-form"));
  if (form.split === "custom") {
    const eps = Math.min(60, Math.max(1, Math.round(Number(fd.get("episodes")) || 1)));
    const per = Math.min(30, Math.max(2, Math.round(Number(fd.get("scenes")) || 2)));
    return { total: eps * per, eps, counts: Array(eps).fill(per) };
  }
  return planLength(wantedMinutes(), SPLIT_MINUTES[form.split] || 2);
}

function renderEstimate() {
  const plan = currentPlan();
  const workers = Math.max(1, form.accounts);
  const filmMin = (plan.total * SCENE_SECONDS) / 60;
  const lines = [];
  const warn = [];
  lines.push(`Tổng ${plan.total} cảnh × ~10 giây ≈ ${duration(filmMin)} phim.`);
  if (form.split === "auto") {
    lines.push(`Chia tập: Muse tự chọn theo nhịp truyện, dự kiến khoảng ${plan.eps} tập (mỗi tập 1-3 phút, tập cao trào có thể dài hơn).`);
  } else {
    const perMin = Math.max(...plan.counts) * SCENE_SECONDS / 60;
    lines.push(`Chia tập: ${plan.eps} tập, mỗi tập ${span(plan.counts)} (${perMin < 1 ? "dưới 1 phút" : `~${duration(perMin)}`}).`);
    if (perMin > 3.1 && form.aspect === "9:16") warn.push("Tập dài hơn 3 phút: TikTok/Reels dễ mất người xem; YouTube thì ổn.");
  }
  if (Math.round(wantedMinutes() * 6) > MAX_TOTAL && form.split !== "custom") {
    warn.push("Vượt giới hạn 5 giờ (1.800 cảnh) của một phim: đã cắt còn 5 giờ. Phim dài hơn thì tách thành nhiều phim.");
  }
  const weeks = Math.ceil(plan.total / (FREE_SCENES_PER_WEEK * workers));
  lines.push(`Cần ${plan.total} lượt video Muse. Gói Free khoảng ${FREE_SCENES_PER_WEEK} lượt/tuần mỗi tài khoản → `
    + (weeks <= 1 ? `xong trong 1 tuần với ${workers} tài khoản.`
      : `khoảng ${weeks} tuần với ${workers} tài khoản (Studio tự chạy tiếp mỗi khi có lượt mới). Gói Power/Maximum hoặc thêm tài khoản sẽ nhanh hơn.`));
  lines.push(`Nếu đủ lượt: máy dựng khoảng ${duration((plan.total * 2) / Math.min(2, workers + 1))}`
    + `${$("#film-form").elements.chain?.checked ? " (liền mạch nên các cảnh trong một tập dựng lần lượt)" : ""}.`);
  lines.push(`Ổ đĩa cần khoảng ${plan.total * 10 >= 1000 ? `${(plan.total * 10 / 1000).toFixed(1)} GB` : `${plan.total * 10} MB`}.`);
  if (weeks > 1) warn.unshift(`Gói Free chỉ dựng được khoảng ${FREE_SCENES_PER_WEEK * workers} cảnh mỗi tuần.`);
  const el = $("#length-estimate");
  el.replaceChildren(...lines.map((text) => h("li", { text })), ...warn.map((text) => h("li", { class: "warn-line", text })));
  el.classList.toggle("warn", warn.length > 0);
}
$("#film-form").addEventListener("input", (e) => { if (e.target.type === "number" || e.target.name === "chain") renderEstimate(); });
$("#film-form").addEventListener("change", (e) => {   // the tail option only matters with chaining
  if (e.target.name === "chain") $("#film-form").elements.chain_tail.disabled = !e.target.checked;
});

function renderProducts() {
  $("#product-strip").replaceChildren(...productImgs.map((src, i) => h("span", { class: "product-slot" },
    h("img", { src, alt: `Ảnh sản phẩm ${i + 1}` }),
    h("button", { type: "button", "aria-label": "Bỏ ảnh", text: "×",
      onclick: (e) => { e.preventDefault(); productImgs.splice(i, 1); renderProducts(); } }))));
  $(".product-add", $("#ad-block")).hidden = productImgs.length >= 4;
}
async function addProducts(files) {
  for (const f of [...files].slice(0, 4 - productImgs.length)) {
    try { productImgs.push(await readImage(f)); } catch (err) { toast(err.message, true); }
    renderProducts();
  }
}
$("#product-input").addEventListener("change", (e) => { addProducts(e.target.files); e.target.value = ""; });
takeFiles($(".product-add", $("#ad-block")), addProducts, { scope: $("#film-dialog") });
document.querySelectorAll("#film-mode [data-mode]").forEach((b) =>
  b.addEventListener("click", () => {
    const was = form.mode;
    form.mode = b.dataset.mode;
    // ads look best in the clean commercial grade; switch back when leaving ad mode untouched
    if (form.mode === "ad" && form.style === "dien-anh") form.style = "quang-cao";
    else if (was === "ad" && form.mode !== "ad" && form.style === "quang-cao") form.style = "dien-anh";
    renderFilmForm();
  }));
// ---- novel adaptation: pasted text or a file, previewed (chapters, episodes, minutes) before any Muse call
const NOVEL_MINUTES = [[1, "1 phút"], [2, "2 phút"], [3, "3 phút"], [5, "5 phút"]];
let novelFile = null;   // {name, data} as a data URL
let novelTimer = 0;
function novelBody() {
  const text = String($("#film-form").elements.novel_text.value || "").trim();
  return novelFile ? { novel_file: novelFile } : text ? { novel_text: text } : null;
}
function novelPreview() {
  clearTimeout(novelTimer);
  novelTimer = setTimeout(async () => {
    const out = $("#novel-estimate"), body = novelBody();
    if (!body) { out.textContent = ""; return; }
    try {
      const r = await api("/api/novel/preview", { ...body, minutes_per_chapter: form.novelMinutes });
      out.textContent = `${r.chapters} chương${r.episodes < r.chapters ? `, gộp thành ${r.episodes} tập` : ` thành ${r.episodes} tập`}, `
        + `${r.scenes} cảnh, khoảng ${r.minutes} phút phim (${r.chars.toLocaleString("vi-VN")} chữ).`
        + (r.titles.length ? ` Mở đầu: ${r.titles.slice(0, 3).join("; ")}.` : "");
    } catch (e) { out.textContent = e.message; }
  }, 400);
}
$("#film-form").elements.novel_text.addEventListener("input", () => { novelFile = null; $("#novel-file-name").hidden = true; novelPreview(); });
$("#novel-file").addEventListener("change", async (e) => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  if (f.size > 25 * 1024 * 1024) { toast("File truyện tối đa 25 MB", true); return; }
  const data = await new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = bad; r.readAsDataURL(f); });
  novelFile = { name: f.name, data };
  $("#film-form").elements.novel_text.value = "";
  const tag = $("#novel-file-name"); tag.hidden = false; tag.textContent = `Đã chọn file: ${f.name}`;
  if (!$("#film-form").elements.title.value) $("#film-form").elements.title.value = f.name.replace(/\.[^.]+$/, "").slice(0, 80);
  novelPreview();
});
$("#script-file").addEventListener("change", async (e) => {
  const f = e.target.files[0]; e.target.value = "";
  if (f) $("#film-form").elements.script_text.value = await f.text();
});

document.querySelectorAll("#film-frames .frame").forEach((b) =>
  b.addEventListener("click", () => { form.aspect = b.dataset.aspect; renderFilmForm(); }));
$("#new-film-btn").addEventListener("click", async () => {
  await loadCharacters();
  try { form.accounts = (await api("/api/overview")).server.accounts || 1; } catch { form.accounts = 1; }
  try { sampleFolders = (await api("/api/samples")).folders.filter((f) => f.samples.some((s) => s.status === "ready")); }
  catch { sampleFolders = []; }
  if (!genres.length) { try { genres = (await api("/api/films")).genres || []; } catch { genres = []; } }
  novelFile = null; $("#novel-file-name").hidden = true; $("#novel-estimate").textContent = "";
  Object.assign(form, { sample: null, genre: "", mode: "idea", cast: new Set(), minutes: 3, split: "auto", novelMinutes: 2,
                        tone: "chan-thuc", framework: "auto", seconds: 30, variants: 3 });
  productImgs = [];
  $("#film-form").reset(); renderFilmForm();
  $("#film-dialog").showModal();
});
$("#film-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  if (form.mode === "ad") { submitAd(fd, e.submitter); return; }
  if (!String(fd.get("title") || "").trim()) { e.target.elements.title.focus(); toast("Đặt tên phim trước", true); return; }
  if (form.mode === "novel") { submitNovel(fd, e.submitter); return; }
  const script = form.mode === "script" ? String(fd.get("script_text") || "").trim() : "";
  if (form.mode === "script" && !script) { toast("Dán kịch bản vào trước", true); return; }
  const btn = e.submitter; btn.disabled = true;
  const res = await post("/api/films", { title: fd.get("title"), idea: fd.get("idea"), genre: form.genre, style: form.style,
    aspect: form.aspect, sample_folder: form.sample, split: form.split,
    minutes: form.mode === "idea" && form.split !== "custom" ? wantedMinutes() : null,
    episodes: Number(fd.get("episodes")), scenes: Number(fd.get("scenes")), script_text: script || undefined,
    cast: [...form.cast], chain: fd.get("chain") === "on", chain_tail: fd.get("chain_tail") === "on",
    follow_samples: Boolean(form.sample) && fd.get("follow_samples") === "on", auto_render: fd.get("auto_render") === "on" },
    script ? "Muse đang chia cảnh kịch bản của bạn" : "Muse đang lập dàn ý và viết từng tập");
  btn.disabled = false;
  if (res) { $("#film-dialog").close(); location.hash = `#phim/${res.id}`; }
});
document.querySelectorAll("dialog [data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

async function submitNovel(fd, btn) {
  const book = novelBody();
  if (!book) { toast("Dán truyện hoặc mở file truyện trước", true); return; }
  if (fd.get("rights") !== "on") { toast("Hãy xác nhận bạn có quyền chuyển thể truyện này", true); return; }
  btn.disabled = true;
  const res = await post("/api/films", { ...book, rights: true, minutes_per_chapter: form.novelMinutes,
    title: fd.get("title"), genre: form.genre, style: form.style, aspect: form.aspect, sample_folder: form.sample,
    cast: [...form.cast], chain: fd.get("chain") === "on", chain_tail: fd.get("chain_tail") === "on",
    auto_render: fd.get("auto_render") === "on" }, "AI đang đọc truyện và chuyển thể từng chương");
  btn.disabled = false;
  if (res) { $("#film-dialog").close(); location.hash = `#phim/${res.id}`; }
}

async function submitAd(fd, btn) {
  const product = String(fd.get("ad_product") || "").trim();
  if (!product) { $("#film-form").elements.ad_product.focus(); toast("Nhập tên sản phẩm", true); return; }
  btn.disabled = true;
  const title = String(fd.get("title") || "").trim() || `Quảng cáo ${product}`;
  const res = await post("/api/films", {
    kind: "ad", title, aspect: form.aspect, style: form.style === "dien-anh" ? "quang-cao" : form.style,
    cast: [...form.cast], chain: fd.get("chain") === "on", chain_tail: fd.get("chain_tail") === "on", sample_folder: form.sample, product_images: productImgs,
    follow_samples: Boolean(form.sample) && fd.get("follow_samples") === "on", auto_render: fd.get("auto_render") === "on",
    ad: { product, brand: fd.get("ad_brand"), audience: fd.get("ad_audience"), insight: fd.get("ad_insight"),
          benefits: fd.get("ad_benefits"), offer: fd.get("ad_offer"), cta: fd.get("ad_cta"),
          tone: form.tone, framework: form.framework, seconds: form.seconds, variants: form.variants },
  }, "Muse đang tìm insight và viết các phiên bản hook");
  btn.disabled = false;
  if (res) { $("#film-dialog").close(); location.hash = `#phim/${res.id}`; }
}

// ---------- film detail: scene editor ----------
function sceneMeta(sid) {
  for (const ep of detail.film?.episodes || []) for (const s of ep.scenes) if (s.id === sid) return s;
  return null;
}

function select(cls, label, options, value) {
  const opts = value && !options.includes(value) ? [value, ...options] : options;
  return h("select", { class: cls, "aria-label": label, onchange: markDirty },
    opts.map((o) => h("option", { value: o, text: o, selected: o === value })));
}

function sceneRow(scene, cast) {
  const sid = scene.id || "";
  const ad = isAd(detail.film);
  const castNames = cast.map((c) => c.name);
  const chips = h("div", { class: "scene-cast" }, cast.map((c) =>
    h("button", { type: "button", class: "cast-chip", "aria-pressed": (scene.characters || []).includes(c.name), "data-name": c.name,
      onclick: (ev) => { const b = ev.currentTarget; b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") !== "true"); markDirty(); } },
      face(c, "xs"), c.name)));
  const speaker = h("select", { class: "speaker", "aria-label": "Người nói", onchange: markDirty },
    h("option", { value: "", text: "Không thoại" }),
    [...castNames, ...(scene.speaker && !castNames.includes(scene.speaker) ? [scene.speaker] : [])]
      .map((n) => h("option", { value: n, text: n, selected: scene.speaker === n })));
  const row = h("li", { class: "scene", "data-sid": sid },
    h("div", { class: "scene-state", "data-state-for": sid }),
    h("div", { class: "scene-edit" },
      h("div", { class: "scene-top" },
        h("span", { class: "scene-no" }),
        h("input", { class: "location", placeholder: "Bối cảnh, thời điểm, ánh sáng", value: scene.location || "",
          "aria-label": "Bối cảnh", oninput: markDirty }),
        h("div", { class: "scene-order" },
          tool("up", "Lên trên", (e) => moveScene(e, -1)), tool("down", "Xuống dưới", (e) => moveScene(e, 1)),
          tool("x", "Xoá cảnh", (e) => { if (confirm("Xoá cảnh này?")) { e.currentTarget.closest(".scene").remove(); renumber(); markDirty(); } }))),
      h("textarea", { class: "shot", rows: 2, "aria-label": "Mô tả cảnh", placeholder: "Ai làm gì, biểu cảm, đạo cụ, chuyển động…",
        oninput: markDirty, text: scene.shot || "" }),
      ad ? h("div", { class: "scene-beat" },
        h("select", { class: "beat", "aria-label": "Nhịp quảng cáo", "data-beat": scene.beat || "",
          onchange: (e) => { e.currentTarget.dataset.beat = e.currentTarget.value; markDirty(); } },
          h("option", { value: "", text: "Nhịp…" }),
          Object.entries(BEATS).map(([k, l]) => h("option", { value: k, text: l, selected: scene.beat === k }))),
        h("button", { type: "button", class: "switch product-toggle", role: "switch", "aria-checked": Boolean(scene.product),
          onclick: (ev) => { const b = ev.currentTarget; b.setAttribute("aria-checked", b.getAttribute("aria-checked") !== "true"); markDirty(); } },
          h("i"), "Có sản phẩm")) : null,
      h("div", { class: "scene-camera" },
        select("size", "Cỡ cảnh", SIZES, scene.size || "trung cảnh"),
        select("camera", "Máy quay", MOVES, scene.camera || "máy tĩnh"),
        h("select", { class: "lens", "aria-label": "Ống kính", onchange: markDirty },
          h("option", { value: "", text: "Ống kính" }),
          [...(scene.lens && !LENSES.includes(scene.lens) ? [scene.lens] : []), ...LENSES]
            .map((o) => h("option", { value: o, text: o, selected: scene.lens === o }))),
        h("input", { class: "mood", placeholder: "Không khí", value: scene.mood || "", "aria-label": "Không khí", oninput: markDirty })),
      h("div", { class: "scene-dop" },
        h("input", { class: "camera-note", placeholder: "Máy di chuyển thế nào, vì sao", value: scene.camera_note || "",
          "aria-label": "Ghi chú máy quay", oninput: markDirty }),
        h("input", { class: "light", placeholder: "Nguồn sáng", value: scene.light || "", "aria-label": "Nguồn sáng", oninput: markDirty })),
      chips,
      h("div", { class: "scene-line" }, speaker,
        h("input", { class: "dialogue", placeholder: "Lời thoại", value: scene.dialogue || "",
                     "aria-label": "Lời thoại", oninput: markDirty })),
      h("div", { class: "scene-tools", "data-tools-for": sid }),
      h("div", { class: "takes", "data-takes-for": sid })));
  return row;
}

function moveScene(e, dir) {
  const row = e.currentTarget.closest(".scene");
  const other = dir < 0 ? row.previousElementSibling : row.nextElementSibling;
  if (!other) return;
  dir < 0 ? other.before(row) : other.after(row);
  renumber(); markDirty();
}

function renumber() {
  document.querySelectorAll("#film-detail .episode").forEach((ep) =>
    ep.querySelectorAll(".scene").forEach((row, i) => { $(".scene-no", row).textContent = `Cảnh ${i + 1}`; }));
}

function markDirty() {
  detail.dirty = true;
  $("#save-script")?.removeAttribute("disabled");
}

function collectEpisodes() {
  return [...document.querySelectorAll("#film-detail .episode")].map((ep) => ({
    title: $(".ep-title", ep).value,
    summary: ep.dataset.summary || "",
    hook_line: ep.dataset.hook || undefined, cta_line: ep.dataset.cta || undefined,
    scenes: [...ep.querySelectorAll(".scene")].map((row) => {
      const meta = sceneMeta(row.dataset.sid) || {};
      return {
        id: row.dataset.sid || undefined, keyframe: meta.keyframe || null, takes: meta.takes || [], pick: meta.pick || null, link: meta.link || "", end_state: meta.end_state || "",
        duration: meta.duration || 10,
        location: $(".location", row).value, shot: $(".shot", row).value,
        size: $(".size", row).value, camera: $(".camera", row).value, mood: $(".mood", row).value,
        lens: $(".lens", row).value, camera_note: $(".camera-note", row).value, light: $(".light", row).value,
        ...($(".beat", row) ? { beat: $(".beat", row).value,
                                product: $(".product-toggle", row).getAttribute("aria-checked") === "true" } : {}),
        characters: [...row.querySelectorAll('.cast-chip[aria-pressed="true"]')].map((b) => b.dataset.name),
        speaker: $(".speaker", row).value, dialogue: $(".dialogue", row).value,
      };
    }).filter((s) => s.shot.trim()),
  }));
}

async function save(fid) {
  if (!detail.dirty) return true;
  const ok = await post(`/api/films/${fid}/save`, { episodes: collectEpisodes() }, "Đã lưu kịch bản");
  if (ok) { detail.dirty = false; detail.sig = ""; }
  return Boolean(ok);
}

async function filmPost(verb, body, msg, { saveFirst = false } = {}) {
  const fid = detail.id;
  if (saveFirst && !(await save(fid))) return null;
  const r = await post(`/api/films/${fid}/${verb}`, body, msg);
  tickDetail();
  return r;
}

async function sceneAction(sid, action, extra = {}, msg = "") {
  if (!sid) { toast("Lưu kịch bản trước để cảnh mới có mã", true); return; }
  if (detail.dirty && !(await save(detail.id))) return;
  await filmPost("scene", { scene: sid, action, ...extra }, msg);
}

// ---------- film detail: panels ----------
// "Bộ nhận diện": one image + one fixed description per character / location, attached to every
// shot so faces, outfits and sets stay the same from scene to scene.
const identityEdit = (body, msg) => filmPost("identity-edit", body, msg);

function identityStatus(entry, kind, f) {
  if (entry.status === "working") return h("span", { class: "id-state live" }, h("span", { class: "pulse" }), "Đang vẽ");
  if (entry.status === "failed") {
    return h("span", { class: "id-state bad" }, h("span", { text: `Lỗi: ${entry.error || "không vẽ được"}` }),
      h("button", { class: "btn sm", type: "button", text: "Thử lại",
        onclick: () => filmPost("identity-draw", { only: [entry.name] }, `Muse vẽ lại ${entry.name}`) }));
  }
  if (!entry.image_url && entry.scenes) return h("span", { class: "id-state warn", text: "Chưa có ảnh" });
  return null;
}

function identityCharacter(f, c) {
  const look = h("textarea", { class: "id-look", rows: 3, "aria-label": `Ngoại hình, trang phục cố định của ${c.name}`,
    placeholder: "Tuổi, khuôn mặt, kiểu tóc, vóc dáng, trang phục cố định", text: c.look || "",
    onchange: (e) => identityEdit({ kind: "character", name: c.name, look: e.target.value }, "Đã lưu mô tả") });
  const subject = h("select", { class: "id-role", "aria-label": `${c.name} là người, con vật hay đồ vật`,
    disabled: !!c.member,   // a cast member's kind is set on its character card
    onchange: (e) => identityEdit({ kind: "character", name: c.name, subject: e.target.value }, "Đã đổi loại") },
    KINDS.map(([v, t]) => h("option", { value: v, text: t, selected: (c.subject || "nguoi") === v })));
  const role = h("select", { class: "id-role", "aria-label": `Vai ${c.name} do ai đóng`,
    onchange: (e) => identityEdit({ kind: "character", name: c.name, cid: e.target.value },
      e.target.value ? "Đã gán diễn viên" : "Muse sẽ tự vẽ nhân vật này") },
    h("option", { value: "", text: "Muse tự vẽ", selected: !c.cid }),
    characters.map((ch) => h("option", { value: ch.id, text: ch.name, selected: c.cid === ch.id })));
  return h("article", { class: "id-card" },
    h("div", { class: "id-portrait" }, c.image_url ? h("img", { src: c.image_url, alt: `Chân dung ${c.name}`, loading: "lazy" })
      : h("span", { class: "id-initial", text: c.name.charAt(0).toUpperCase() })),
    h("div", { class: "id-body" },
      h("div", { class: "id-head" }, h("strong", { text: c.name }), h("span", { class: "id-count", text: `${c.scenes} cảnh` })),
      identityStatus(c, "character", f),
      h("label", { class: "id-field" }, h("span", { text: "Vai do" }), role),
      h("label", { class: "id-field" }, h("span", { text: "Là" }), subject),
      look,
      h("div", { class: "id-actions" },
        c.member ? null : h("button", { class: "btn sm", type: "button", disabled: c.status === "working",
          text: c.image_url ? "Vẽ lại" : "Vẽ chân dung",
          onclick: () => filmPost("identity-draw", { only: [c.name] }, `Muse đang vẽ ${c.name}`) }),
        h("button", { class: "btn sm ghost", type: "button", text: "Xoá",
          onclick: () => confirm(`Bỏ ${c.name} khỏi bộ nhận diện?`)
            && identityEdit({ kind: "character", name: c.name, remove: true }, "Đã xoá") }))));
}

function identityLocation(f, loc) {
  const look = h("textarea", { class: "id-look", rows: 3, "aria-label": `Mô tả cố định của ${loc.name}`,
    placeholder: "Không gian, đồ đạc chính, màu tường, ánh sáng", text: loc.look || "",
    onchange: (e) => identityEdit({ kind: "location", name: loc.name, look: e.target.value }, "Đã lưu mô tả") });
  return h("article", { class: "id-card wide" },
    h("div", { class: "id-scene", "data-aspect": f.aspect },
      loc.image_url ? h("img", { src: loc.image_url, alt: `Bối cảnh ${loc.name}`, loading: "lazy" }) : h("span", { text: "Chưa có ảnh" })),
    h("div", { class: "id-body" },
      h("div", { class: "id-head" }, h("strong", { text: loc.name }), h("span", { class: "id-count", text: `${loc.scenes} cảnh` })),
      (loc.aliases || []).length ? h("span", { class: "id-alias", text: `Còn gọi: ${loc.aliases.join(", ")}` }) : null,
      identityStatus(loc, "location", f),
      look,
      h("div", { class: "id-actions" },
        h("button", { class: "btn sm", type: "button", disabled: loc.status === "working", text: loc.image_url ? "Vẽ lại" : "Vẽ bối cảnh",
          onclick: () => filmPost("identity-draw", { only: [loc.name] }, `Muse đang vẽ ${loc.name}`) }),
        h("button", { class: "btn sm ghost", type: "button", text: "Xoá",
          onclick: () => confirm(`Bỏ bối cảnh ${loc.name}?`)
            && identityEdit({ kind: "location", name: loc.name, remove: true }, "Đã xoá") }))));
}

function identityPanel(f) {
  const v = f.identity_view || { characters: [], locations: [], missing: [], status: "", untagged: 0 };
  if (!f.episodes.length && !v.characters.length && !v.locations.length) return null;
  const empty = !v.characters.length && !v.locations.length;
  const open = detail.open.identity ?? empty;
  const busy = v.status.startsWith("Đang");
  const addName = h("input", { class: "id-add-name", placeholder: "Tên bối cảnh, ví dụ Phòng trọ Khang", "aria-label": "Tên bối cảnh mới" });
  const addLook = h("input", { class: "id-add-look", placeholder: "Mô tả cố định", "aria-label": "Mô tả bối cảnh mới" });
  const addForm = h("form", { class: "id-add", onsubmit: async (e) => {
    e.preventDefault();
    if (!addName.value.trim()) { addName.focus(); return; }
    await identityEdit({ kind: "location", name: addName.value.trim(), look: addLook.value, add: true }, "Đã thêm bối cảnh");
  } }, addName, addLook, h("button", { class: "btn sm", type: "submit", text: "Thêm bối cảnh" }));
  return h("details", { class: "panel identity", "data-jump": "identity", open, ontoggle: (e) => { detail.open.identity = e.currentTarget.open; } },
    h("summary", {}, "Bộ nhận diện",
      v.missing.length ? h("span", { class: "id-badge", text: `${v.missing.length} chưa có ảnh` }) : null),
    h("div", { class: "panel-body identity-body" },
      h("p", { class: "hint", text: "Mỗi nhân vật và bối cảnh có 1 ảnh + mô tả cố định, gắn vào mọi cảnh để mặt, quần áo, phối cảnh đồng nhất." }),
      h("div", { class: "id-tools" },
        empty
          ? h("button", { class: "btn primary", type: "button", disabled: busy, text: "Lập bộ nhận diện",
              onclick: () => filmPost("identity-analyze", {}, "Muse đang đọc kịch bản để lập bộ nhận diện", { saveFirst: true }) })
          : [v.missing.length ? h("button", { class: "btn primary", type: "button", disabled: busy,
                text: `Vẽ ảnh còn thiếu (${v.missing.length})`,
                onclick: () => filmPost("identity-draw", {}, "Muse đang vẽ bộ nhận diện") }) : null,
             h("button", { class: "btn ghost", type: "button", disabled: busy, text: "Phân tích lại kịch bản",
               onclick: () => filmPost("identity-analyze", {}, "Muse đang đọc lại kịch bản", { saveFirst: true }) })],
        v.untagged ? h("span", { class: "id-count", text: `${v.untagged} cảnh chưa gắn bối cảnh` }) : null),
      busy ? h("div", { class: "writing" }, h("span", { class: "pulse" }), v.status) : null,
      v.status.startsWith("Lỗi") ? h("div", { class: "form-error with-action" }, h("span", { text: v.status }),
        h("button", { class: "btn sm primary", type: "button", text: "Thử lại",
          onclick: () => filmPost("identity-draw", {}, "Muse vẽ lại bộ nhận diện") })) : null,
      v.characters.length ? h("h3", { class: "id-title", text: "Nhân vật" }) : null,
      v.characters.length ? h("div", { class: "id-grid" }, v.characters.map((c) => identityCharacter(f, c))) : null,
      h("h3", { class: "id-title", text: "Bối cảnh" }),
      v.locations.length ? h("div", { class: "id-grid wide" }, v.locations.map((l) => identityLocation(f, l))) : null,
      addForm));
}

function biblePanel(f) {
  const b = f.bible;
  if (!b) return null;
  const panel = h("details", { class: "panel", "data-jump": "bible", open: detail.open.bible,
    ontoggle: (e) => { detail.open.bible = e.currentTarget.open; } },
    h("summary", { text: "Dàn ý phim" }),
    h("div", { class: "panel-body bible" },
      b.logline ? h("p", { class: "logline", text: b.logline }) : null,
      b.world ? h("p", { class: "muted", text: b.world }) : null,
      (b.characters || []).length ? h("ul", { class: "bible-cast" }, b.characters.map((c) =>
        h("li", {}, h("strong", { text: c.name }), ` ${[c.role, c.want && `muốn ${c.want}`, c.secret && `bí mật: ${c.secret}`].filter(Boolean).join(", ")}`))) : null,
      h("ol", { class: "bible-eps" }, (b.episodes || []).map((e) =>
        h("li", {}, h("strong", { text: e.title || `Tập ${e.n}` }),
          h("span", { text: [e.hook && `Mở: ${e.hook}`, e.twist && `Lật: ${e.twist}`, e.cliffhanger && `Treo: ${e.cliffhanger}`].filter(Boolean).join(" · ") }))))));
  return panel;
}

function postPanel(f) {
  const p = f.post || {};
  const anyFinal = Object.keys(f.finals || {}).length > 0;
  const setPost = async (body, msg = "Đã lưu hậu kỳ") => {
    if (await post(`/api/films/${f.id}/post`, body, msg) && anyFinal) await post(`/api/films/${f.id}/produce`, {}, "Đang xuất lại các tập");
    if (document.activeElement?.closest?.("#film-detail .panel")) document.activeElement.blur();  // else the redraw waits (editing guard)
    tickDetail();
  };
  const row = (label, items, key) => h("div", { class: "post-row" }, h("span", { class: "post-label", text: label }),
    h("div", { class: "chips" }, items.map(([k, l]) => h("button", { type: "button", class: "chip", "aria-pressed": p[key] === k, text: l,
      onclick: () => setPost({ [key]: k }) }))));
  const toggle = (label, key) => h("button", { type: "button", class: "switch", role: "switch", "aria-checked": Boolean(p[key]),
    onclick: () => setPost({ [key]: !p[key] }) }, h("i"), label);
  const musicInput = h("input", { type: "file", accept: "audio/*", hidden: true, onchange: async (e) => {
    const file = e.target.files[0]; e.target.value = "";
    if (file && await upload(`/api/films/${f.id}/music?name=${encodeURIComponent(file.name)}`, file, "Đã thêm nhạc nền")) {
      if (anyFinal) await post(`/api/films/${f.id}/produce`, {}, "Đang xuất lại các tập");
      tickDetail();
    } } });
  const db = Number(p.music_db ?? -20);
  const dbLabel = h("span", { class: "range-val", text: `${db} dB` });
  return h("details", { class: "panel", "data-jump": "post", open: detail.open.post, ontoggle: (e) => { detail.open.post = e.currentTarget.open; } },
    h("summary", { text: "Hậu kỳ" }),
    h("div", { class: "panel-body post" },
      row("Chuyển cảnh", TRANSITIONS, "transition"),
      h("div", { class: "post-row" }, h("span", { class: "post-label", text: "Số bản mỗi cảnh" }),
        h("div", { class: "post-stack" },
          h("div", { class: "chips" }, [[1, "1 bản"], [2, "2 bản"], [3, "3 bản"]].map(([n, l]) =>
            h("button", { type: "button", class: "chip", "aria-pressed": (f.takes_per_scene || 1) === n, text: l,
              onclick: async () => { await post(`/api/films/${f.id}/post`, { takes_per_scene: n },
                n > 1 ? `Lần dựng tới mỗi cảnh dựng ${n} bản, tự giữ bản điểm cao nhất` : "Mỗi cảnh dựng 1 bản"); tickDetail(); } }))),
          h("span", { class: "hint", text: "Nhiều bản tốn gấp nhiều lượt Muse nhưng mặt và hình đẹp hơn: hệ thống chấm điểm và tự giữ bản tốt nhất." }))),
      row("Màu phim", LOOK_CHOICES, "look"),
      row("Phụ đề", SUBTITLES, "subtitles"),
      h("div", { class: "post-row" }, h("span", { class: "post-label", text: "Tuỳ chọn" }),
        h("div", { class: "chips" }, isAd(f) ? toggle("Thẻ CTA cuối video", "cta_card") : toggle("Tên tập đầu video", "title_card"),
          toggle("Xuất 1080p", "upscale"))),
      h("div", { class: "post-row" }, h("span", { class: "post-label", text: "Thiếu video" }),
        h("div", { class: "post-stack" },
          h("div", { class: "chips" }, h("button", { type: "button", class: "switch", role: "switch", "aria-checked": Boolean(p.stills),
            onclick: () => setPost({ stills: !p.stills }, p.stills ? "Đã tắt Phim từ ảnh" : "Phim từ ảnh: đang vẽ ảnh cho cảnh thiếu video rồi xuất phim") },
            h("i"), "Phim từ ảnh")),
          h("span", { class: "hint", text: "Khi Muse không tạo được video (chặn khu vực, hết lượt), cảnh đó dùng ảnh Muse vẽ, chuyển động theo kiểu máy quay của cảnh, kèm phụ đề. Chỉ tốn lượt ảnh. Cảnh đã có video vẫn dùng video." }))),
      h("div", { class: "post-row" }, h("span", { class: "post-label", text: "Nhạc nền" }),
        h("div", { class: "music" },
          f.music_url ? h("audio", { src: f.music_url, controls: true, preload: "none" }) : null,
          h("label", { class: "btn sm" }, musicInput, f.music_url ? "Đổi nhạc" : "Tải nhạc nền"),
          f.music_url ? h("button", { class: "btn sm ghost", type: "button", text: "Bỏ nhạc",
            onclick: () => setPost({ remove_music: true }, "Đã bỏ nhạc nền") }) : null,
          h("label", { class: "range" }, "Âm lượng",
            h("input", { type: "range", min: -40, max: -6, step: 1, value: db, "aria-label": "Âm lượng nhạc nền",
              oninput: (e) => { dbLabel.textContent = `${e.target.value} dB`; },
              onchange: (e) => setPost({ music_db: Number(e.target.value) }) }), dbLabel))),
      h("p", { class: "hint", text: "Nhạc tự nhỏ đi khi nhân vật nói. Đổi hậu kỳ thì các tập đã xong tự xuất lại, không tốn lượt Muse." })));
}

function publishPanel(f, e) {
  const pkg = f.publish?.[`tap${ep2(e)}`];
  if (!pkg) return null;
  const copy = (text, label) => h("button", { class: "btn sm ghost", type: "button", text: "Chép",
    "aria-label": `Chép ${label}`,
    onclick: () => navigator.clipboard.writeText(text).then(() => toast(`Đã chép ${label}`)) });
  const tags = (pkg.hashtags || []).join(" ");
  const row = (label, text) => h("div", { class: "pub-row" },
    h("span", { class: "pub-label", text: label }), h("p", { class: "pub-text", text }), copy(text, label.toLowerCase()));
  return h("div", { class: "publish" },
    pkg.cover_url ? h("a", { class: "pub-cover", href: pkg.cover_url, download: `${f.title}-tap${ep2(e)}-bia.jpg`,
      title: "Tải ảnh bìa" }, h("img", { src: pkg.cover_url, alt: `Ảnh bìa tập ${e}`, loading: "lazy" })) : null,
    h("div", { class: "pub-body" },
      row("Tiêu đề", pkg.title || ""),
      row("Mô tả", [pkg.description, pkg.cta].filter(Boolean).join("\n")),
      row("Hashtag", tags),
      h("p", { class: "pub-note", text: "Bật nhãn nội dung AI khi đăng." })));
}

function episodeBlock(f, ep, i, cast) {
  const e = i + 1;
  const ad = isAd(f);
  const unit = ad ? `Bản ${variantLetter(i)}` : `Tập ${e}`;
  const fin = f.finals?.[`tap${ep2(e)}`];
  const srt = f.srts?.[`tap${ep2(e)}`];
  const note = h("input", { class: "rewrite-note", placeholder: ad ? "Muốn sửa gì? Ví dụ: hook mạnh hơn, CTA rõ hơn"
    : "Muốn sửa gì? Ví dụ: kịch tính hơn, thêm cú lật cuối tập", "aria-label": `Yêu cầu viết lại ${unit}` });
  const rewrite = h("form", { class: "rewrite", hidden: true, onsubmit: async (ev) => {
    ev.preventDefault();
    if (!confirm(`Muse sẽ viết lại ${unit.toLowerCase()} theo yêu cầu. Các cảnh đã dựng giữ nguyên cho đến khi bạn dựng lại.`)) return;
    detail.dirty = false;
    await filmPost("rewrite", { episode: i, note: note.value }, `Muse đang viết lại ${unit.toLowerCase()}`);
  } }, note, h("button", { class: "btn sm primary", type: "submit", text: "Viết lại" }));
  const list = h("ol", { class: "scenes" }, ep.scenes.map((sc) => sceneRow(sc, cast)));
  return h("section", { class: "episode" + (ad ? " ad-variant" : ""), "data-jump": `ep${e}`, "data-summary": ep.summary || "",
                        "data-hook": ep.hook_line || "", "data-cta": ep.cta_line || "" },
    h("header", { class: "ep-head" },
      h("span", { class: "ep-no", text: unit }),
      h("input", { class: "ep-title", value: ep.title, "aria-label": `Tên ${unit.toLowerCase()}`, oninput: markDirty }),
      h("div", { class: "ep-tools" },
        fin ? h("button", { class: "btn sm primary", type: "button", text: ad ? `Xem bản ${variantLetter(i)}` : `Xem tập ${e}`,
          onclick: () => openPlayer({ id: `tap${e}`, url: fin, prompt: `${f.title}, ${unit.toLowerCase()}: ${ep.title}`, batch: f.batch }) }) : null,
        srt ? h("a", { class: "btn sm ghost", href: srt, download: `${f.title}-tap${ep2(e)}.srt`, text: "SRT" }) : null,
        fin ? h("button", { class: "btn sm", type: "button", text: f.publish?.[`tap${ep2(e)}`] ? "Làm lại gói đăng" : "Gói đăng",
          title: "Ảnh bìa + tiêu đề, mô tả, hashtag để đăng TikTok / Reels / YouTube",
          onclick: () => filmPost("publish", { episode: e }, `Đang làm gói đăng ${unit.toLowerCase()}`) }) : null,
        h("button", { class: "btn sm ghost", type: "button", text: ad ? "Viết lại bản này" : "Viết lại tập",
          onclick: () => { rewrite.hidden = !rewrite.hidden; if (!rewrite.hidden) note.focus(); } }))),
    rewrite,
    publishPanel(f, e),
    ad ? h("dl", { class: "ad-lines" },
      ep.hook_line ? [h("dt", { text: "Hook" }), h("dd", { class: "hook", text: ep.hook_line })] : null,
      ep.summary ? [h("dt", { text: "Insight" }), h("dd", { text: ep.summary })] : null,
      ep.cta_line ? [h("dt", { text: "CTA" }), h("dd", { class: "cta", text: ep.cta_line })] : null)
      : ep.summary ? h("p", { class: "ep-summary", text: ep.summary }) : null,
    list,
    h("button", { class: "add-scene", type: "button", onclick: () => {
      list.append(sceneRow({ characters: [], size: "trung cảnh", camera: "máy tĩnh" }, cast));
      renumber(); markDirty(); list.lastElementChild.querySelector(".shot").focus();
    } }, svg(ICON.plus), "Thêm cảnh"));
}

function adBrief(f) {
  if (!isAd(f) || !f.ad) return null;
  const a = f.ad;
  const row = (label, text) => text ? h("div", { class: "brief-row" }, h("span", { text: label }), h("strong", { text })) : null;
  return h("section", { class: "ad-brief", "aria-label": "Thông tin quảng cáo" },
    (f.product_urls || []).length ? h("div", { class: "brief-photos" },
      f.product_urls.map((u, i) => h("img", { src: u, alt: `Sản phẩm ${i + 1}`, loading: "lazy" }))) : null,
    h("div", { class: "brief-rows" },
      row("Sản phẩm", [a.product, a.brand].filter(Boolean).join(" · ")),
      row("Khách hàng", a.audience), row("Ưu đãi", a.offer), row("CTA", a.cta),
      row("Cấu trúc", (AD_FRAMEWORKS.find(([k]) => k === a.framework) || [])[1]),
      row("Giọng điệu", (AD_TONES.find(([k]) => k === a.tone) || [])[1])));
}

function buildDetail(f) {
  const cast = f.cast_info || [];
  const c = f.counts;
  const writing = f.script_status === "writing";
  const actions = h("div", { class: "detail-actions" },
    f.running
      ? h("button", { class: "btn", type: "button", text: "Tạm dừng",
          onclick: async () => { await post(`/api/batches/${f.batch}/stop`, {}, "Đã tạm dừng"); tickDetail(); } })
      : h("button", { class: "btn primary glow", type: "button", disabled: writing || !f.episodes.length,
          text: f.rendered && c.done < f.total_scenes ? "Dựng tiếp" : f.rendered ? "Dựng cảnh mới" : "Dựng phim",
          onclick: () => filmPost("render", {}, "Bắt đầu dựng phim", { saveFirst: true }) }),
    h("button", { class: "btn", id: "save-script", type: "button", disabled: !detail.dirty, text: "Lưu kịch bản",
      onclick: async () => { await save(f.id); tickDetail(); } }),
    h("button", { class: "btn", type: "button", disabled: writing || !f.episodes.length, text: "Vẽ phân cảnh",
      title: "Vẽ khung hình mở đầu cho các cảnh chưa có (tốn rất ít lượt), duyệt trước khi dựng video",
      onclick: () => filmPost("keyframes", {}, "Muse đang vẽ phân cảnh", { saveFirst: true }) }),
    f.rendered ? h("button", { class: "btn", type: "button", text: "Xuất lại",
      title: "Ghép lại các tập với hậu kỳ hiện tại",
      onclick: () => filmPost("produce", {}, "Đang xuất lại các tập") }) : null,
    staleCount(f) ? h("button", { class: "btn", type: "button", text: `Dựng lại cảnh đã sửa (${staleCount(f)})`,
      title: "Các cảnh đã dựng trước khi đổi kịch bản / bộ nhận diện",
      onclick: async () => { if (confirm(`Dựng lại ${staleCount(f)} cảnh bằng prompt mới? Mỗi cảnh tốn 1 lượt Muse.`)) await filmPost("redo-stale", {}, "Đang dựng lại các cảnh đã sửa"); } }) : null,
    c.failed ? h("button", { class: "btn", type: "button", text: "Thử lại cảnh lỗi",
      onclick: async () => { await post(`/api/batches/${f.batch}/retry`, {}, "Đang thử lại"); tickDetail(); } }) : null,
    !writing && f.script_status !== "failed" && f.bible && f.episodes.length < f.episodes_planned
      ? h("button", { class: "btn primary", type: "button", text: `Viết tiếp từ tập ${f.episodes.length + 1}`,
          onclick: () => filmPost("script", { resume: true }, "Muse viết tiếp các tập còn lại") }) : null,
    h("button", { class: "btn ghost", type: "button", disabled: writing, text: "Viết lại kịch bản",
      onclick: async () => { if (confirm("Muse sẽ lập dàn ý và viết lại toàn bộ kịch bản. Tiếp tục?")) { detail.dirty = false; await filmPost("script", {}, "Muse đang viết lại"); } } }));

  const p = f.plan || {};
  const errorBanner = (text, label, onclick) => h("div", { class: "form-error with-action" },
    h("span", { text }), h("button", { class: "btn sm primary", type: "button", text: label, onclick }));
  const resumable = Boolean(f.bible) && f.episodes.length > 0;
  const missing = f.identity_view?.missing || [];
  const kfError = f.keyframe_status && !f.keyframe_status.startsWith("Đang") ? f.keyframe_status : "";
  const banner = writing
    ? h("div", { class: "writing" }, h("span", { class: "pulse" }),
      h("span", { id: "script-step", text: f.script_step || "Muse đang viết kịch bản" }))
    : h("div", { class: "banners" },
      f.script_status === "failed" ? errorBanner(`Viết kịch bản lỗi: ${f.script_error || ""}`,
        resumable ? `Thử lại (viết tiếp từ tập ${f.episodes.length + 1})` : "Thử lại",
        () => filmPost("script", { resume: resumable }, resumable ? "Muse viết tiếp" : "Muse viết lại kịch bản")) : null,
      kfError ? errorBanner(kfError.replace(/^Lỗi vẽ phân cảnh: /, "Vẽ phân cảnh lỗi: "), "Vẽ tiếp",
        () => filmPost("keyframes", {}, "Muse vẽ tiếp các khung còn thiếu")) : null,
      f.produce_error ? errorBanner(`Xuất video lỗi: ${f.produce_error}`, "Thử lại",
        () => filmPost("produce", {}, "Đang xuất lại")) : null,
      missing.length && !String(f.identity_view?.status || "").startsWith("Đang")
        ? h("div", { class: "form-warn with-action" },
            h("span", { text: `Chưa có ảnh nhận diện cho: ${missing.slice(0, 6).join(", ")}${missing.length > 6 ? "…" : ""}`
              + " → mặt/bối cảnh có thể khác nhau giữa các cảnh." }),
            h("button", { class: "btn sm primary", type: "button", text: "Vẽ ngay",
              onclick: () => filmPost("identity-draw", {}, "Muse đang vẽ bộ nhận diện") })) : null,
      (f.script_warnings || []).length ? h("div", { class: "estimate warn",
        text: `Muse viết thiếu cảnh: ${f.script_warnings.join("; ")}. Bấm "Thêm cảnh" ở tập đó hoặc "Viết lại tập".` }) : null);
  const planLine = p.scenes ? h("p", { class: "plan-line", text:
    `${p.episodes} tập, ${p.scenes} cảnh ≈ ${duration(p.minutes)} phim. Cần ${p.renders} lượt video Muse`
    + (p.free_weeks > 1 ? ` (gói Free: khoảng ${p.free_weeks} tuần với 1 tài khoản)` : "")
    + `, ổ đĩa ~${p.disk_mb >= 1000 ? `${(p.disk_mb / 1000).toFixed(1)} GB` : `${p.disk_mb} MB`}.` }) : null;

  return [
    h("a", { class: "link back", href: "#phim", text: "Tất cả phim" }),
    h("div", { class: "detail-head" },
      h("div", { class: "detail-poster", style: `background:${poster(f.title)}` },
        f.cover ? videoEl(f.cover) : f.still ? h("img", { class: "poster-still", src: f.still, alt: "", loading: "lazy" }) : null),
      h("div", { class: "detail-title" },
        h("h1", { class: "title", text: f.title }),
        h("p", { class: "lede", text: isAd(f)
          ? ["Quảng cáo", `${f.episodes.length || f.episodes_planned} phiên bản`, `${f.ad?.seconds || 30}s`,
             `${f.total_scenes} cảnh`, `khung ${f.aspect}`].join(", ")
          : [f.genre_label, STYLE_LABELS[f.style], `${f.episodes.length || f.episodes_planned} tập`,
             `${f.total_scenes} cảnh`, `khung ${f.aspect}`, f.chain ? "liền mạch" : ""].filter(Boolean).join(", ") }),
        h("div", { class: "cast-row" }, cast.map((ch) => h("span", { class: "cast-tag" }, face(ch, "sm"), ch.name,
          ch.voice_url ? h("span", { class: "voice-dot", title: "Đã khoá giọng" }) : null))),
        f.full ? h("button", { class: "btn primary glow full-btn", type: "button", text: `Xem trọn bộ ${duration(f.total_scenes / 6)}`,
          onclick: () => openPlayer({ id: "tron-bo", url: f.full, prompt: `${f.title}, trọn bộ ${f.episodes.length} tập`, batch: f.batch }) }) : null),
      actions),
    h("p", { class: "status-line", id: "film-status", "aria-live": "polite" }),
    h("div", { class: "film-progress", id: "film-progress" }),
    banner,
    planLine,
    f.idea ? h("p", { class: "idea", text: f.idea, title: "Bấm để xem hết / thu gọn",
      onclick: (e) => e.currentTarget.classList.toggle("open") }) : null,
    adBrief(f),
    jumpBar(f),
    h("div", { class: "panels" }, identityPanel(f), biblePanel(f), postPanel(f)),
    h("div", { class: "episodes" }, f.episodes.map((ep, i) => episodeBlock(f, ep, i, cast))),
    h("div", { class: "log", id: "film-log", hidden: true }),
  ];
}

// sticky table of contents: the detail page runs to many screens (identity, outline, post, every episode)
let jumpSpy = null;
function jumpBar(f) {
  const done = (e, ep) => ep.scenes.filter((s) => f.scene_state?.[baseJob(e, s.id)]?.status === "done").length;
  const items = [
    f.identity_view && (f.episodes.length || f.identity_view.characters.length) ? ["identity", "Nhận diện"] : null,
    ["bible", "Dàn ý"], ["post", "Hậu kỳ"],
    ...f.episodes.map((ep, i) => [`ep${i + 1}`, isAd(f) ? `Bản ${variantLetter(i)}` : `Tập ${i + 1}`,
      `${done(i + 1, ep)}/${ep.scenes.length}`]),
  ].filter(Boolean);
  if (items.length < 3) return null;
  const go = (key) => {
    const el = document.querySelector(`[data-jump="${key}"]`);
    if (!el) return;
    if (el.tagName === "DETAILS") el.open = true;
    el.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  };
  const nav = h("nav", { class: "film-jump", "aria-label": "Đi tới phần" },
    items.map(([key, label, count]) => h("button", { type: "button", "data-to": key, onclick: () => go(key) },
      label, count ? h("small", { text: count }) : null)));
  jumpSpy?.disconnect();
  jumpSpy = new IntersectionObserver((entries) => {   // highlight the part being read
    for (const en of entries) {
      if (!en.isIntersecting) continue;
      nav.querySelectorAll("button").forEach((b) => b.toggleAttribute("aria-current", b.dataset.to === en.target.dataset.jump));
    }
  }, { rootMargin: "-80px 0px -70% 0px" });
  requestAnimationFrame(() => document.querySelectorAll("[data-jump]").forEach((el) => jumpSpy.observe(el)));
  return nav;
}

// ---------- film detail: live status (never touches the editable fields) ----------
// take scoreboard (scoring.take_report): 0-100, face + picture, with the reasons it lost points
function scoreBadge(st) {
  const s = st?.score;
  if (!s) return null;
  const tone = s.score >= 75 ? "hi" : s.score >= 50 ? "mid" : "lo";
  return h("span", { class: `take-score s-${tone}`, text: String(s.score),
    title: `Điểm ${s.score}/100: mặt ${s.face}/60, hình ${s.picture}/40` + (s.notes.length ? ` (${s.notes.join(", ")})` : "") });
}

function chosenJob(f, sid, e) {
  const scene = sceneMeta(sid);
  return scene?.pick || f.auto_pick?.[sid] || baseJob(e, sid);
}

function thumb(f, sid, e) {
  const scene = sceneMeta(sid);
  const base = f.scene_state[baseJob(e, sid)];
  const chosen = f.scene_state[chosenJob(f, sid, e)] || base;
  const key = f.keyframes?.[sid];
  const st = chosen?.status;
  const stale = base?.stale ? h("span", { class: "stale", text: "Đã sửa" }) : null;
  if (st === "done" && chosen.url) {
    return h("button", { class: "scene-thumb", "data-aspect": f.aspect, type: "button", "aria-label": "Xem cảnh",
      onclick: () => openPlayer({ id: sid, url: chosen.url, prompt: scene?.shot || "" }) }, videoEl(chosen.url), stale,
      scoreBadge(chosen));
  }
  const label = st === "running" ? "Đang dựng" : st === "failed" ? "Lỗi" : st === "pending" ? "Chờ" : key ? "" : "Chưa dựng";
  return h("div", { class: "scene-thumb" + (st === "running" ? " developing" : st === "failed" ? " failed" : ""),
    "data-aspect": f.aspect, title: st === "failed" ? shortError(chosen.error) : "" },
    key ? h("img", { src: key, alt: "Khung mở đầu", loading: "lazy" }) : null,
    label ? h("span", { text: label }) : null, stale);
}

function tools(f, sid, e, cast) {
  const scene = sceneMeta(sid);
  const base = f.scene_state[baseJob(e, sid)];
  const chosen = f.scene_state[chosenJob(f, sid, e)] || base;
  const speakerIsCast = scene?.speaker && cast.some((c) => c.name === scene.speaker);
  const busy = base?.status === "running" || base?.status === "pending";
  const out = [
    h("button", { class: "chip mini", type: "button", disabled: !sid,
      text: f.keyframes?.[sid] ? "Vẽ lại khung" : "Vẽ khung", title: "Vẽ khung hình mở đầu cho cảnh này",
      onclick: () => sceneAction(sid, "keyframe", {}, "Muse đang vẽ khung") }),
    h("button", { class: "chip mini", type: "button", disabled: !sid, text: "Ảnh thật làm khung",
      title: "Mở cảnh bằng chính ảnh thật của nhân vật: Muse chỉ cho ảnh chuyển động nên mặt giống nhất",
      onclick: () => sceneAction(sid, "keyframe-photo", {}, "Đã đặt ảnh thật làm khung mở đầu") }),
    f.keyframes?.[sid] ? h("button", { class: "chip mini", type: "button", text: "Bỏ khung",
      onclick: () => sceneAction(sid, "clear-keyframe", {}, "Đã bỏ khung") }) : null,
    base && !busy ? h("button", { class: "chip mini" + (base.stale ? " warn" : ""), type: "button",
      text: base.stale ? "Dựng lại bản đã sửa" : "Dựng lại", onclick: () => sceneAction(sid, "redo", {}, "Đang dựng lại cảnh") }) : null,
    sid ? h("button", { class: "chip mini", type: "button", text: "Thêm bản", title: "Dựng thêm một bản khác để chọn",
      disabled: (scene?.takes || []).length >= 3, onclick: () => sceneAction(sid, "take", {}, "Đang dựng thêm bản") }) : null,
    chosen?.status === "done" && speakerIsCast ? h("button", { class: "chip mini", type: "button", text: `Khoá giọng ${scene.speaker}`,
      title: "Dùng giọng trong cảnh này cho mọi cảnh sau",
      onclick: () => sceneAction(sid, "voice", { character: scene.speaker }, `Đã khoá giọng ${scene.speaker}`) }) : null,
  ];
  return out.filter(Boolean);
}

function staleCount(f) {
  return Object.values(f.scene_state || {}).filter((s) => s.stale).length;
}

function takes(f, sid, e) {
  const scene = sceneMeta(sid);
  const list = scene?.takes || [];
  if (!list.length) return [];
  const jobs = [baseJob(e, sid), ...list];
  const current = scene.pick || f.auto_pick?.[sid] || jobs[0];
  const auto = !scene.pick && f.auto_pick?.[sid];
  return [h("span", { class: "takes-label", text: auto ? "Bản (tự chọn bản điểm cao)" : "Bản" }), ...jobs.map((job, i) => {
    const st = f.scene_state[job];
    const done = st?.status === "done" && st.url;
    const pick = h("button", { type: "button", class: "take" + (done ? "" : " waiting"), "aria-pressed": job === current,
      title: done ? (job === current && auto ? "Bản điểm cao nhất, đang được dùng cho tập. Bấm bản khác để chọn tay"
                     : "Chọn bản này cho tập") : st?.status === "failed" ? shortError(st.error) : "Đang dựng",
      onclick: () => { if (done && (job !== current || auto)) sceneAction(sid, "pick", { job }, `Đã chọn bản ${i + 1}`); } },
      done ? videoEl(st.url) : null, h("span", { text: String(i + 1) }), done ? scoreBadge(st) : null);
    if (i === 0) return pick;  // the base take cannot be removed
    return h("span", { class: "take-wrap" }, pick,
      h("button", { type: "button", class: "take-drop", "aria-label": `Bỏ bản ${i + 1}`, text: "×",
        onclick: () => { if (confirm(`Bỏ bản ${i + 1}?`)) sceneAction(sid, "drop-take", { job }, `Đã bỏ bản ${i + 1}`); } }));
  })];
}

function updateStatus(f) {
  detail.film = f;
  const cast = f.cast_info || [];
  document.querySelectorAll("#film-detail .episode").forEach((epEl, i) => {
    epEl.querySelectorAll(".scene").forEach((row) => {
      const sid = row.dataset.sid;
      if (!sid) return;
      const e = i + 1;
      const parts = [["[data-state-for]", () => [thumb(f, sid, e)]], ["[data-tools-for]", () => tools(f, sid, e, cast)],
                     ["[data-takes-for]", () => takes(f, sid, e)]];
      const scene = sceneMeta(sid);
      const sig = JSON.stringify([f.scene_state[baseJob(e, sid)], (scene?.takes || []).map((j) => f.scene_state[j]),
        scene?.pick, f.auto_pick?.[sid], f.keyframes?.[sid], scene?.speaker]);
      for (const [sel, build] of parts) {
        const box = $(sel, row);
        if (box && box.dataset.key !== sig) { box.dataset.key = sig; box.replaceChildren(...build()); }
      }
    });
  });
  renumber();
  const c = f.counts;
  const prog = $("#film-progress");
  if (prog) {
    prog.replaceChildren(...(f.rendered ? [
      h("div", { class: "bar big" + (f.total_scenes <= 60 ? " ticks" : ""), style: `--n:${Math.max(1, f.total_scenes)}` },
        h("span", { class: "d", style: `width:${(c.done / Math.max(1, f.total_scenes)) * 100}%` }),
        h("span", { class: "r", style: `width:${(c.running / Math.max(1, f.total_scenes)) * 100}%` }),
        h("span", { class: "f", style: `width:${(c.failed / Math.max(1, f.total_scenes)) * 100}%` })),
      h("span", { text: `${c.done}/${f.total_scenes} cảnh xong${c.running ? `, ${c.running} đang dựng` : ""}${c.failed ? `, ${c.failed} lỗi` : ""}` }),
    ] : []));
  }
  const status = $("#film-status");
  if (status) {
    const kf = f.keyframe_status && f.keyframe_status.startsWith("Đang") ? f.keyframe_status : "";
    const text = kf || (f.busy && f.script_status !== "writing" ? "Đang xử lý…" : "");
    status.textContent = text;
    status.classList.toggle("live", Boolean(text));
  }
  const step = $("#script-step");   // "Viết tập 3/10", "Tự thử lại sau 3 phút" change without a rebuild
  if (step) step.textContent = f.script_step || "Muse đang viết kịch bản";
  const log = $("#film-log");
  if (log) { log.hidden = !f.log.length; log.textContent = f.log.join("\n"); }
}

async function refreshDetail(id) {
  if (detail.id !== id) {
    detail.id = id; detail.dirty = false; detail.sig = ""; detail.open.identity = undefined;
    await loadCharacters();   // the "Vai do" picker lists every character the user has
  }
  let f;
  try { f = await api(`/api/films/${id}`); } catch (e) { $("#film-detail").replaceChildren(h("p", { text: e.message })); return; }
  detail.film = f;
  const sig = JSON.stringify([f.script_status, f.script_step && f.script_status === "writing" ? f.episodes.length : 0,
                              f.episodes, f.running, f.counts.failed > 0, f.rendered, f.full, Object.keys(f.finals),
                              Object.keys(f.srts || {}), f.cover, f.post, f.music_url, Boolean(f.bible),
                              f.script_error, f.produce_error, f.script_warnings, f.publish, f.kind, f.ad, f.product_urls,
                              f.keyframe_status && !f.keyframe_status.startsWith("Đang") ? f.keyframe_status : "",
                              f.cast_info.map((c) => [c.sheet_url, c.voice_url]),
                              identitySig(f.identity_view)]);
  const editing = document.activeElement?.closest?.("#film-detail .episode, #film-detail .panel");
  if (sig !== detail.sig && !detail.dirty && !editing) {
    detail.sig = sig;
    $("#film-detail").replaceChildren(...buildDetail(f).filter(Boolean));
  }
  updateStatus(f);
}

function identitySig(v) {
  if (!v) return null;
  return [v.status, v.missing, v.untagged,
          v.characters.map((c) => [c.name, c.look, c.image_url, c.status, c.cid, c.scenes]),
          v.locations.map((l) => [l.name, l.look, l.image_url, l.status, l.scenes, l.aliases])];
}

function tickDetail() { detail.sig = ""; if (detail.id) refreshDetail(detail.id); }
