"""Camera presets for Tạo video (Veo / Seedance style camera control).

The composer offers a handful of named moves; the chosen one becomes a plain "MÁY QUAY:" line
appended to the prompt, so Muse gets one clear, physical instruction instead of a vague mood.
"" (Tự chọn) adds nothing: the prompt or the writer decides.
"""

from __future__ import annotations

from .errors import FactoryError

PRESETS: dict[str, tuple[str, str]] = {   # key -> (label in the UI, instruction for Muse)
    "": ("Tự chọn", ""),
    "tinh": ("Máy tĩnh", "đặt cố định trên chân máy, khung hình đứng yên suốt clip, chỉ nhân vật chuyển động"),
    "day-vao": ("Đẩy vào", "dolly đẩy vào chậm và đều về phía chủ thể từ đầu đến cuối clip"),
    "keo-ra": ("Kéo ra", "dolly kéo lùi chậm, mở dần ra để lộ toàn bộ bối cảnh"),
    "lia": ("Lia ngang", "lia ngang chậm và đều theo hành động, không giật"),
    "quay-quanh": ("Quay quanh", "đi vòng cung quanh chủ thể khoảng 90 độ, chủ thể luôn ở giữa khung"),
    "flycam": ("Flycam", "flycam bay cao chậm rãi tiến tới, nhìn toàn cảnh từ trên cao rồi hạ dần"),
    "cam-tay": ("Cầm tay", "cầm tay rung nhẹ tự nhiên như quay bằng điện thoại, gần gũi, chân thực"),
    "theo": ("Theo nhân vật", "steadicam bám theo nhân vật khi họ di chuyển, giữ khoảng cách không đổi"),
}


def options() -> list[dict[str, str]]:
    """What the composer lists, in order."""
    return [{"key": k, "label": label} for k, (label, _text) in PRESETS.items()]


def line(key: object) -> str:
    """The "MÁY QUAY:" line for a preset key ("" for Tự chọn); unknown keys are refused."""
    key = str(key or "")
    if key not in PRESETS:
        raise FactoryError("Kiểu máy quay không hợp lệ")
    text = PRESETS[key][1]
    return f"MÁY QUAY: {text}; chuyển động mượt như máy quay điện ảnh." if text else ""
