// Nhạc & Giọng: a small music studio in tabs. Compose (instrumental or a song with a singer),
// library, recording booth (karaoke + pitch-corrected vocal), music video, voice video, results.
import { $, h, api, toast, postRaw, castPicker, videoTile, renderOnce } from "./core.js";

const TABS = [
  ["sang-tac", "Sáng tác", "M9 18V5l12-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm12-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z"],
  ["thu-vien", "Thư viện", "M4 6h16M4 12h16M4 18h10"],
  ["phong-thu", "Phòng thu", "M12 15a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3Zm6-3a6 6 0 0 1-12 0m6 6v3"],
  ["mv", "Video theo nhạc", "M4 6h11v12H4zM15 10l5-3v10l-5-3"],
  ["gn", "Video theo giọng nói", "M3 12h2l2-6 3 12 3-9 2 5 2-2h4"],
  ["da-lam", "Video đã làm", "M5 4h14v16H5zM9 9l6 3-6 3z"],
];
const LEVEL = { low: "Lắng", mid: "Vừa", high: "Cao trào" };
const LOCKS = [["auto", "Tự hiểu theo mô tả"], ["mat", "Chỉ thay mặt"], ["nguoi", "Thay cả người"]];
const ASPECTS = ["9:16", "16:9", "1:1"];
const PACES = [["cham", "Chậm"], ["vua", "Vừa"], ["nhanh", "Nhanh"]];
const VOICES = [["nu", "Giọng nữ"], ["nam", "Giọng nam"]];
const TUNES = [["nhe", "Nhẹ, tự nhiên"], ["vua", "Vừa"], ["chuan", "Chuẩn tuyệt đối"]];
const LENGTHS = [30, 45, 60, 90, 120, 180];
const STATUS = { planning: "Đang chuẩn bị", rendering: "Đang dựng", joining: "Đang ghép", done: "Xong", failed: "Lỗi" };
const SINGERS = { "": "Không ai hát", muse: "AI ca sĩ hát", voice: "Hát nhép giọng đã thu" };

let data = { tracks: [], styles: [], projects: [], instruments: {} };
let built = false;
const ui = { tab: readTab() };
const comp = { kind: "hat", voice: "nu", style: "", secs: 60 };
const mv = { track: "", aspect: "9:16", pace: "vua", lock: "auto", cast: new Set(), singer: "" };
const gn = { upload: null, aspect: "9:16", lock: "auto", cast: new Set() };
const lib = { editing: "", version: {} };      // card being edited, chosen audio version per card
let mvPicker, gnPicker;

const mmss = (s) => `${Math.floor((s || 0) / 60)}:${String(Math.round((s || 0) % 60)).padStart(2, "0")}`;
const icon = (d) => {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", d);
  svg.append(path);
  return svg;
};
function readTab() {
  try { return sessionStorage.getItem("nhac-tab") || "sang-tac"; } catch { return "sang-tac"; }
}

function seg(options, get, set, label) {
  const box = h("div", { class: "seg", role: "radiogroup", "aria-label": label });
  const render = () => box.replaceChildren(...options.map(([value, text]) =>
    h("button", { type: "button", role: "radio", "aria-checked": get() === value, text,
      onclick: () => { set(value); render(); } })));
  render();
  return box;
}

function field(label, control, hint) {
  return h("label", { class: "field" }, h("span", { text: label }), control,
    hint ? h("small", { class: "field-hint", text: hint }) : null);
}

function block(label, ...children) {
  return h("div", { class: "field" }, h("span", { text: label }), ...children);
}

async function act(url, msg, body = {}) {
  try { const r = await api(url, body); if (msg) toast(msg); await refreshMusic(); return r; }
  catch (e) { toast(e.message, true); return null; }
}

// ---------- tabs ----------
function showTab(key) {
  ui.tab = key;
  try { sessionStorage.setItem("nhac-tab", key); } catch { /* private mode */ }
  for (const [k] of TABS) {
    const on = k === key;
    $(`#mtab-${k}`)?.setAttribute("aria-selected", String(on));
    $(`#mtab-${k}`)?.setAttribute("tabindex", on ? "0" : "-1");
    const box = $(`#mpanel-${k}`);
    if (box) box.hidden = !on;
  }
  if (key !== "phong-thu" && B.mode) stopAll();
  if (key === "phong-thu") renderBooth();
  if (key === "mv") preview();
}

function tabBar() {
  const bar = h("div", { class: "mtabs", role: "tablist", "aria-label": "Các phần của Nhạc & Giọng" },
    TABS.map(([key, label, d]) => h("button", { type: "button", role: "tab", id: `mtab-${key}`, "aria-controls": `mpanel-${key}`,
      "aria-selected": ui.tab === key, tabindex: ui.tab === key ? "0" : "-1", onclick: () => showTab(key) },
      icon(d), h("span", { text: label }), h("span", { class: "mtab-count", id: `mcount-${key}` }))));
  bar.addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    const keys = TABS.map(([k]) => k);
    const next = keys[(keys.indexOf(ui.tab) + (e.key === "ArrowRight" ? 1 : keys.length - 1)) % keys.length];
    showTab(next);
    $(`#mtab-${next}`).focus();
  });
  return bar;
}

const panel = (key, ...children) => h("section", { class: "mpanel", id: `mpanel-${key}`, role: "tabpanel",
  "aria-labelledby": `mtab-${key}`, hidden: ui.tab !== key }, ...children);

// ---------- compose ----------
function composer() {
  const goLabel = () => (comp.kind === "hat" ? "Sáng tác bài hát" : "Tạo nhạc nền");
  const kinds = h("div", { class: "kind-cards", role: "radiogroup", "aria-label": "Loại bài" });
  const renderKinds = () => kinds.replaceChildren(...[
    ["hat", "Bài hát có ca sĩ", "AI viết lời, soạn giai điệu theo thanh điệu tiếng Việt. Bạn tự hát trong Phòng thu, hoặc để AI ca sĩ hát trong MV."],
    ["nhac", "Nhạc nền không lời", "Cho vlog, quảng cáo, phim. Có cao trào rõ để video cắt theo phách."],
  ].map(([k, title, text]) => h("button", { type: "button", role: "radio", class: "kind-card", "aria-checked": comp.kind === k,
    onclick: () => { comp.kind = k; renderKinds(); $("#song-sing-box").hidden = k !== "hat"; goBtn.textContent = goLabel(); } },
    h("strong", { text: title }), h("span", { text }))));
  const brief = h("textarea", { rows: 3, maxlength: 800, id: "song-brief",
    placeholder: "Ví dụ: bài hát về mùa hè cuối cấp, bạn bè chia tay ở sân trường, buồn mà ấm áp" });
  const lyricsBox = h("textarea", { rows: 6, maxlength: 6000, id: "song-lyrics",
    placeholder: "Để trống để AI viết lời.\nMuốn dùng lời của bạn: mỗi đoạn (phiên khúc, điệp khúc) cách nhau một dòng trống." });
  const styles = h("div", { class: "chips style-chips", id: "song-styles", role: "radiogroup", "aria-label": "Phong cách" });
  const name = h("input", { id: "song-name", maxlength: 60, placeholder: "Để trống, AI tự đặt" });
  const goBtn = h("button", { class: "btn primary glow big", type: "button", text: goLabel(),
    onclick: async () => {
      goBtn.disabled = true;
      const sing = comp.kind === "hat";
      const r = await act("/api/music/compose", sing ? "AI đang viết lời, soạn giai điệu và chơi nhạc" : "AI đang soạn và chơi bài nhạc", {
        brief: brief.value, style: comp.style, seconds: comp.secs, name: name.value, sing,
        voice: comp.voice, lyrics: sing ? lyricsBox.value : "" });
      goBtn.disabled = false;
      if (r) { brief.value = ""; name.value = ""; lyricsBox.value = ""; showTab("thu-vien"); }
    } });
  renderKinds();
  const form = h("div", { class: "compose-form" },
    block("Bạn muốn làm gì?", kinds),
    field("Bài hát nói về điều gì?", brief),
    h("div", { class: "sing-box", id: "song-sing-box", hidden: comp.kind !== "hat" },
      block("Giọng ca sĩ", seg(VOICES, () => comp.voice, (v) => { comp.voice = v; }, "Giọng ca sĩ")),
      field("Lời bài hát (tuỳ chọn)", lyricsBox)),
    block("Phong cách", styles),
    h("div", { class: "field-row" },
      block("Độ dài", seg(LENGTHS.map((s) => [s, mmss(s)]), () => comp.secs, (v) => { comp.secs = v; }, "Độ dài")),
      field("Tên bài", name)),
    h("div", { class: "compose-go" }, goBtn,
      h("span", { class: "hint", text: "Không tốn lượt Muse. Bạn toàn quyền sử dụng bài nhạc." })));
  const how = h("aside", { class: "how card" },
    h("h3", { class: "subtitle", text: "Từ ý tưởng tới MV" }),
    h("ol", { class: "steps" },
      h("li", {}, h("strong", { text: "AI viết lời" }), h("span", { text: "Có vần, điệp khúc dễ nhớ; hoặc dùng lời của bạn." })),
      h("li", {}, h("strong", { text: "Giai điệu theo thanh điệu" }), h("span", { text: "Chữ dấu sắc đi lên, dấu huyền đi xuống, nên hát ra vẫn nghe rõ lời." })),
      h("li", {}, h("strong", { text: "Ca sĩ hát" }), h("span", { text: "Thu giọng của bạn trong Phòng thu: Studio chỉnh cao độ theo giai điệu và trộn như phòng thu thật. Hoặc để AI ca sĩ hát trong MV." })),
      h("li", {}, h("strong", { text: "MV với nhân vật của bạn" }), h("span", { text: "Ca sĩ giữ đúng mặt (hoặc cả người) theo thư viện nhân vật, cảnh cắt đúng phách." }))),
    h("div", { class: "inst-state", id: "inst-state", "aria-live": "polite" }));
  return h("div", { class: "compose-grid" }, h("div", { class: "card" }, form), how);
}

function renderStyles() {
  const box = $("#song-styles");
  renderOnce(box, JSON.stringify([data.styles.map((s) => s.key), comp.style]), () =>
    [["", "AI tự chọn"], ...data.styles.map((s) => [s.key, s.label])].map(([k, label]) =>
      h("button", { type: "button", class: "chip", role: "radio", "aria-checked": comp.style === k,
        text: label, onclick: () => { comp.style = k; renderStyles(); } })));
}

// real instruments (CC0 recordings): what plays the songs, and the one-time download
const INST_NAMES = { piano: "piano", violins: "violin", cellos: "cello", pizz: "dây gảy", harp: "đàn hạc",
  glock: "chuông", tranh: "đàn tranh" };
function renderInstruments() {
  const box = $("#inst-state");
  const s = data.instruments || {};
  renderOnce(box, JSON.stringify([s.ready, s.busy, s.done, s.total, s.error]), () => {
    if (s.ready) {
      const names = (s.instruments || []).map((k) => INST_NAMES[k]).filter(Boolean).join(", ");
      return [h("span", { class: "inst-dot on", "aria-hidden": "true" }),
        h("span", { text: `Đang chơi bằng nhạc cụ thu âm thật: ${names}, trống và bộ gõ thật.` })];
    }
    if (s.busy) {
      const pct = s.total ? Math.round(s.done / s.total * 100) : 0;
      return [h("span", { text: `Đang tải bộ nhạc cụ thật ${pct}%` }),
        h("progress", { max: 100, value: pct, "aria-label": "Tiến độ tải bộ nhạc cụ" })];
    }
    return [h("span", { class: "inst-dot", "aria-hidden": "true" }),
      h("span", { text: s.error || "Đang dùng nhạc cụ tổng hợp. Tải bộ nhạc cụ thu âm thật để piano, dây, trống nghe như thật." }),
      h("button", { class: "btn sm", type: "button", text: `Tải nhạc cụ thật (~${s.size_mb || 160} MB, một lần)`,
        onclick: () => act("/api/music/instruments", "Đang tải bộ nhạc cụ thật") })];
  });
}

// ---------- library ----------
function versions(t) {
  return [t.vocal?.url ? ["sung", "Bài hát", t.vocal.url] : null, t.url ? ["inst", t.sing ? "Nhạc nền" : "Bài nhạc", t.url] : null,
    t.guide_url ? ["guide", "Giai điệu mẫu", t.guide_url] : null].filter(Boolean);
}

function songArt(t) {
  let hue = 0;
  for (const ch of t.id) hue = (hue * 31 + ch.charCodeAt(0)) % 360;
  return h("div", { class: "song-art", style: `--hue:${hue}`, "aria-hidden": "true" }, icon(t.sing ? TABS[2][2] : TABS[0][2]));
}

function trackCard(t) {
  const meta = [t.source === "ai" ? "AI soạn" : "Tải lên", t.bpm ? `${Math.round(t.bpm)} BPM` : "",
                t.seconds ? mmss(t.seconds) : ""].filter(Boolean).join(" · ");
  const total = t.seconds || 1;
  const vs = versions(t);
  const pick = vs.find((v) => v[0] === lib.version[t.id]) || vs[0];
  const player = pick && t.status === "ready" ? h("audio", { src: pick[2], controls: true, preload: "none" }) : null;
  const badges = [t.sing ? h("span", { class: "badge", text: t.voice === "nam" ? "Có lời · giọng nam" : "Có lời · giọng nữ" }) : null,
    t.vocal?.status === "ready" ? h("span", { class: "badge good", text: "Đã có ca sĩ hát" }) : null,
    t.vocal?.status === "working" ? h("span", { class: "badge busy", text: t.vocal.step || "Đang xử lý giọng" }) : null];
  const editing = lib.editing === t.id;
  return h("article", { class: "song" + (t.status === "failed" ? " bad" : "") },
    h("div", { class: "song-top" }, songArt(t),
      h("div", { class: "song-head" }, h("strong", { text: t.name || "Bài nhạc" }), h("span", { class: "song-meta", text: meta }),
        h("div", { class: "badges" }, ...badges))),
    t.busy ? h("div", { class: "song-state", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), t.step || "Đang làm")
      : t.status === "failed" ? h("div", { class: "song-state bad", text: t.error || "Chưa làm được" }) : null,
    vs.length > 1 && t.status === "ready" ? seg(vs.map(([k, label]) => [k, label]), () => lib.version[t.id] || pick[0],
      (v) => { lib.version[t.id] = v; const hit = vs.find((x) => x[0] === v); if (player && hit) { player.src = hit[2]; player.play().catch(() => {}); } },
      "Phiên bản") : null,
    player,
    t.sections?.length ? h("div", { class: "song-map", "aria-label": "Các đoạn của bài" },
      t.sections.map((s) => h("span", { class: `sec ${s.level}`, title: `${s.name}: ${mmss(s.start)}–${mmss(s.end)} (${LEVEL[s.level]})`,
        style: `flex:${Math.max(0.5, (s.end - s.start) / total * 100)}` }))) : null,
    t.lyrics && !editing ? h("details", { class: "lyrics-peek" }, h("summary", { text: "Lời bài hát" }),
      h("p", { class: "lyrics-text", text: t.lyrics })) : null,
    t.warning ? h("p", { class: "hint", text: t.warning }) : null,
    editing ? lyricsEditor(t) : null,
    h("div", { class: "song-actions" },
      t.status === "ready" && t.sing ? h("button", { class: "btn sm primary", type: "button", text: "Vào phòng thu",
        onclick: () => { booth.track = t.id; showTab("phong-thu"); } }) : null,
      t.status === "ready" ? h("button", { class: "btn sm" + (t.sing ? "" : " primary"), type: "button", text: "Làm MV",
        onclick: () => { mv.track = t.id; mv.singer = t.vocal?.status === "ready" ? "voice" : t.sing ? "muse" : ""; renderMvTracks(true); showTab("mv"); } }) : null,
      t.status === "ready" && t.composed && !editing ? h("button", { class: "btn sm", type: "button", text: t.sing ? "Sửa lời" : "Thêm lời",
        onclick: () => { lib.editing = t.id; renderSongs(true); } }) : null,
      t.status === "failed" ? h("button", { class: "btn sm", type: "button", text: "Thử lại",
        onclick: () => act(`/api/music/${t.id}/retry`, "Đang làm lại") }) : null,
      h("button", { class: "btn sm ghost", type: "button", text: "Xoá",
        onclick: () => confirm(`Xoá bài "${t.name}"?`) && act(`/api/music/${t.id}/delete`, "Đã xoá") })));
}

function lyricsEditor(t) {
  let voice = t.voice || "nu";
  const box = h("textarea", { rows: 10, maxlength: 6000, value: t.lyrics || "",
    placeholder: "Mỗi đoạn (phiên khúc, điệp khúc) cách nhau một dòng trống. Mỗi dòng là một câu hát." });
  return h("div", { class: "lyrics-edit" },
    field(t.sing ? "Sửa lời bài hát" : "Lời cho bài này", box,
      "Mỗi chữ là một nốt nhạc, câu 6–10 chữ nghe tự nhiên nhất. Giai điệu và giọng đã thu sẽ được làm lại theo lời mới."),
    block("Giọng ca sĩ", seg(VOICES, () => voice, (v) => { voice = v; }, "Giọng ca sĩ")),
    h("div", { class: "song-actions" },
      h("button", { class: "btn sm primary", type: "button", text: "Cập nhật giai điệu",
        onclick: async () => {
          const r = await act(`/api/music/${t.id}/lyrics`, "Đang soạn lại giai điệu theo lời mới", { text: box.value, voice });
          if (r) { lib.editing = ""; renderSongs(true); }
        } }),
      h("button", { class: "btn sm ghost", type: "button", text: "Huỷ", onclick: () => { lib.editing = ""; renderSongs(true); } })));
}

function renderSongs(force = false) {
  const box = $("#songs");
  if (force) box.dataset.sig = "";
  renderOnce(box, JSON.stringify([data.tracks.map((t) => [t.id, t.status, t.step, t.name, t.url, t.vocal, t.lyrics, t.guide_url]), lib.editing]), () =>
    data.tracks.length ? data.tracks.map(trackCard)
      : [h("div", { class: "empty" }, h("strong", { text: "Chưa có bài nào" }), "Sáng tác ở thẻ Sáng tác, hoặc tải bài của bạn lên.",
          h("div", { class: "empty-cta" }, h("button", { class: "btn sm primary", type: "button", text: "Sáng tác bài đầu tiên", onclick: () => showTab("sang-tac") })))]);
}

// ---------- recording booth ----------
const booth = { track: "", listen: "guide", tune: "vua" };
const B = { ctx: null, buffers: {}, src: null, t0: 0, from: 0, playing: false, mode: "", raf: 0,
            mic: null, chunks: [], firstAt: 0, take: null, lineIdx: -2 };

const singable = () => data.tracks.filter((t) => t.status === "ready" && t.sing && t.lines?.length);
const boothTrack = () => singable().find((t) => t.id === booth.track) || singable()[0];

function boothPanel() {
  const upload = h("input", { type: "file", accept: "audio/*,video/*", hidden: true,
    onchange: (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) sendTake(f, 0); } });
  return h("div", { class: "booth" },
    h("div", { class: "booth-bar" },
      field("Bài hát", h("select", { class: "row-select wide", id: "booth-track",
        onchange: (e) => { stopAll(); booth.track = e.target.value; B.take = null; B.from = 0; renderBooth(true); } })),
      block("Nghe khi hát", seg([["guide", "Có giai điệu mẫu"], ["inst", "Chỉ nhạc nền"]], () => booth.listen,
        (v) => { booth.listen = v; }, "Nghe khi hát"))),
    h("div", { class: "stage", id: "booth-stage" },
      h("div", { class: "stage-section", id: "k-section" }),
      h("p", { class: "k-line prev", id: "k-prev" }),
      h("p", { class: "k-line cur", id: "k-cur" }),
      h("p", { class: "k-line next", id: "k-next" }),
      h("div", { class: "stage-track" },
        h("div", { class: "song-map", id: "k-map" }),
        h("div", { class: "playhead", id: "k-head" })),
      h("div", { class: "stage-time" }, h("span", { id: "k-time", text: "0:00" }), h("span", { id: "k-total" }))),
    h("div", { class: "booth-controls" },
      h("button", { class: "btn round", type: "button", id: "b-play", onclick: () => (B.playing ? stopAll() : play("listen", B.from)) },
        icon("M7 5l12 7-12 7z"), h("span", { text: "Nghe thử" })),
      h("button", { class: "btn round rec", type: "button", id: "b-rec", onclick: () => (B.mode === "rec" ? stopAll() : record()) },
        h("span", { class: "rec-dot", "aria-hidden": "true" }), h("span", { text: "Thu âm" })),
      h("div", { class: "meter", title: "Mức micro" }, h("span", { id: "b-meter" })),
      h("label", { class: "btn sm ghost" }, upload, "Tải giọng hát có sẵn")),
    h("p", { class: "hint", text: "Đeo tai nghe khi thu để micro không thu lẫn tiếng nhạc. Hát theo chữ đang sáng; đoạn nhạc dạo đầu để bạn lấy hơi. Bấm vào thanh các đoạn để nghe từ đoạn đó." }),
    h("div", { class: "take", id: "booth-take" }),
    h("div", { class: "booth-result", id: "booth-result" }));
}

function renderBooth(force = false) {
  const sel = $("#booth-track");
  if (!sel) return;
  const list = singable();
  const t = boothTrack();
  booth.track = t?.id || "";
  renderOnce(sel, JSON.stringify([list.map((x) => [x.id, x.name]), booth.track]), () => list.length
    ? list.map((x) => h("option", { value: x.id, text: `${x.name} (${mmss(x.seconds)})`, selected: x.id === booth.track }))
    : [h("option", { value: "", text: "Chưa có bài hát có lời" })]);
  $("#booth-stage").classList.toggle("empty-stage", !t);
  $("#b-play").disabled = $("#b-rec").disabled = !t;
  if (!t) {
    $("#k-cur").textContent = "Sáng tác một bài hát có lời ở thẻ Sáng tác để vào phòng thu";
    $("#k-prev").textContent = ""; $("#k-next").textContent = ""; $("#k-section").textContent = "";
    $("#k-map").replaceChildren();
    $("#k-map").dataset.id = "";
  }
  const map = $("#k-map");
  if (t && (force || map.dataset.id !== t.id)) {
    map.dataset.id = t.id;
    map.replaceChildren(...(t.sections || []).map((s) => h("button", { type: "button", class: `sec ${s.level}`,
      style: `flex:${Math.max(0.5, (s.end - s.start) / (t.seconds || 1) * 100)}`,
      title: `${s.name} (${mmss(s.start)})`, "aria-label": `Nghe từ ${s.name} ${mmss(s.start)}`, onclick: () => seek(s.start) })));
    $("#k-total").textContent = mmss(t.seconds);
    B.lineIdx = -2;
    karaoke(B.from);
  }
  if (t) setButtons();
  renderTake();
  renderResult(t);
}

function renderResult(t) {
  const box = $("#booth-result");
  const v = t?.vocal;
  renderOnce(box, JSON.stringify([t?.id, v]), () => {
    if (!t || !v) return [];
    if (v.status === "working") return [h("div", { class: "song-state", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), v.step || "Đang xử lý giọng hát")];
    if (v.status === "failed") return [h("div", { class: "song-state bad", text: v.error || "Chưa xử lý được giọng hát" })];
    let tune = v.strength || "vua";
    let nudge = 0;
    const label = h("span", { class: "song-meta", text: "Giữ nguyên" });
    return [h("div", { class: "result-card" },
      h("div", { class: "result-head" }, h("strong", { text: "Bài hát hoàn chỉnh" }), h("span", { class: "badge good", text: "Đã chỉnh cao độ, trộn và master" })),
      h("audio", { src: v.url, controls: true, preload: "metadata" }),
      h("details", { class: "fine" }, h("summary", { text: "Chỉnh lại giọng" }),
        block("Độ chỉnh cao độ", seg(TUNES, () => tune, (x) => { tune = x; }, "Độ chỉnh cao độ")),
        block("Giọng sớm hay muộn hơn nhạc",
          h("input", { type: "range", min: -300, max: 300, step: 10, value: 0, "aria-label": "Dời giọng (mili giây)",
            oninput: (e) => { nudge = Number(e.target.value); label.textContent = nudge ? `${nudge > 0 ? "Dời giọng sớm lên" : "Dời giọng muộn lại"} ${Math.abs(nudge)} ms` : "Giữ nguyên"; } }),
          label),
        h("div", { class: "song-actions" },
          h("button", { class: "btn sm primary", type: "button", text: "Làm lại bài hát",
            onclick: () => act(`/api/music/${t.id}/retune`, "Đang làm lại giọng hát", { strength: tune, offset: (v.offset || 0) + nudge / 1000 }) }),
          h("button", { class: "btn sm ghost", type: "button", text: "Xoá giọng",
            onclick: () => confirm("Xoá giọng hát đã thu của bài này?") && act(`/api/music/${t.id}/unvocal`, "Đã xoá giọng") }))),
      h("div", { class: "song-actions" },
        h("button", { class: "btn sm", type: "button", text: "Làm MV với giọng này",
          onclick: () => { mv.track = t.id; mv.singer = "voice"; renderMvTracks(true); showTab("mv"); } })))];
  });
}

function renderTake() {
  const box = $("#booth-take");
  const take = B.take;
  if (box.dataset.take === String(take?.url || "")) return;
  box.dataset.take = String(take?.url || "");
  if (!take) { box.replaceChildren(); return; }
  box.replaceChildren(h("div", { class: "result-card take-card" },
    h("div", { class: "result-head" }, h("strong", { text: "Bản thu vừa rồi" }), h("span", { class: "song-meta", text: mmss(take.seconds) })),
    h("audio", { src: take.url, controls: true }),
    block("Chỉnh cao độ theo giai điệu", seg(TUNES, () => booth.tune, (v) => { booth.tune = v; }, "Độ chỉnh cao độ")),
    h("div", { class: "song-actions" },
      h("button", { class: "btn primary", type: "button", text: "Hoàn thiện bài hát", onclick: (e) => { e.target.disabled = true; sendTake(take.file, take.offset); } }),
      h("button", { class: "btn ghost", type: "button", text: "Thu lại", onclick: () => { B.take = null; renderTake(); record(); } }))));
}

async function sendTake(file, offset) {
  const t = boothTrack();
  if (!t) { toast("Hãy chọn bài hát", true); return; }
  toast("Đang gửi giọng hát");
  try {
    await postRaw(`/api/music/${t.id}/vocal?offset=${offset.toFixed(3)}&strength=${booth.tune}`, file);
    toast("Studio đang căn giọng, chỉnh cao độ và trộn bài hát");
    if (B.take?.url) URL.revokeObjectURL(B.take.url);
    B.take = null;
    await refreshMusic();
  } catch (e) { toast(e.message, true); }
}

async function ensureCtx() {
  if (!B.ctx) B.ctx = new (window.AudioContext || window.webkitAudioContext)();
  if (B.ctx.state === "suspended") await B.ctx.resume();
  return B.ctx;
}

async function bufferFor(t, which) {
  const url = which === "guide" && t.guide_url ? t.guide_url : t.url;
  if (!B.buffers[url]) {
    const raw = await (await fetch(url)).arrayBuffer();
    B.buffers[url] = await B.ctx.decodeAudioData(raw);
  }
  return B.buffers[url];
}

async function play(mode, from = 0) {
  const t = boothTrack();
  if (!t) return;
  if (mode !== "rec") stopAll(false);
  try {
    await ensureCtx();
    const buf = await bufferFor(t, mode === "rec" ? booth.listen : "guide");
    B.src = B.ctx.createBufferSource();
    B.src.buffer = buf;
    B.src.connect(B.ctx.destination);
    B.from = from >= (t.seconds || 0) - 1 ? 0 : from;
    B.t0 = B.ctx.currentTime + 0.3;
    B.src.start(B.t0, B.from);
    B.src.onended = () => { if (B.playing) { stopAll(); B.from = 0; } };
    B.playing = true;
    B.mode = mode;
    setButtons();
    tick();
  } catch (e) { toast("Không phát được nhạc: " + e.message, true); stopAll(); }
}

function seek(at) {
  if (B.mode === "rec") return;
  play("listen", at);
}

const songTime = () => (B.playing ? Math.max(0, B.ctx.currentTime - B.t0) + B.from : B.from);

function tick() {
  cancelAnimationFrame(B.raf);
  const t = boothTrack();
  const frame = () => {
    if (!B.playing || !t) return;
    const now = songTime();
    karaoke(now);
    $("#k-head").style.left = `${Math.min(100, now / (t.seconds || 1) * 100)}%`;
    $("#k-time").textContent = mmss(now);
    B.raf = requestAnimationFrame(frame);
  };
  frame();
}

function karaoke(now) {
  const t = boothTrack();
  if (!t) return;
  const lines = t.lines || [];
  let idx = lines.findIndex((ln, k) => now < (lines[k + 1]?.notes[0][0] ?? Infinity) - 0.35);
  if (idx < 0) idx = lines.length - 1;
  const section = (t.sections || []).find((s) => now >= s.start && now < s.end);
  $("#k-section").textContent = section ? section.name : "";
  if (idx !== B.lineIdx) {
    B.lineIdx = idx;
    $("#k-prev").textContent = lines[idx - 1]?.text || "";
    $("#k-next").textContent = lines[idx + 1]?.text || "";
    const cur = lines[idx];
    $("#k-cur").replaceChildren(...(cur ? cur.notes.map(([at, dur, syl]) =>
      h("span", { class: "syl", "data-at": at, "data-end": at + dur, text: syl + " " })) : []));
  }
  for (const s of $("#k-cur").children) {
    const at = Number(s.dataset.at), end = Number(s.dataset.end);
    s.classList.toggle("sung", now >= end);
    s.classList.toggle("now", now >= at && now < end);
  }
}

async function record() {
  const t = boothTrack();
  if (!t) return;
  if (!navigator.mediaDevices?.getUserMedia) { toast("Trình duyệt không cho thu âm ở đây, hãy tải giọng hát lên", true); return; }
  stopAll(false);
  try {
    await ensureCtx();
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
    const input = B.ctx.createMediaStreamSource(stream);
    const proc = B.ctx.createScriptProcessor(4096, 1, 1);
    const mute = B.ctx.createGain();
    mute.gain.value = 0;
    B.chunks = [];
    B.firstAt = 0;
    proc.onaudioprocess = (e) => {
      const ch = e.inputBuffer.getChannelData(0);
      if (!B.firstAt) B.firstAt = B.ctx.currentTime - e.inputBuffer.duration;
      B.chunks.push(new Float32Array(ch));
      let peak = 0;
      for (let i = 0; i < ch.length; i += 16) peak = Math.max(peak, Math.abs(ch[i]));
      const m = $("#b-meter");
      if (m) m.style.width = `${Math.min(100, peak * 140)}%`;
    };
    input.connect(proc);
    proc.connect(mute);
    mute.connect(B.ctx.destination);
    B.mic = { stream, input, proc, mute, inLatency: stream.getAudioTracks()[0]?.getSettings?.().latency || 0 };
    await play("rec", 0);
  } catch (e) {
    toast(e.name === "NotAllowedError" ? "Hãy cho phép dùng micro để thu âm" : "Không mở được micro", true);
    stopAll();
  }
}

function stopAll(update = true) {
  const wasRec = B.mode === "rec" && B.mic;
  if (B.src) { try { B.src.onended = null; B.src.stop(); } catch { /* already stopped */ } }
  B.src = null;
  if (B.playing && B.ctx) B.from = songTime();
  B.playing = false;
  cancelAnimationFrame(B.raf);
  if (wasRec) finishTake();
  if (B.mic) {
    B.mic.stream.getTracks().forEach((x) => x.stop());
    try { B.mic.input.disconnect(); B.mic.proc.disconnect(); B.mic.mute.disconnect(); } catch { /* gone */ }
    B.mic = null;
  }
  B.mode = "";
  const m = $("#b-meter");
  if (m) m.style.width = "0";
  if (update) setButtons();
}

function finishTake() {
  const rate = B.ctx.sampleRate;
  const n = B.chunks.reduce((a, c) => a + c.length, 0);
  B.from = 0;
  if (n < rate) { toast("Bản thu quá ngắn", true); return; }
  // seconds of the take before the song's 0: start delay + what the speakers and the mic add
  const latency = (B.ctx.outputLatency || B.ctx.baseLatency || 0) + (B.mic?.inLatency || 0);
  const offset = Math.max(0, B.t0 - B.firstAt) + latency;
  const file = new File([wav(B.chunks, n, rate)], "thu-am.wav", { type: "audio/wav" });
  if (B.take?.url) URL.revokeObjectURL(B.take.url);
  B.take = { file, offset, seconds: n / rate, url: URL.createObjectURL(file) };
  B.chunks = [];
  renderTake();
}

function wav(chunks, n, rate) {
  const out = new DataView(new ArrayBuffer(44 + n * 2));
  const str = (o, s) => [...s].forEach((c, i) => out.setUint8(o + i, c.charCodeAt(0)));
  str(0, "RIFF"); out.setUint32(4, 36 + n * 2, true); str(8, "WAVEfmt "); out.setUint32(16, 16, true);
  out.setUint16(20, 1, true); out.setUint16(22, 1, true); out.setUint32(24, rate, true); out.setUint32(28, rate * 2, true);
  out.setUint16(32, 2, true); out.setUint16(34, 16, true); str(36, "data"); out.setUint32(40, n * 2, true);
  let o = 44;
  for (const c of chunks) for (let i = 0; i < c.length; i++, o += 2) out.setInt16(o, Math.max(-1, Math.min(1, c[i])) * 32767, true);
  return out.buffer;
}

function setButtons() {
  const playBtn = $("#b-play"), rec = $("#b-rec");
  if (!playBtn || !boothTrack()) return;
  playBtn.querySelector("span").textContent = B.playing && B.mode === "listen" ? "Tạm dừng" : B.from > 0.5 ? "Nghe tiếp" : "Nghe thử";
  playBtn.disabled = B.mode === "rec";
  rec.classList.toggle("recording", B.mode === "rec");
  rec.querySelector("span:last-child").textContent = B.mode === "rec" ? "Dừng thu" : "Thu âm";
  rec.disabled = B.mode === "listen";
}

// ---------- music video ----------
function renderMvTracks(force = false) {
  const sel = $("#mv-track");
  if (!sel) return;
  const ready = data.tracks.filter((t) => t.status === "ready");
  const before = mv.track;
  if (!mv.track || !ready.some((t) => t.id === mv.track)) mv.track = ready[0]?.id || "";
  if (force) sel.dataset.sig = "";
  renderOnce(sel, JSON.stringify([ready.map((t) => [t.id, t.sing]), mv.track]), () => ready.length
    ? ready.map((t) => h("option", { value: t.id, text: `${t.name} (${mmss(t.seconds)}, ${Math.round(t.bpm)} BPM${t.sing ? ", có lời" : ""})`, selected: t.id === mv.track }))
    : [h("option", { value: "", text: "Chưa có bài nào, hãy sáng tác hoặc tải nhạc lên" })]);
  renderSinger();
  if (mv.track !== before || force) preview();
  const bed = $("#gn-music");
  if (bed) {
    const keep = bed.value;
    renderOnce(bed, JSON.stringify(ready.map((t) => t.id)), () => [h("option", { value: "", text: "Không nhạc nền" }),
      ...ready.map((t) => h("option", { value: t.id, text: t.name }))]);
    bed.value = keep;
  }
}

function renderSinger() {
  const t = data.tracks.find((x) => x.id === mv.track);
  const can = { "": true, muse: Boolean(t?.sing && t?.lines?.length), voice: t?.vocal?.status === "ready" };
  if (!can[mv.singer]) mv.singer = can.voice ? "voice" : can.muse ? "muse" : "";
  const box = $("#mv-singer");
  renderOnce(box, JSON.stringify([mv.track, mv.singer, can]), () => [
    ["", "Không ai hát", "Chỉ hình ảnh theo nhạc. Nhân vật có thể hát nhép nếu bài tải lên có lời."],
    ["muse", "AI ca sĩ hát", can.muse ? "Muse hát đúng lời theo giai điệu mẫu, Studio chỉnh cao độ rồi trộn với nhạc." : "Cần bài hát có lời (Sáng tác bài hát, hoặc Thêm lời ở Thư viện)."],
    ["voice", "Hát nhép giọng đã thu", can.voice ? "Nhân vật hát nhép đúng giọng bạn đã thu trong Phòng thu." : "Cần thu giọng trong Phòng thu trước."],
  ].map(([k, title, text]) => h("button", { type: "button", role: "radio", class: "kind-card sm", "aria-checked": mv.singer === k,
    disabled: !can[k], onclick: () => { mv.singer = k; renderSinger(); preview(); } },
    h("strong", { text: title }), h("span", { text }))));
  $("#mv-sing-opts").hidden = !mv.singer;
  $("#mv-lipsync").hidden = Boolean(mv.singer);
}

let previewTimer = 0;
function preview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => {
    const out = $("#mv-preview");
    if (!out) return;
    if (!mv.track) { out.textContent = "Chọn một bài để xem cách cắt cảnh."; return; }
    try {
      const r = await api("/api/beatvideos/preview", mvBody());
      out.replaceChildren(
        h("span", { class: "stat" }, h("strong", { text: r.shots }), " cảnh"),
        h("span", { class: "stat" }, h("strong", { text: `${r.shortest}–${r.longest}s` }), " mỗi cảnh"),
        h("span", { class: "stat" }, h("strong", { text: mmss(r.seconds) }), " tổng"),
        h("span", { class: "stat" }, h("strong", { text: r.shots }), " lượt dựng Muse"));
    } catch (e) { out.textContent = e.message; }
  }, 250);
}

function mvBody() {
  return { kind: "mv", track: mv.track, brief: $("#mv-brief").value, title: $("#mv-title").value,
    cast: [...mv.cast], lock_mode: mv.lock, aspect: mv.aspect, pace: mv.pace, singer: mv.singer,
    lyric_subs: $("#mv-subs").checked, face_lock: $("#mv-facelock").checked,
    start: Number($("#mv-start").value) || 0, end: Number($("#mv-end").value) || 0,
    rhythm: $("#mv-rhythm").checked, sing: $("#mv-sing").value === "auto" ? "auto" : $("#mv-sing").value === "yes" };
}

const step = (n, title, ...children) => h("div", { class: "mstep" },
  h("div", { class: "mstep-head" }, h("span", { class: "mstep-n", text: n }), h("h3", { text: title })), ...children);

function mvPanel() {
  const track = h("select", { class: "row-select wide", id: "mv-track", "aria-label": "Bài nhạc",
    onchange: (e) => { mv.track = e.target.value; renderSinger(); preview(); } });
  const brief = h("textarea", { id: "mv-brief", rows: 3, maxlength: 1500,
    placeholder: "Ví dụ: Lan hát trên sân thượng lúc hoàng hôn, xen cảnh hai người đạp xe qua phố cổ, cao trào là pháo hoa. Viết \"thay mặt\" để chỉ ghép mặt, \"thay cả người\" để lấy cả trang phục trong ảnh.",
    oninput: () => mvPicker.render() });
  const castBox = h("div", { class: "cast-row", id: "mv-cast" });
  mvPicker = castPicker(castBox, mv.cast, { text: () => $("#mv-brief")?.value || "" });
  return h("div", { class: "mv-form" },
    step(1, "Chọn bài", track, h("div", { class: "field-row" },
      field("Từ giây", h("input", { id: "mv-start", type: "number", min: 0, step: 1, value: 0, class: "num", oninput: preview })),
      field("Đến giây", h("input", { id: "mv-end", type: "number", min: 0, step: 1, placeholder: "hết bài", class: "num", oninput: preview })))),
    step(2, "Ai hát?", h("div", { class: "kind-cards three", id: "mv-singer", role: "radiogroup", "aria-label": "Ai hát" }),
      h("div", { id: "mv-sing-opts", hidden: true },
        h("p", { class: "hint", text: "Ca sĩ là nhân vật đầu tiên bạn chọn ở bước 3, giữ mặt theo ảnh của nhân vật." }),
        h("label", { class: "check" }, h("input", { type: "checkbox", id: "mv-subs", checked: true }),
          h("span", { text: "Chèn lời bài hát lên video (phụ đề theo từng câu hát)" }))),
      h("div", { id: "mv-lipsync" }, field("Hát nhép theo bài", h("select", { class: "row-select", id: "mv-sing" },
        h("option", { value: "auto", text: "Tự nhận theo ý tưởng" }), h("option", { value: "yes", text: "Có, nhân vật hát nhép" }),
        h("option", { value: "no", text: "Không, chỉ hình ảnh" }))))),
    step(3, "Nhân vật và câu chuyện",
      block("Nhân vật giữ mặt", castBox, seg(LOCKS, () => mv.lock, (v) => { mv.lock = v; }, "Cách thay nhân vật")),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "mv-facelock", checked: true }),
        h("span", { text: "Khoá mặt: mỗi cảnh có nhân vật bắt đầu từ một khung hình vẽ theo ảnh thật (tốn thêm lượt vẽ ảnh, mặt giữ đều giữa các cảnh)" })),
      field("Ý tưởng video", brief, "Có ca sĩ hát thì có thể để trống: AI tự dựng MV theo lời bài hát.")),
    step(4, "Hình và nhịp",
      h("div", { class: "field-row" },
        block("Khung hình", seg(ASPECTS.map((a) => [a, a]), () => mv.aspect, (v) => { mv.aspect = v; }, "Khung hình")),
        block("Nhịp cắt", seg(PACES, () => mv.pace, (v) => { mv.pace = v; preview(); }, "Nhịp cắt"))),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "mv-rhythm", checked: true }),
        h("span", { text: "Gửi đoạn nhạc của từng cảnh cho Muse để chuyển động bắt nhịp" })),
      field("Tên video", h("input", { id: "mv-title", maxlength: 80, placeholder: "Mặc định theo tên bài" }))),
    h("div", { class: "go-bar" },
      h("div", { class: "go-stats", id: "mv-preview", role: "status" }),
      h("button", { class: "btn primary glow big", type: "button", text: "Tạo MV",
        onclick: async (e) => {
          e.target.disabled = true;
          const r = await act("/api/beatvideos", "AI đang viết cảnh, Muse sẽ dựng ngay sau đó", mvBody());
          e.target.disabled = false;
          if (r) showTab("da-lam");
        } })));
}

// ---------- voice video ----------
function voiceState() {
  const box = $("#gn-voice");
  if (!box) return;
  box.replaceChildren(gn.upload
    ? h("div", { class: "voice-file" }, h("audio", { src: gn.upload.url, controls: true, preload: "metadata" }),
        h("span", { text: `${mmss(gn.upload.seconds)}, chia thành ${gn.upload.pieces} đoạn theo chỗ ngắt hơi (mỗi đoạn một cảnh)` }))
    : h("span", { class: "hint", text: "Chưa có giọng. Tải file lên hoặc thu âm trực tiếp." }));
}

async function uploadVoice(file) {
  const box = $("#gn-voice");
  box.textContent = "Đang tải lên 0%";
  try {
    gn.upload = await postRaw("/api/voice/upload", file, (p) => { box.textContent = `Đang tải lên ${p}%`; });
    toast("Đã nhận giọng nói");
  } catch (e) { toast(e.message, true); }
  voiceState();
}

let recorder = null;
async function toggleRecord(btn) {
  if (recorder) { recorder.stop(); return; }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    toast("Trình duyệt không cho thu âm ở đây, hãy tải file lên", true); return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const chunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    recorder.onstop = () => {
      stream.getTracks().forEach((t) => t.stop());
      recorder = null;
      btn.textContent = "Thu âm";
      btn.classList.remove("recording");
      const type = chunks[0]?.type || "audio/webm";
      uploadVoice(new File(chunks, `thu-am.${type.includes("ogg") ? "ogg" : "webm"}`, { type }));
    };
    recorder.start();
    btn.textContent = "Dừng thu";
    btn.classList.add("recording");
  } catch { toast("Không mở được micro", true); }
}

function gnPanel() {
  const input = h("input", { type: "file", accept: "audio/*,video/*", hidden: true,
    onchange: (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) uploadVoice(f); } });
  const rec = h("button", { class: "btn sm", type: "button", text: "Thu âm", onclick: (e) => toggleRecord(e.currentTarget) });
  const castBox = h("div", { class: "cast-row", id: "gn-cast" });
  gnPicker = castPicker(castBox, gn.cast, { text: () => $("#gn-scene")?.value || "",
    empty: "Chưa có nhân vật. Thêm ở mục Nhân vật để người nói giữ đúng mặt." });
  return h("div", { class: "mv-form" },
    step(1, "Giọng nói",
      h("div", { class: "voice-pick" }, h("label", { class: "btn sm primary" }, input, "Tải giọng lên"), rec),
      h("div", { id: "gn-voice" }),
      field("Lời nói (tuỳ chọn)", h("textarea", { id: "gn-text", rows: 3, maxlength: 20000,
        placeholder: "Dán lời để làm phụ đề và giúp Muse khớp khẩu hình chuẩn hơn" }))),
    step(2, "Người nói",
      block("Nhân vật (người đầu tiên là người nói)", castBox, seg(LOCKS, () => gn.lock, (v) => { gn.lock = v; }, "Cách thay nhân vật")),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "gn-facelock", checked: true }),
        h("span", { text: "Khoá mặt: mỗi cảnh có nhân vật bắt đầu từ một khung hình vẽ theo ảnh thật (tốn thêm lượt vẽ ảnh, mặt giữ đều giữa các cảnh)" })),
      field("Bối cảnh", h("textarea", { id: "gn-scene", rows: 2, maxlength: 1500, oninput: () => gnPicker.render(),
        placeholder: "Lan ngồi ở quầy bar quán cà phê, ánh nắng chiều qua cửa kính, nói chuyện thân mật với người xem" }))),
    step(3, "Hoàn thiện",
      h("div", { class: "field-row" },
        block("Khung hình", seg(ASPECTS.map((a) => [a, a]), () => gn.aspect, (v) => { gn.aspect = v; }, "Khung hình")),
        field("Nhạc nền", h("select", { class: "row-select", id: "gn-music" }))),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "gn-subs" }), h("span", { text: "Chèn phụ đề từ lời nói" })),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "gn-chain", checked: true }),
        h("span", { text: "Liền mạch: đoạn sau nối khung cuối đoạn trước (cùng bối cảnh)" })),
      field("Tên video", h("input", { id: "gn-title", maxlength: 80, placeholder: "Video nói" }))),
    h("div", { class: "go-bar" },
      h("p", { class: "hint", text: "Giọng gốc của bạn được giữ nguyên trong video cuối, nên tiếng luôn khớp hình." }),
      h("button", { class: "btn primary glow big", type: "button", text: "Tạo video theo giọng",
        onclick: async (e) => {
          if (!gn.upload) { toast("Hãy tải giọng nói lên trước", true); return; }
          e.target.disabled = true;
          const r = await act("/api/beatvideos", "Đang cắt giọng, Muse sẽ dựng từng đoạn", {
            kind: "gn", upload: gn.upload.upload, transcript: $("#gn-text").value, brief: $("#gn-scene").value,
            title: $("#gn-title").value, cast: [...gn.cast], lock_mode: gn.lock, aspect: gn.aspect,
            music: $("#gn-music").value, subtitles: $("#gn-subs").checked, chain: $("#gn-chain").checked,
            face_lock: $("#gn-facelock").checked });
          e.target.disabled = false;
          if (r) showTab("da-lam");
        } })));
}

// ---------- projects ----------
function projectCard(p) {
  const c = p.counts || {};
  const total = (c.done || 0) + (c.failed || 0) + (c.running || 0) + (c.pending || 0);
  const pct = total ? Math.round((c.done || 0) / total * 100) : 0;
  return h("article", { class: "beat-card" + (p.status === "failed" ? " bad" : "") },
    p.url ? videoTile({ id: p.batch, url: p.url, prompt: p.title, kind: "final", aspect: p.aspect, batch: p.batch })
      : h("div", { class: "tile-frame developing", "data-aspect": p.aspect },
          h("span", { class: "state", text: STATUS[p.status] || p.status })),
    h("div", { class: "beat-info" },
      h("span", { class: "beat-kind", text: p.singer ? `${p.label} · ${SINGERS[p.singer] || ""}` : p.label }),
      h("strong", { text: p.title || "" }),
      h("span", { class: "song-meta", text: [`${p.shots || 0} cảnh`, p.seconds ? mmss(p.seconds) : "",
        p.cast?.length ? `Giữ mặt: ${p.cast.join(", ")}` : ""].filter(Boolean).join(" · ") }),
      p.status === "rendering" && total ? h("div", { class: "progress-row" },
        h("progress", { max: 100, value: pct, "aria-label": "Tiến độ dựng" }), h("span", { class: "song-meta", text: `${c.done || 0}/${total} cảnh` })) : null,
      p.step ? h("span", { class: "song-state", text: p.step }) : null,
      p.error ? h("span", { class: "song-state bad", text: p.error }) : null,
      p.warning ? h("span", { class: "hint", text: p.warning }) : null,
      h("div", { class: "song-actions" },
        h("a", { class: "btn sm ghost", href: "#loat", text: "Xem từng cảnh", onclick: () => { sessionStorage.setItem("open-batch", p.batch); } }),
        (c.done && !p.running && p.status !== "joining") ? h("button", { class: "btn sm", type: "button", text: "Ghép lại",
          onclick: () => act(`/api/beatvideos/${p.batch}/assemble`, "Đã ghép lại") }) : null,
        h("button", { class: "btn sm ghost", type: "button", text: "Xoá",
          onclick: () => confirm("Xoá video này và các cảnh của nó?") && act(`/api/beatvideos/${p.batch}/delete`, "Đã xoá") }))));
}

// ---------- view ----------
function build() {
  const root = $("#music-root");
  const upload = h("input", { type: "file", accept: "audio/*,video/*", hidden: true,
    onchange: async (e) => {
      const f = e.target.files[0]; e.target.value = "";
      if (!f) return;
      toast(`Đang tải ${f.name} lên`);
      try { await postRaw("/api/music/upload", f); toast("Đã tải lên, đang nghe nhịp bài"); refreshMusic(); }
      catch (err) { toast(err.message, true); }
    } });
  root.replaceChildren(tabBar(),
    panel("sang-tac", composer()),
    panel("thu-vien", h("div", { class: "mpanel-head" },
      h("p", { class: "hint", text: "Bài AI soạn và bài bạn tải lên. Bài có lời vào được Phòng thu." }),
      h("label", { class: "btn sm" }, upload, "Tải nhạc lên")), h("div", { class: "songs", id: "songs" })),
    panel("phong-thu", boothPanel()),
    panel("mv", mvPanel()),
    panel("gn", gnPanel()),
    panel("da-lam", h("div", { class: "beat-list", id: "beat-projects" })));
  voiceState();
  built = true;
}

export async function refreshMusic() {
  if (!built) build();
  try { data = await api("/api/music"); } catch (e) { toast(e.message, true); return; }
  renderStyles();
  renderInstruments();
  $("#mcount-thu-vien").textContent = data.tracks.length || "";
  const busy = data.projects.filter((p) => ["planning", "rendering", "joining"].includes(p.status)).length;
  $("#mcount-da-lam").textContent = data.projects.length ? (busy ? `${busy} đang làm` : data.projects.length) : "";
  renderSongs();
  const fresh = !$("#mv-track").options.length;
  renderMvTracks();
  if (fresh) { mvPicker.reload(); gnPicker.reload(); preview(); }
  if (!B.playing) renderBooth();
  else renderResult(boothTrack());
  renderOnce($("#beat-projects"), JSON.stringify(data.projects.map((p) => [p.batch, p.status, p.step, p.counts, p.url, p.error])), () =>
    data.projects.length ? data.projects.map(projectCard)
      : [h("div", { class: "empty" }, h("strong", { text: "Chưa có video nào" }), "Tạo MV ở thẻ Video theo nhạc hoặc video nói ở thẻ Video theo giọng nói.")]);
}

export function reloadMusicCast() {
  if (built) { mvPicker.reload(); gnPicker.reload(); }
}
