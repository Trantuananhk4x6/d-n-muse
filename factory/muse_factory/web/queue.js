// Hàng đợi: everything the studio is doing, like a render farm queue (ComfyUI-style):
// renders running now (with how long they have taken vs. the usual time), what waits per batch
// with an ETA from real render times, and the background chores (writing, drawing, joining).
import { $, h, api, toast, renderOnce } from "./core.js";

const dur = (s) => {
  s = Math.max(0, Math.round(s || 0));
  if (s < 60) return `${s} giây`;
  const m = Math.floor(s / 60), r = s % 60;
  if (m < 60) return r ? `${m} phút ${r} giây` : `${m} phút`;
  return `${Math.floor(m / 60)} giờ ${m % 60} phút`;
};

function link(batch) {
  return batch.startsWith("phim-") ? `#phim/${batch.slice(5)}` : `#loat`;
}

function runningCard(r, avg) {
  const over = r.elapsed > avg * 1.6;
  return h("li", { class: "q-run" + (over ? " slow" : "") },
    h("div", { class: "q-run-head" },
      h("a", { href: link(r.batch), class: "q-title", text: r.title }),
      h("span", { class: "q-job", text: r.job }),
      h("span", { class: "q-time", text: dur(r.elapsed) + (r.attempts > 1 ? `, lần ${r.attempts}` : "") })),
    h("div", { class: "q-bar", role: "progressbar", "aria-valuemin": 0, "aria-valuemax": 100,
      "aria-valuenow": Math.round(r.progress * 100), "aria-label": `Ước tính tiến độ ${r.job}` },
      h("span", { style: `width:${Math.round(r.progress * 100)}%` })),
    h("p", { class: "q-prompt", text: r.prompt }),
    over ? h("p", { class: "q-note", text: "Lâu hơn thường lệ: Muse đang bận, Studio vẫn chờ và không tính lượt." }) : null);
}

function batchRow(b) {
  const state = b.paused ? "Đã tạm dừng" : !b.active ? "Chưa chạy" : b.running ? "Đang dựng" : "Chờ đến lượt";
  return h("li", { class: "q-batch" },
    h("a", { href: link(b.batch), class: "q-title", text: b.title }),
    h("span", { class: "q-counts" },
      h("b", { text: String(b.running) }), " đang dựng · ", h("b", { text: String(b.waiting) }), " chờ · ",
      `${b.done}/${b.total} xong` + (b.failed ? ` · ${b.failed} lỗi` : "")),
    h("span", { class: "q-eta" + (b.paused ? " paused" : ""), text: state }),
    h("div", { class: "q-actions" },
      b.paused || !b.active
        ? h("button", { class: "btn sm", type: "button", text: "Chạy tiếp", onclick: () => act(b.batch, "start", "Đã chạy tiếp") })
        : h("button", { class: "btn sm ghost", type: "button", text: "Tạm dừng", onclick: () => act(b.batch, "stop", "Đã tạm dừng") })));
}

async function act(batch, verb, msg) {
  try { await api(`/api/batches/${encodeURIComponent(batch)}/${verb}`, {}); toast(msg); refreshQueue(); }
  catch (e) { toast(e.message, true); }
}

export async function refreshQueue() {
  const root = $("#queue-root");
  let q;
  try { q = await api("/api/queue"); } catch (e) { root.replaceChildren(h("p", { class: "empty", text: e.message })); return; }
  const idle = !q.running.length && !q.batches.length && !q.chores.length;
  renderOnce(root, JSON.stringify(q), () => [
    h("section", { class: "q-summary", "aria-label": "Tóm tắt" },
      h("div", { class: "q-stat" }, h("strong", { text: `${q.slots.used}/${q.slots.capacity}` }), h("span", { text: "lượt dựng đang dùng" })),
      h("div", { class: "q-stat" }, h("strong", { text: String(q.batches.reduce((n, b) => n + b.waiting, 0)) }), h("span", { text: "cảnh đang chờ" })),
      h("div", { class: "q-stat" }, h("strong", { text: dur(q.render_seconds) }), h("span", { text: "một cảnh thường mất" })),
      h("div", { class: "q-stat" }, h("strong", { text: q.eta ? dur(q.eta) : "—" }), h("span", { text: "hết hàng đợi sau" }))),
    idle ? h("div", { class: "empty" }, h("strong", { text: "Không có việc nào đang chạy" }),
      "Dựng phim, tạo video hay soạn nhạc thì tiến độ hiện ở đây.") : null,
    q.running.length ? h("section", { class: "panel" },
      h("header", { class: "panel-head" }, h("h2", { class: "subtitle", text: "Đang dựng" })),
      h("ol", { class: "panel-body q-list" }, q.running.map((r) => runningCard(r, q.render_seconds)))) : null,
    q.batches.length ? h("section", { class: "panel" },
      h("header", { class: "panel-head" }, h("h2", { class: "subtitle", text: "Theo lô" })),
      h("ul", { class: "panel-body q-list" }, q.batches.map(batchRow))) : null,
    q.chores.length ? h("section", { class: "panel" },
      h("header", { class: "panel-head" }, h("h2", { class: "subtitle", text: "Việc nền" })),
      h("ul", { class: "panel-body q-list" }, q.chores.map((c) =>
        h("li", { class: "q-chore" }, h("span", { class: "q-spin", "aria-hidden": "true" }),
          h("span", { text: c.label }), c.title ? h("span", { class: "q-job", text: c.title }) : null)))) : null,
  ].filter(Boolean));
}

// nav badge: renders running + waiting in active batches (from the overview poll)
export function queueBadge(overview) {
  const badge = $("#queue-badge");
  if (!badge) return;
  const n = (overview?.batches || []).filter((b) => b.running)
    .reduce((sum, b) => sum + (b.counts?.running || 0) + (b.counts?.pending || 0), 0);
  badge.hidden = !n;
  badge.textContent = n > 99 ? "99+" : String(n);
}
