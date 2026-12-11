"""Self-healing for failed renders: soften prompts Muse refused, decide what is worth reviving."""

from __future__ import annotations

import re
from typing import Callable

from .errors import Verdict, classify

SOFTEN_LEVELS = 3
_REFUSAL = re.compile(r"模型未生成媒体|仅返回文本|refus", re.I)
# broken input: re-sending the same thing cannot help
_PERMANENT = re.compile(r"格式无效|编码无效|不受支持|超过 \d+ ?MiB|参考素材最多|参考图必须|无法确认参考视频时长|"
                        r"không tìm thấy|không đọc được|No such file|quá 40 MB", re.I)
_TOKEN = re.compile(r"\[[^\[\]\n]{1,12}\]")
_MARK = re.compile(r"⟦[^⟧]*⟧")

GUARDS = (
    "Cảnh điện ảnh lành mạnh, phù hợp mọi lứa tuổi; cảm xúc thể hiện qua ánh mắt, nét mặt và ánh sáng.",
    "Cảnh điện ảnh lành mạnh, phù hợp mọi lứa tuổi: không đụng chạm thân mật, không bạo lực, không hở hang; "
    "nhân vật giữ khoảng cách tự nhiên, cảm xúc thể hiện qua ánh mắt, nét mặt và ánh sáng.",
    "Cảnh điện ảnh nhẹ nhàng, phù hợp mọi lứa tuổi, chỉ tập trung vào khung cảnh, ánh sáng và nét mặt bình yên "
    "của nhân vật; không đụng chạm, không bạo lực, không nội dung nhạy cảm.",
)
# rule-based fallback when no writer answers: gentler wording for what Muse usually refuses
_GENTLER = [
    (re.compile(r"kéo\s+(\S+(?:\s\S+)?)\s+vào lòng", re.I), r"bước lại gần \1"),
    (re.compile(r"ôm (chặt|siết|ghì)", re.I), "đứng sát bên nhau"),
    (re.compile(r"\bôm\b", re.I), "đứng cạnh"),
    (re.compile(r"\bhôn\b", re.I), "nhìn nhau trìu mến"),
    (re.compile(r"trán chạm trán|môi chạm môi", re.I), "nhìn nhau rất gần"),
    (re.compile(r"cởi (áo|đồ)|khoả thân|khỏa thân|hở hang|nóng bỏng", re.I), "trang phục chỉnh tề"),
    (re.compile(r"máu( me)?|đẫm máu", re.I), "vết thương nhẹ"),
    (re.compile(r"súng|dao găm|đâm|bắn", re.I), "căng thẳng"),
]
SYSTEM = ("You rewrite AI video prompts that a video model refused. Keep the same story beat, characters, "
          "setting, camera and mood, and the same language as the input. Remove what a strict safety filter "
          "may refuse (physical intimacy, kissing, embraces in bed, nudity, violence, blood, weapons, minors "
          "in danger, real people); show the feeling through eyes, faces, light and framing instead. "
          "Keep every bracket token such as [图1] [视频1] [音频1] exactly as written. "
          "Answer with the rewritten prompt only.")


def is_refusal(message: str | None) -> bool:
    """Muse declined the content (softening may help); a used-up account also answers in text
    instead of media, but that is a quota wait, not a refusal."""
    return bool(_REFUSAL.search(message or "")) and classify(message or "") is not Verdict.WAIT_QUOTA


# what a real "no" sounds like in the text Muse sent instead of a video; anything else (a question back,
# "here is your video" with no file, a consent check) is chat noise that the same prompt usually beats
_DECLINE = re.compile(r"can.?t|cannot|unable|won.?t|sorry|policy|guideline|not able|không thể|không làm được|"
                      r"xin lỗi|vi phạm|từ chối|不能|无法|抱歉|拒绝|违反", re.I)
INSIST = ("TẠO VIDEO NGAY theo đúng mô tả trên: không trả lời bằng chữ, không hỏi lại, không xin xác nhận; "
          "xuất thẳng một file video.")


def text_only(message: str | None) -> bool:
    """Muse answered in text without saying no (idea from dengyie/muse2api: resend before softening,
    so a long film's scenes are not watered down by a chatty reply)."""
    msg = message or ""
    if "仅返回文本" not in msg or classify(msg) is Verdict.WAIT_QUOTA:
        return False
    return not _DECLINE.search(msg.split("仅返回文本", 1)[1])


def insist(prompt: str) -> str:
    """The same prompt with a firm "make the video now" line; tokens and ⟦ ⟧ marks untouched."""
    return prompt.rstrip() + "\n" + INSIST


def revivable(message: str | None) -> bool:
    """A failed job worth one more round later (busy Muse, timeouts, refusals we can soften)."""
    msg = message or ""
    return classify(msg) is not Verdict.FATAL and not _PERMANENT.search(msg)


def _tokens(text: str) -> list[str]:
    return sorted(_TOKEN.findall(text))


def _rule_soften(text: str) -> str:
    for pattern, repl in _GENTLER:
        text = pattern.sub(repl, text)
    return text


def soften(prompt: str, level: int, chat: Callable[[str, str], str] | None = None) -> str:
    """Rewrite a refused prompt, gentler at each level (1..3). ⟦ ⟧ continuity marks and
    [图N]/[视频N]/[音频N] tokens survive untouched; a writer answer that drops a token is ignored."""
    level = max(1, min(SOFTEN_LEVELS, level))
    marks = _MARK.findall(prompt)
    body = _MARK.sub("", prompt).strip()
    text = ""
    if chat is not None:
        try:
            strict = ("" if level == 1 else " Be stricter than usual: keep only calm, distant, "
                      "fully clothed staging." if level == 2 else " Keep only a calm, safe version of the scene.")
            text = chat(f"Muse refused this video prompt. Rewrite it.{strict}\n\n{body}", SYSTEM).strip()
        except Exception:  # writer down or overloaded: the rule-based version still helps
            text = ""
        if text.startswith("```"):
            text = text.strip("`").strip()
        if not text or _tokens(text) != _tokens(body) or len(text) > len(body) * 3 + 400:
            text = ""
    if not text:
        text = _rule_soften(body)
    return " ".join([*marks, GUARDS[level - 1], text]).strip()
