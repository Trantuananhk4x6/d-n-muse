// Nhạc & Giọng: AI songs + uploads (beat grid), videos cut on the beat, videos driven by a voice.
import { $, h, api, toast, postRaw, castPicker, videoTile, renderOnce } from "./core.js";

const LEVEL = { low: "Lắng", mid: "Vừa", high: "Cao trào" };
const LOCKS = [["auto", "Tự hiểu theo mô tả"], ["mat", "Chỉ thay mặt"], ["nguoi", "Thay cả người"]];
const ASPECTS = ["9:16", "16:9", "1:1"];
const PACES = [["cham", "Chậm"], ["vua", "Vừa"], ["nhanh", "Nhanh"]];
const STATUS = { planning: "Đang chuẩn bị", rendering: "Đang dựng", joining: "Đang ghép", done: "Xong", failed: "Lỗi" };

let data = { tracks: [], styles: [], projects: [] };
let built = false;
const mv = { track: "", aspect: "9:16", pace: "vua", lock: "auto", cast: new Set() };
const gn = { upload: null, aspect: "9:16", lock: "auto", cast: new Set() };
let mvPicker, gnPicker;

const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;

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

// ---------- library ----------
function trackCard(t) {
  const meta = [t.source === "ai" ? "AI soạn" : "Tải lên", t.bpm ? `${Math.round(t.bpm)} BPM` : "",
                t.seconds ? mmss(t.seconds) : ""].filter(Boolean).join(" · ");
  const total = t.seconds || 1;
  const bar = h("div", { class: "song-map", "aria-label": "Các đoạn của bài" },
    (t.sections || []).map((s) => h("span", { class: `sec ${s.level}`, title: `${s.name}: ${mmss(s.start)}–${mmss(s.end)} (${LEVEL[s.level]})`,
      style: `flex:${Math.max(0.5, (s.end - s.start) / total * 100)}` })));
  return h("article", { class: "song" + (t.status === "failed" ? " bad" : "") },
    h("div", { class: "song-head" },
      h("strong", { text: t.name || "Bài nhạc" }), h("span", { class: "song-meta", text: meta })),
    t.busy ? h("div", { class: "song-state", text: t.step || "Đang làm" })
      : t.status === "failed" ? h("div", { class: "song-state bad", text: t.error || "Chưa làm được" }) : null,
    t.url && t.status === "ready" ? h("audio", { src: t.url, controls: true, preload: "none" }) : null,
    t.sections?.length ? bar : null,
    t.warning ? h("p", { class: "hint", text: t.warning }) : null,
    h("div", { class: "song-actions" },
      t.status === "ready" ? h("button", { class: "btn sm primary", type: "button", text: "Làm video theo bài này",
        onclick: () => { mv.track = t.id; renderMvTracks(); $("#mv-panel").scrollIntoView({ behavior: "smooth" }); preview(); } }) : null,
      t.status === "failed" ? h("button", { class: "btn sm", type: "button", text: "Thử lại",
        onclick: () => act(`/api/music/${t.id}/retry`, "Đang làm lại") }) : null,
      h("button", { class: "btn sm ghost", type: "button", text: "Xoá",
        onclick: () => confirm(`Xoá bài "${t.name}"?`) && act(`/api/music/${t.id}/delete`, "Đã xoá") })));
}

async function act(url, msg, body = {}) {
  try { const r = await api(url, body); if (msg) toast(msg); await refreshMusic(); return r; }
  catch (e) { toast(e.message, true); return null; }
}

function composer() {
  const brief = h("textarea", { rows: 3, maxlength: 800, id: "song-brief",
    placeholder: "Ví dụ: nhạc nền vui tươi cho video review quán cà phê sáng, có cao trào ở giữa" });
  const style = h("select", { class: "row-select", id: "song-style" });
  const secs = h("select", { class: "row-select", id: "song-seconds" },
    [30, 45, 60, 90, 120, 180].map((s) => h("option", { value: s, text: mmss(s), selected: s === 60 })));
  const name = h("input", { id: "song-name", maxlength: 60, placeholder: "Tên bài (tuỳ chọn)" });
  const go = h("button", { class: "btn primary", type: "button", text: "Tạo nhạc bằng AI",
    onclick: async () => {
      go.disabled = true;
      const r = await act("/api/music/compose", "AI đang soạn và chơi bài nhạc", {
        brief: brief.value, style: style.value, seconds: Number(secs.value), name: name.value });
      go.disabled = false;
      if (r) { brief.value = ""; name.value = ""; }
    } });
  return h("div", { class: "song-form" },
    field("Mô tả bài nhạc", brief),
    h("div", { class: "field-row" }, field("Phong cách", style), field("Độ dài", secs), field("Tên", name), go),
    h("div", { class: "inst-state", id: "inst-state", "aria-live": "polite" }),
    h("p", { class: "hint", text: "Nhạc không lời, AI soạn hợp âm, nhịp và cao trào rồi tự chơi và master. Bạn toàn quyền sử dụng." }));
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
      h("span", { text: s.error || "Bài nhạc đang chơi bằng nhạc cụ tổng hợp. Tải bộ nhạc cụ thu âm thật để piano, dây, trống nghe như thật." }),
      h("button", { class: "btn sm", type: "button", text: `Tải bộ nhạc cụ thật (~${s.size_mb || 160} MB, một lần)`,
        onclick: () => act("/api/music/instruments", "Đang tải bộ nhạc cụ thật") })];
  });
}

function renderStyles() {
  const sel = $("#song-style");
  if (!sel || sel.options.length) return;
  sel.append(h("option", { value: "", text: "AI tự chọn" }), ...data.styles.map((s) => h("option", { value: s.key, text: s.label })));
}

// ---------- music video ----------
function renderMvTracks() {
  const sel = $("#mv-track");
  if (!sel) return;
  const ready = data.tracks.filter((t) => t.status === "ready");
  const before = mv.track;
  if (!mv.track || !ready.some((t) => t.id === mv.track)) mv.track = ready[0]?.id || "";
  if (mv.track !== before) preview();          // a song just became ready (or was deleted)
  renderOnce(sel, JSON.stringify([ready.map((t) => t.id), mv.track]), () => ready.length
    ? ready.map((t) => h("option", { value: t.id, text: `${t.name} (${mmss(t.seconds)}, ${Math.round(t.bpm)} BPM)`, selected: t.id === mv.track }))
    : [h("option", { value: "", text: "Chưa có bài nào, tạo hoặc tải nhạc lên ở trên" })]);
  const bed = $("#gn-music");
  if (bed) {
    const keep = bed.value;
    renderOnce(bed, JSON.stringify(ready.map((t) => t.id)), () => [h("option", { value: "", text: "Không nhạc nền" }),
      ...ready.map((t) => h("option", { value: t.id, text: t.name }))]);
    bed.value = keep;
  }
}

let previewTimer = 0;
function preview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => {
    const out = $("#mv-preview");
    if (!mv.track) { out.textContent = ""; return; }
    try {
      const r = await api("/api/beatvideos/preview", mvBody());
      out.textContent = `${r.shots} cảnh cắt đúng phách, mỗi cảnh ${r.shortest}–${r.longest} giây, tổng ${mmss(r.seconds)}. Tốn ${r.shots} lượt dựng Muse.`;
    } catch (e) { out.textContent = e.message; }
  }, 250);
}

function mvBody() {
  return { kind: "mv", track: mv.track, brief: $("#mv-brief").value, title: $("#mv-title").value,
    cast: [...mv.cast], lock_mode: mv.lock, aspect: mv.aspect, pace: mv.pace,
    start: Number($("#mv-start").value) || 0, end: Number($("#mv-end").value) || 0,
    rhythm: $("#mv-rhythm").checked, sing: $("#mv-sing").value === "auto" ? "auto" : $("#mv-sing").value === "yes" };
}

function mvPanel() {
  const track = h("select", { class: "row-select wide", id: "mv-track", onchange: (e) => { mv.track = e.target.value; preview(); } });
  const brief = h("textarea", { id: "mv-brief", rows: 3, maxlength: 1500,
    placeholder: "Ý tưởng: Lan đi dạo phố đêm Hà Nội, gặp Minh ở quán cà phê, cao trào là cảnh hai người chạy dưới mưa. Viết \"thay mặt\" để chỉ ghép mặt, \"thay cả người\" để lấy cả trang phục trong ảnh.",
    oninput: () => mvPicker.render() });
  const castBox = h("div", { class: "cast-row", id: "mv-cast" });
  mvPicker = castPicker(castBox, mv.cast, { text: () => $("#mv-brief")?.value || "" });
  const range = h("div", { class: "field-row" },
    field("Từ giây", h("input", { id: "mv-start", type: "number", min: 0, step: 1, value: 0, class: "num", oninput: preview })),
    field("Đến giây", h("input", { id: "mv-end", type: "number", min: 0, step: 1, placeholder: "hết bài", class: "num", oninput: preview })));
  return h("section", { class: "panel", id: "mv-panel", "aria-labelledby": "h-mv" },
    h("header", { class: "panel-head" }, h("h2", { id: "h-mv", class: "subtitle", text: "Video theo nhạc" }),
      h("span", { class: "panel-meta", text: "Cảnh cắt đúng phách, cao trào cắt nhanh, đoạn lắng cắt chậm" })),
    h("div", { class: "panel-body" },
      field("Bài nhạc", track),
      field("Ý tưởng video", brief),
      h("div", { class: "field" }, h("span", { text: "Nhân vật giữ mặt" }), castBox,
        seg(LOCKS, () => mv.lock, (v) => { mv.lock = v; }, "Cách thay nhân vật")),
      h("div", { class: "field-row" },
        field("Khung hình", seg(ASPECTS.map((a) => [a, a]), () => mv.aspect, (v) => { mv.aspect = v; }, "Khung hình")),
        field("Nhịp cắt", seg(PACES, () => mv.pace, (v) => { mv.pace = v; preview(); }, "Nhịp cắt")),
        field("Hát nhép", h("select", { class: "row-select", id: "mv-sing" },
          h("option", { value: "auto", text: "Tự nhận theo ý tưởng" }), h("option", { value: "yes", text: "Có, nhân vật hát" }),
          h("option", { value: "no", text: "Không, chỉ hình ảnh" })))),
      range,
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "mv-rhythm", checked: true }),
        h("span", { text: "Gửi đoạn nhạc của từng cảnh cho Muse để chuyển động bắt nhịp" })),
      field("Tên video", h("input", { id: "mv-title", maxlength: 80, placeholder: "Mặc định theo tên bài" })),
      h("p", { class: "hint", id: "mv-preview", role: "status" }),
      h("button", { class: "btn primary glow", type: "button", text: "Tạo video theo nhạc",
        onclick: async (e) => {
          e.target.disabled = true;
          const r = await act("/api/beatvideos", "AI đang viết cảnh, Muse sẽ dựng ngay sau đó", mvBody());
          e.target.disabled = false;
          if (r) $("#beat-projects").scrollIntoView({ behavior: "smooth" });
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
  return h("section", { class: "panel", id: "gn-panel", "aria-labelledby": "h-gn" },
    h("header", { class: "panel-head" }, h("h2", { id: "h-gn", class: "subtitle", text: "Video theo giọng nói" }),
      h("span", { class: "panel-meta", text: "Nhân vật nói đúng giọng bạn, khẩu hình khớp từng câu" })),
    h("div", { class: "panel-body" },
      h("div", { class: "field" }, h("span", { text: "Giọng nói" }),
        h("div", { class: "voice-pick" }, h("label", { class: "btn sm primary" }, input, "Tải giọng lên"), rec),
        h("div", { id: "gn-voice" })),
      field("Lời nói (tuỳ chọn)", h("textarea", { id: "gn-text", rows: 3, maxlength: 20000,
        placeholder: "Dán lời để làm phụ đề và giúp Muse khớp khẩu hình chuẩn hơn" })),
      h("div", { class: "field" }, h("span", { text: "Người nói (nhân vật đầu tiên)" }), castBox,
        seg(LOCKS, () => gn.lock, (v) => { gn.lock = v; }, "Cách thay nhân vật")),
      field("Bối cảnh", h("textarea", { id: "gn-scene", rows: 2, maxlength: 1500, oninput: () => gnPicker.render(),
        placeholder: "Lan ngồi ở quầy bar quán cà phê, ánh nắng chiều qua cửa kính, nói chuyện thân mật với người xem" })),
      h("div", { class: "field-row" },
        field("Khung hình", seg(ASPECTS.map((a) => [a, a]), () => gn.aspect, (v) => { gn.aspect = v; }, "Khung hình")),
        field("Nhạc nền", h("select", { class: "row-select", id: "gn-music" }))),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "gn-subs" }), h("span", { text: "Chèn phụ đề từ lời nói" })),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "gn-chain", checked: true }),
        h("span", { text: "Liền mạch: đoạn sau nối khung cuối đoạn trước (cùng bối cảnh)" })),
      field("Tên video", h("input", { id: "gn-title", maxlength: 80, placeholder: "Video nói" })),
      h("button", { class: "btn primary glow", type: "button", text: "Tạo video theo giọng",
        onclick: async (e) => {
          if (!gn.upload) { toast("Hãy tải giọng nói lên trước", true); return; }
          e.target.disabled = true;
          const r = await act("/api/beatvideos", "Đang cắt giọng, Muse sẽ dựng từng đoạn", {
            kind: "gn", upload: gn.upload.upload, transcript: $("#gn-text").value, brief: $("#gn-scene").value,
            title: $("#gn-title").value, cast: [...gn.cast], lock_mode: gn.lock, aspect: gn.aspect,
            music: $("#gn-music").value, subtitles: $("#gn-subs").checked, chain: $("#gn-chain").checked });
          e.target.disabled = false;
          if (r) $("#beat-projects").scrollIntoView({ behavior: "smooth" });
        } }),
      h("p", { class: "hint", text: "Giọng gốc của bạn được giữ nguyên trong video cuối, nên tiếng luôn khớp hình. Độ khớp khẩu hình tuỳ Muse." })));
}

// ---------- projects ----------
function projectCard(p) {
  const c = p.counts || {};
  const total = (c.done || 0) + (c.failed || 0) + (c.running || 0) + (c.pending || 0);
  const progress = p.status === "rendering" && total ? ` ${c.done || 0}/${total} cảnh` : "";
  return h("article", { class: "beat-card" + (p.status === "failed" ? " bad" : "") },
    p.url ? videoTile({ id: p.batch, url: p.url, prompt: p.title, kind: "final", aspect: p.aspect, batch: p.batch })
      : h("div", { class: "tile-frame developing", "data-aspect": p.aspect },
          h("span", { class: "state", text: (STATUS[p.status] || p.status) + progress })),
    h("div", { class: "beat-info" },
      h("span", { class: "beat-kind", text: p.label }),
      h("strong", { text: p.title || "" }),
      h("span", { class: "song-meta", text: [`${p.shots || 0} cảnh`, p.seconds ? mmss(p.seconds) : "",
        p.cast?.length ? `Giữ mặt: ${p.cast.join(", ")}` : ""].filter(Boolean).join(" · ") }),
      p.step ? h("span", { class: "song-state", text: p.step + progress }) : null,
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
  root.replaceChildren(
    h("section", { class: "panel", "aria-labelledby": "h-songs" },
      h("header", { class: "panel-head" }, h("h2", { id: "h-songs", class: "subtitle", text: "Thư viện nhạc" }),
        h("span", { class: "panel-meta", id: "songs-meta" }),
        h("label", { class: "btn sm" }, upload, "Tải nhạc lên")),
      h("div", { class: "panel-body" }, composer(), h("div", { class: "songs", id: "songs" }))),
    mvPanel(), gnPanel(),
    h("section", { class: "panel", "aria-labelledby": "h-beat" },
      h("header", { class: "panel-head" }, h("h2", { id: "h-beat", class: "subtitle", text: "Video đã làm" })),
      h("div", { class: "panel-body beat-list", id: "beat-projects" })));
  voiceState();
  built = true;
}

export async function refreshMusic() {
  if (!built) build();
  try { data = await api("/api/music"); } catch (e) { toast(e.message, true); return; }
  renderStyles();
  renderInstruments();
  $("#songs-meta").textContent = data.tracks.length ? `${data.tracks.length} bài` : "";
  renderOnce($("#songs"), JSON.stringify(data.tracks.map((t) => [t.id, t.status, t.step, t.name, t.url])), () =>
    data.tracks.length ? data.tracks.map(trackCard)
      : [h("div", { class: "empty" }, h("strong", { text: "Chưa có bài nhạc" }), "Mô tả bài nhạc ở trên để AI soạn, hoặc tải bài của bạn lên.")]);
  const fresh = !$("#mv-track").options.length;
  renderMvTracks();
  if (fresh) { mvPicker.reload(); gnPicker.reload(); preview(); }
  renderOnce($("#beat-projects"), JSON.stringify(data.projects.map((p) => [p.batch, p.status, p.step, p.counts, p.url, p.error])), () =>
    data.projects.length ? data.projects.map(projectCard)
      : [h("div", { class: "empty" }, h("strong", { text: "Chưa có video nào" }), "Tạo video theo nhạc hoặc theo giọng nói ở trên.")]);
}

export function reloadMusicCast() {
  if (built) { mvPicker.reload(); gnPicker.reload(); }
}
