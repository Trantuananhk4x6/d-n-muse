// Tài khoản page extras: one-click Muse login windows and the studio's memory ("Bộ não").
import { $, h, api, toast } from "./core.js";

const LOGIN_STATE = { mo: "Đang mở", cho: "Chờ bạn đăng nhập", luu: "Đang lưu", xong: "Xong", loi: "Lỗi" };
const TEACH_STATE = { cho: "Chờ", dang: "Đang dạy", xong: "Đã nhớ", xem: "Muse trả lời khác, xem lại", loi: "Lỗi" };
let loginTimer = 0;

function renderLogins(data, onDone) {
  const list = $("#login-list");
  $("#login-no-browser").hidden = data.browser !== false;
  list.replaceChildren(...data.logins.map((j) => h("li", { class: `login-row is-${j.state}` },
    h("strong", { text: j.label || j.email || "Tài khoản mới" }),
    h("span", { class: "login-state", text: LOGIN_STATE[j.state] || j.state }),
    h("span", { class: "login-msg", text: j.message }))));
  list.hidden = !data.logins.length;
  const busy = data.logins.some((j) => !["xong", "loi"].includes(j.state));
  clearTimeout(loginTimer);
  if (busy) loginTimer = setTimeout(() => pollLogins(onDone), 2000);
  else if (data.logins.some((j) => j.state === "xong")) onDone();
}

async function pollLogins(onDone) {
  try { renderLogins(await api("/api/logins"), onDone); } catch { /* next refresh */ }
}

function renderBrain(b) {
  $("#brain-digest").textContent = b.digest;
  const notes = $("#brain-notes");
  if (document.activeElement !== notes && !notes.dataset.dirty) notes.value = b.notes;
  const teach = Object.values(b.teach || {});
  $("#teach-list").replaceChildren(...teach.map((t) => h("li", { class: `login-row is-${t.state}` },
    h("strong", { text: t.label }), h("span", { class: "login-state", text: TEACH_STATE[t.state] || t.state }),
    t.note ? h("span", { class: "login-msg", text: t.note }) : null)));
  $("#teach-list").hidden = !teach.length;
}

export async function refreshBrain() {
  const box = $("#brain");
  if (!box || !box.open) return;
  try { renderBrain(await api("/api/brain")); } catch (e) { $("#brain-digest").textContent = e.message; }
}

export function initAccountsExtra(onAccountsChanged) {
  if (!$("#login-form")) return;
  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.submitter; btn.disabled = true;
    try {
      renderLogins(await api("/api/accounts/login", { emails: $("#login-emails").value }), onAccountsChanged);
      $("#login-emails").value = "";
      toast("Đã mở cửa sổ đăng nhập. Làm xong trong cửa sổ đó, Studio tự lưu tài khoản.");
    } catch (err) { toast(err.message, true); }
    finally { btn.disabled = false; }
  });
  $("#brain").addEventListener("toggle", refreshBrain);
  $("#brain-notes").addEventListener("input", (e) => { e.target.dataset.dirty = "1"; });
  $("#brain-save").addEventListener("click", async () => {
    try {
      renderBrain(await api("/api/brain", { notes: $("#brain-notes").value }));
      delete $("#brain-notes").dataset.dirty;
      toast("Đã lưu quy tắc. Lần viết kịch bản sau sẽ theo.");
    } catch (err) { toast(err.message, true); }
  });
  $("#brain-teach").addEventListener("click", async () => {
    try {
      await api("/api/brain/teach", {});
      toast("Đang dạy từng tài khoản Muse, mỗi tài khoản khoảng một phút.");
      refreshBrain();
    } catch (err) { toast(err.message, true); }
  });
  pollLogins(onAccountsChanged);
}
