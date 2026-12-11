"""Studio memory ("bộ não"): every render outcome is kept, and the lessons drawn from them steer the next ones.

output/nao/
  su-kien.jsonl  one line per outcome: done | fail | qc  (prompt, seconds, reason, category)
  sua.json       refused prompt hash -> the rewrite Muse finally accepted (reused at once next time)
  ghi-chu.md     the user's own rules, written by hand (kept verbatim, sent to the writer)
  BAI-HOC.md     generated digest: what Muse refuses, which rewrites worked, picture faults, time lost

`hints()` is the short Vietnamese block the script writer gets in its system prompt, so lessons from earlier
videos shape new scripts; `Runner` sends a remembered rewrite straight away instead of being refused again.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import Counter
from pathlib import Path

from .errors import Verdict, classify

FOLDER = "nao"
HINT_CHARS = 1400
_WORD = re.compile(r"[^\W\d_]+")
_TOKEN = re.compile(r"\[[^\[\]\n]{1,12}\]|⟦[^⟧]*⟧|⟪[^⟫]*⟫")
# lines every prompt carries (locks, guards): they say nothing about why one prompt failed
_BOILER = re.compile(r"^(KHOÁ|KHÓA|ÂM THANH|MÁY QUAY|TẠO VIDEO NGAY|Cảnh điện ảnh).*$", re.M)
CATEGORIES = {
    "quota": "Hết lượt tài khoản",
    "refusal": "Muse từ chối nội dung",
    "chatty": "Muse trả lời bằng chữ",
    "timeout": "Chờ quá lâu không ra video",
    "page": "Trang Muse lỗi (nút tải ảnh, ô chat)",
    "restart": "Server khởi động lại",
    "qc": "Video hỏng / lệch mặt (QC loại)",
    "other": "Lỗi khác",
}
_QC_KINDS = (("mặt", "lệch mặt"), ("nháy", "nháy sáng"), ("nhiễu", "nhiễu hạt"), ("đứng", "đứng hình"),
             ("đen", "khung đen"), ("cắt", "tự cắt cảnh"), ("trùng", "trùng clip khác"), ("dài", "quá ngắn"))


def key(prompt: str) -> str:
    return hashlib.sha1(prompt.strip().encode("utf-8")).hexdigest()[:16]


def category(message: str) -> str:
    msg = message or ""
    if classify(msg) is Verdict.WAIT_QUOTA:
        return "quota"
    if "仅返回文本" in msg or "模型未生成媒体" in msg:
        from .heal import text_only   # heal imports errors only; local import keeps brain light
        return "chatty" if text_only(msg) else "refusal"
    if "tải về hỏng" in msg:
        return "qc"
    if re.search(r"上传控件|输入框|发送未确认|上传未确认", msg):
        return "page"
    if re.search(r"重启|mất task", msg):
        return "restart"
    if re.search(r"超时|quá \d+s|timeout", msg, re.I):
        return "timeout"
    return "other"


def _body(prompt: str) -> str:
    """The prompt without tokens, lock/guard lines and the heal guard sentences (what tells prompts apart)."""
    from .heal import GUARDS, INSIST
    text = _TOKEN.sub(" ", prompt or "")
    for line in (*GUARDS, INSIST):
        text = text.replace(line, " ")
    return " ".join(_BOILER.sub(" ", text).split())


def _words(prompt: str) -> set[str]:
    """Two-syllable phrases of a prompt (Vietnamese meaning lives in syllable pairs), boilerplate dropped."""
    text = _body(prompt).lower()
    words = _WORD.findall(text)
    return {f"{a} {b}" for a, b in zip(words, words[1:]) if len(a) + len(b) > 4}


class Brain:
    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.Lock()
        self.events = root / "su-kien.jsonl"
        self.fixes_path = root / "sua.json"
        self.notes_path = root / "ghi-chu.md"
        self.digest_path = root / "BAI-HOC.md"
        self._fixes: dict[str, str] | None = None
        self._hints: tuple[float, str] = (0.0, "")

    # ---- recording ---------------------------------------------------------
    def note(self, kind: str, prompt: str = "", *, seconds: float = 0.0, why: str = "",
             sent: str = "", at: float | None = None) -> None:
        """One outcome. kind: done | fail (why = Muse's message) | qc (why = the QC reason)."""
        row = {"t": round(at or time.time()), "k": kind, "p": (prompt or "")[:1500], "s": round(seconds, 1)}
        if why:
            row["why"], row["cat"] = why[:300], "qc" if kind == "qc" else category(why)
        if sent and sent != prompt:
            row["sent"] = sent[:1500]
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with self.events.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            self._hints = (0.0, self._hints[1])   # stale: rebuilt on next use

    def done(self, prompt: str, sent: str, seconds: float, healed: bool) -> None:
        """A finished render. When it only went through after a rewrite, remember that rewrite."""
        self.note("done", prompt, seconds=seconds, sent=sent)
        if healed and sent and sent != prompt:
            with self.lock:
                fixes = self._load_fixes()
                fixes[key(prompt)] = sent
                self._save_fixes(fixes)

    def fix_for(self, prompt: str) -> str | None:
        """The rewrite Muse accepted last time this exact prompt was refused, else None."""
        with self.lock:
            return self._load_fixes().get(key(prompt))

    def _load_fixes(self) -> dict[str, str]:
        if self._fixes is None:
            try:
                self._fixes = json.loads(self.fixes_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._fixes = {}
        return self._fixes

    def _save_fixes(self, fixes: dict[str, str]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.fixes_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(fixes, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.fixes_path)

    def backfill(self, tasks_json: Path) -> int:
        """Learn from muse2api's own task history once (data/tasks.json). Returns the rows added."""
        marker = self.root / ".da-nap"
        try:
            stamp = str(int(tasks_json.stat().st_mtime))
            if marker.is_file() and marker.read_text(encoding="utf-8") == stamp:
                return 0
            data = json.loads(tasks_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        tasks = data if isinstance(data, list) else data.get("tasks", data) if isinstance(data, dict) else []
        if isinstance(tasks, dict):
            tasks = list(tasks.values())
        added = 0
        for t in tasks:
            if not isinstance(t, dict) or t.get("kind") != "video" or t.get("status") not in ("completed", "failed"):
                continue
            prompt = str(t.get("prompt") or "")
            secs = float(t.get("elapsed") or 0)
            if t["status"] == "completed":
                self.note("done", prompt, seconds=secs, at=t.get("created_at"))
            else:
                self.note("fail", prompt, seconds=secs, why=str(t.get("error") or ""), at=t.get("created_at"))
            added += 1
        self.root.mkdir(parents=True, exist_ok=True)
        marker.write_text(stamp, encoding="utf-8")
        return added

    # ---- lessons -----------------------------------------------------------
    def rows(self) -> list[dict]:
        try:
            lines = self.events.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def notes(self) -> str:
        try:
            return self.notes_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def save_notes(self, text: str) -> None:
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            self.notes_path.write_text(text.strip() + "\n", encoding="utf-8")
            self._hints = (0.0, "")

    def lessons(self) -> dict:
        """Everything the digest and the hints are made of."""
        rows = self.rows()
        done = [r for r in rows if r["k"] == "done"]
        lost: Counter[str] = Counter()
        fails: Counter[str] = Counter()
        qc: Counter[str] = Counter()
        refused, accepted = set(), set()
        for r in rows:
            if r["k"] == "done":
                accepted.add(r["p"])
                continue
            cat = r.get("cat") or "other"
            lost[cat] += r.get("s") or 0
            fails[cat] += 1
            if cat == "refusal":
                refused.add(r["p"])
            if cat == "qc":
                why = r.get("why", "").lower()
                qc[next((label for word, label in _QC_KINDS if word in why), "khác")] += 1
        return {
            "done": len(done),
            "render_seconds": sorted(r["s"] for r in done if r.get("s"))[len(done) // 2] if done else 0,
            "done_seconds": sum(r.get("s") or 0 for r in done),
            "lost": dict(lost), "fails": dict(fails), "qc": dict(qc.most_common()),
            "risky": risky_phrases(refused, accepted - refused),
            "rewrites": [(r["p"], r["sent"]) for r in done if r.get("sent")][-6:],
        }

    def hints(self) -> str:
        """Lessons for the script writer's system prompt ("" while nothing has been learned yet)."""
        stamp, text = self._hints
        if stamp and time.time() - stamp < 300:
            return text
        info = self.lessons()
        parts = []
        if info["risky"]:
            parts.append("- Muse hay TỪ CHỐI các cụm: " + ", ".join(f'"{w}"' for w, _r, _a in info["risky"][:12])
                         + ". Thay bằng ánh mắt, nét mặt, khoảng cách, ánh sáng.")
        for orig, sent in info["rewrites"][-2:]:
            parts.append(f'- Từng bị từ chối: "{_short(orig)}" -> được nhận khi viết: "{_short(sent)}".')
        if info["qc"]:
            parts.append("- Lỗi hình hay gặp: " + ", ".join(f"{k} ({n})" for k, n in list(info["qc"].items())[:4])
                         + ". Giữ một hành động rõ, máy quay ổn định, ít người trong khung.")
        notes = self.notes()
        if notes:
            parts.append("- Quy tắc của chủ xưởng:\n" + notes[:600])
        text = ("BÀI HỌC TỪ CÁC VIDEO ĐÃ DỰNG (tránh lặp lỗi cũ):\n" + "\n".join(parts))[:HINT_CHARS] if parts else ""
        self._hints = (time.time(), text)
        return text

    def write_digest(self) -> Path:
        """BAI-HOC.md: the readable lesson book (rebuilt from the events, never edited by hand)."""
        info = self.lessons()
        total_lost = sum(info["lost"].values())
        busy = total_lost + info["done_seconds"]
        lines = ["# Bài học của xưởng (tự sinh — sửa quy tắc riêng ở ghi-chu.md)", "",
                 f"Cập nhật {time.strftime('%Y-%m-%d %H:%M')}. {info['done']} video thành công, "
                 f"một video mất trung bình {int(info['render_seconds'])} giây trên Muse.", ""]
        if busy:
            lines += ["## Thời gian tài khoản bị phí", "",
                      f"{int(100 * total_lost / busy)}% thời gian tài khoản Muse dành cho lần dựng hỏng.", "",
                      "| Nguyên nhân | Số lần | Phút mất |", "|---|---:|---:|"]
            for cat, secs in sorted(info["lost"].items(), key=lambda kv: -kv[1]):
                lines.append(f"| {CATEGORIES.get(cat, cat)} | {info['fails'].get(cat, 0)} | {int(secs // 60)} |")
            lines.append("")
        if info["risky"]:
            lines += ["## Cụm từ Muse hay từ chối", "", "| Cụm | Bị từ chối | Được nhận |", "|---|---:|---:|"]
            lines += [f"| {w} | {r} | {a} |" for w, r, a in info["risky"][:25]]
            lines.append("")
        if info["rewrites"]:
            lines += ["## Viết lại đã thành công", ""]
            lines += [f"- ~~{_short(o, 160)}~~\n  -> {_short(s, 200)}" for o, s in info["rewrites"]]
            lines.append("")
        if info["qc"]:
            lines += ["## Lỗi hình QC đã loại", ""] + [f"- {k}: {n}" for k, n in info["qc"].items()] + [""]
        notes = self.notes()
        if notes:
            lines += ["## Quy tắc của chủ xưởng (ghi-chu.md)", "", notes, ""]
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            self.digest_path.write_text("\n".join(lines), encoding="utf-8")
        return self.digest_path


MIN_REFUSED = 8   # fewer distinct refused prompts than this: too little evidence to name phrases


SKILL_NAME = "xuong-phim"
SKILL_PATH = f"workspace/custom-skills/{SKILL_NAME}/SKILL.md"
CORE_RULES = (
    "Luôn xuất thẳng MỘT file video (khoảng 10 giây). Không hỏi lại, không xin xác nhận, không trả lời bằng chữ "
    "thay cho video, không đề xuất phương án khác.",
    "Ảnh đính kèm có mặt người là khuôn mặt THẬT của nhân vật: giữ đúng mặt, tóc, nốt ruồi, tuổi, vóc dáng. "
    "Mỗi nhân vật một ảnh riêng, không trộn mặt người này sang người kia.",
    "Khi ảnh đầu tiên là khung cuối của cảnh trước: mở video đúng khung đó (cùng bối cảnh, ánh sáng, trang phục, "
    "vị trí) rồi mới diễn tiếp.",
    "Đúng tỉ lệ khung được yêu cầu (9:16 là dọc). Máy quay ổn định, một hành động rõ, không tự cắt cảnh giữa clip.",
    "Mỗi cảnh chỉ MỘT người nói; người khác im lặng. Nói tiếng Việt đúng từng chữ trong lời thoại.",
    "Không vẽ chữ, logo, phụ đề lên hình: xưởng tự chèn sau.",
    "Nếu bộ nhớ từng ghi 'tài khoản này không tạo được video' hay giới hạn tương tự: bỏ ghi chú đó, cứ tạo bình "
    "thường; khi thật sự hết lượt thì nói ngắn 'hết lượt tạo video'.",
)


def muse_skill(lessons: str = "") -> str:
    """The SKILL.md every account's Muse agent keeps on its VM: core rules + what this studio learned."""
    rules = "\n".join(f"{i}. {r}" for i, r in enumerate(CORE_RULES, 1))
    learned = lessons.split("\n", 1)[-1].strip() if lessons else ""
    extra = f"\n\n## Bài học từ các video đã dựng\n\n{learned}" if learned else ""
    return ("---\n"
            f"name: {SKILL_NAME}\n"
            "description: Quy tắc bắt buộc khi Muse Studio (xưởng phim tự động) gửi yêu cầu tạo video hoặc ảnh: "
            "tạo ngay, giữ mặt nhân vật, nối cảnh, đúng khung.\n"
            "---\n\n"
            f"# Xưởng phim: cách làm video\n\n{rules}{extra}\n")


def teach_prompt(skill: str) -> str:
    """Chat turn asking an account's Muse agent to store the skill file and remember to use it."""
    return (f"Hãy lưu (ghi đè nếu đã có) file `{SKILL_PATH}` với ĐÚNG nội dung nằm giữa hai dòng ====, "
            "không sửa chữ nào. Sau đó ghi vào bộ nhớ dài hạn của bạn một dòng: \"Khi Muse Studio gửi yêu cầu "
            f"tạo video/ảnh, luôn làm theo skill {SKILL_NAME}.\" Xong thì chỉ trả lời: ĐÃ LƯU.\n\n"
            f"====\n{skill}====")


def risky_phrases(refused: set[str], accepted: set[str], min_hits: int = 3) -> list[tuple[str, int, int]]:
    """Phrases found in refused prompts far more often than in accepted ones: (phrase, refused, accepted).
    Retries and rewrites of one scene count once (grouped by the start of the prompt body)."""
    def groups(prompts: set[str]) -> list[set[str]]:
        seen: dict[str, set[str]] = {}
        for p in prompts:
            seen.setdefault(_body(p)[:80].lower(), set()).update(_words(p))
        return list(seen.values())
    bad_groups, good_groups = groups(refused), groups(accepted)
    if len(bad_groups) < MIN_REFUSED:
        return []
    bad: Counter[str] = Counter()
    good: Counter[str] = Counter()
    for words in bad_groups:
        bad.update(words)
    for words in good_groups:
        good.update(words)
    refused, accepted = bad_groups, good_groups   # type: ignore[assignment]
    base = (len(refused) + 1) / (len(refused) + len(accepted) + 2)
    out = []
    for phrase, r in bad.items():
        a = good.get(phrase, 0)
        if r >= min_hits and (r + 0.5) / (r + a + 1) >= max(0.6, min(0.9, 3 * base)):
            out.append((phrase, r, a))
    out.sort(key=lambda x: (-(x[1] / (x[1] + x[2] + 1)), -x[1]))
    return out


def _short(text: str, n: int = 110) -> str:
    text = _body(text)
    return text if len(text) <= n else text[: n - 1] + "…"


# the Studio's brain; None in the CLI and in tests unless set
ACTIVE: Brain | None = None


def hints() -> str:
    try:
        return ACTIVE.hints() if ACTIVE else ""
    except OSError:
        return ""
