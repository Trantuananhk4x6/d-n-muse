"""Long video ads (10 s - 3 min) in the "Quảng cáo" view: one ad = N Muse clips of 10 s, each a fixed beat,
joined into one film with burned subtitles, an opening hook text and an end card.

Nothing may drift between clips, so every shot carries: the same references (face, product, place), one
continuity sentence the planner writes once (wardrobe, palette, light, place), the product's own lock (by
product kind: a cream is shown differently from an app or a course), and at most one speaker whose line names
the product. Clips render in parallel (no chaining), so a 3-minute ad costs the time of ~19 clips / slots.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

LENGTHS = (10, 20, 30, 40, 50, 60, 90, 120, 180)
NET_CLIP = 9.5          # a 10 s Muse clip after trimming eased/frozen ends
NARRATOR = "narrator"

# beat key -> (Vietnamese label, what the shot must do, framing key in campaign.FRAMES)
BEATS: dict[str, tuple[str, str, str]] = {
    "hook": ("Hook 3 giây", "chặn lướt ngay khung đầu: chuyển động mạnh hoặc hình ảnh lạ, HIỂU ĐƯỢC KHI TẮT TIẾNG, gọi "
                            "đúng người mua (ưu tiên: ưu đãi/giá có thật, một khẳng định mạnh mà đúng, hoặc câu hỏi chạm "
                            "nỗi đau); sản phẩm thoáng xuất hiện trong khung", "face"),
    "insight": ("Sự thật thầm kín", "một khoảnh khắc đời thường người xem thấy chính mình, cảm xúc thật, chưa bán hàng",
                "lifestyle"),
    "problem": ("Nỗi đau", "vấn đề cụ thể được cho thấy bằng hành động và nét mặt, không than thở dài dòng", "emotion"),
    "solution": ("Sản phẩm xuất hiện", "sản phẩm hiện ra rõ như lời giải tự nhiên, gọi đúng tên sản phẩm, thấy rõ "
                                       "bao bì/logo hoặc giao diện", "hero"),
    "demo": ("Dùng thử", "đang dùng sản phẩm, thấy được cách dùng và kết quả ngay trong khung", "pov"),
    "detail": ("Chi tiết đắt giá", "cận chi tiết làm nên giá trị (chất liệu, kết cấu, tính năng)", "detail"),
    "proof": ("Bằng chứng", "kết quả/cảm nhận thật, trước-sau hoặc phản ứng người dùng, không số liệu bịa", "emotion"),
    "benefit": ("Lợi ích cảm xúc", "cuộc sống tốt hơn sau khi dùng, cảm xúc khách nhận được", "lifestyle"),
    "objection": ("Gỡ băn khoăn", "trả lời nỗi lo lớn nhất (giá, an toàn, dễ dùng) bằng hình ảnh", "three"),
    "offer": ("Ưu đãi", "lý do mua ngay (chỉ dùng ưu đãi có thật trong brief), sản phẩm ở trung tâm", "hero"),
    "cta": ("Kêu gọi hành động", "một hành động duy nhất, nhân vật nói tên sản phẩm, sản phẩm và thương hiệu rõ, "
                                 "khung cuối giữ yên để đặt chữ", "space"),
}
# beats whose clip opens on the product hero photo ([图1] = Muse's starting frame)
PRODUCT_FIRST = ("solution", "detail", "offer", "cta")
# what keeps a 10 s Muse clip clean and joinable (community tests, Oct-Dec 2026)
CLIP_RULES = ("Tốc độ chuyển động bình thường như ngoài đời, không quay chậm. Khung đầu đã sáng đủ, không mở hay kết "
              "bằng màn đen, âm thanh đều suốt clip. Máy quay an toàn: cố định, đẩy chậm hoặc trượt ngắn; không xoay vòng "
              "nhanh, không lia gấp, không ống kính siêu rộng, giữ cùng tiêu cự và độ cao máy giữa các cảnh.")
RIGID = ("Sản phẩm là vật cứng: giữ đúng đường viền, tỉ lệ, nắp, vị trí nhãn; không uốn cong, kéo giãn, nhân đôi hay "
         "đổi thiết kế; mỗi cảnh chỉ một thao tác với sản phẩm. Tay cầm nhẹ, không che logo; nếu tay chạm sản phẩm thì "
         "chạm ở đầu cảnh, cuối cảnh tay đã rời ra.")
# middle beats added in this order as the ad gets longer (hook first, cta last are fixed)
_GROW = ("solution", "problem", "proof", "insight", "demo", "benefit", "detail", "objection", "offer")

# product kind -> (label, how to show it, whether it is a thing you can hold)
PRODUCT_KINDS: dict[str, tuple[str, str, bool]] = {
    "my-pham": ("Mỹ phẩm, chăm sóc da", "cận kết cấu kem/serum trên tay, thao tác thoa lên da, da sau khi dùng; "
                                        "bao bì đúng màu, chữ trên nhãn giữ nguyên", True),
    "thuc-pham": ("Đồ ăn, đồ uống", "hơi nóng, độ giòn, rót/cắn, phản ứng thích thú; món ăn đúng màu, đúng cách "
                                    "trình bày", True),
    "thoi-trang": ("Thời trang, phụ kiện", "mặc lên người, chuyển động của vải, chi tiết đường may, toàn thân", True),
    "gia-dung": ("Đồ gia dụng, hàng hoá", "đang được dùng trong nhà thật, trước-sau khi dùng, chi tiết chất liệu", True),
    "cong-nghe": ("Đồ công nghệ, điện tử", "trên tay người dùng, màn hình sáng, chi tiết thiết kế, tốc độ", True),
    "suc-khoe": ("Sức khoẻ, thực phẩm chức năng", "sinh hoạt khoẻ khoắn hằng ngày, sản phẩm cạnh người dùng; KHÔNG hứa "
                                                  "chữa bệnh", True),
    "dich-vu": ("Dịch vụ (spa, sửa chữa, du lịch...)", "người thật đang trải nghiệm dịch vụ, nhân viên phục vụ, không "
                                                       "gian dịch vụ, kết quả sau dịch vụ; logo/biển hiệu thật nếu có ảnh",
                False),
    "ung-dung": ("Ứng dụng, phần mềm", "người dùng cầm điện thoại/laptop, phản ứng khi dùng, màn hình hiện đúng giao "
                                       "diện trong ảnh tham chiếu (không bịa chữ trên màn hình)", False),
    "khoa-hoc": ("Khoá học, giáo dục", "người học trước-sau, buổi học, sự tự tin khi làm được; logo đúng ảnh", False),
    "bat-dong-san": ("Bất động sản, không gian", "đi qua không gian, ánh sáng đẹp, gia đình sống trong đó", True),
    "khac": ("Khác", "cho thấy rõ sản phẩm là gì và người dùng được gì", True),
}
_KIND_WORDS = (   # services/apps first: "app giao đồ ăn" is an app, not food
    ("ung-dung", r"\bapp\b|ứng dụng|phần mềm|website|nền tảng|\bai\b"),
    ("khoa-hoc", r"khoá học|khóa học|lớp học|học online|đào tạo|coaching|giáo dục"),
    ("dich-vu", r"dịch vụ|spa|salon|sửa chữa|du lịch|tour|giao hàng|bảo hiểm|tư vấn|phòng khám|nha khoa|khách sạn"),
    ("bat-dong-san", r"căn hộ|nhà phố|chung cư|đất nền|biệt thự|bất động sản|homestay"),
    ("my-pham", r"kem|serum|son|phấn|mỹ phẩm|dưỡng|toner|sữa rửa mặt|nước hoa|mặt nạ|skincare|tẩy trang|chống nắng"),
    ("thuc-pham", r"bánh|cà phê|trà|nước ép|đồ ăn|món|bún|phở|cơm|snack|kẹo|sữa(?! rửa)|bia|rượu|nước uống|đồ uống"),
    ("thoi-trang", r"áo|quần|váy|đầm|giày|dép|túi|ví|mũ|nón|kính|trang sức|đồng hồ|thời trang"),
    ("cong-nghe", r"điện thoại|laptop|tai nghe|loa|sạc|máy tính|camera|đồng hồ thông minh|công nghệ"),
    ("suc-khoe", r"vitamin|thực phẩm chức năng|collagen|viên uống|sức khoẻ|sức khỏe"),
    ("gia-dung", r"nồi|chảo|máy lọc|máy hút|chăn|gối|đệm|bàn|ghế|tủ|gia dụng|đồ dùng"),)


def shots_for(length: int) -> int:
    return max(1, round(length / NET_CLIP))


def beats(n: int) -> list[str]:
    """Beat of each of n clips: hook first, CTA last, the rest grows by importance and keeps story order."""
    if n <= 1:
        return ["hook"]                      # one 10 s clip carries hook + product + call in one
    middle = [_GROW[i % len(_GROW)] for i in range(n - 2)]
    order = list(BEATS)
    middle.sort(key=lambda b: order.index(b))
    return ["hook", *middle, "cta"]


def guess_kind(*texts: str) -> str:
    low = " ".join(texts).lower()
    for kind, pattern in _KIND_WORDS:
        if re.search(pattern, low):
            return kind
    return "khac"


def kind_of(c: dict) -> str:
    kind = str(c.get("product_kind") or "")
    if kind in PRODUCT_KINDS:
        return kind
    prods = [r for r in c.get("refs") or [] if r["role"] == "product"]
    return guess_kind(c.get("product") or "", *(f"{r['name']} {r['note']}" for r in prods), c.get("idea") or "")


def product_name(c: dict) -> str:
    return (c.get("product") or next((r["name"] for r in c.get("refs") or [] if r["role"] == "product"
                                      and r["name"]), "")).strip()


def plan_lines(c: dict) -> list[str]:
    """What the ad planner is told on top of the campaign brief."""
    n, kind, name = c["count"], kind_of(c), product_name(c)
    label, show, physical = PRODUCT_KINDS[kind]
    lines = [
        f"This is ONE video ad of about {c.get('length') or n * 10} seconds made of {n} clips of 10 s joined in this "
        "order. Viewers drop fast (about half by second 2), so clip 1 must stop the scroll in its first second, "
        "and the product/brand must be seen in the first third.",
        f"Product: {name or '(name from the references)'} - kind: {label}. "
        + ("It is a physical thing: keep its exact shape, colours, logo and label in every shot that shows it. "
           if physical else "It is NOT a physical object: show it through people using/receiving it, screens, "
           "places and results; only show logos/screens exactly as in the references. ")
        + f"How to show this kind: {show}.",
        "Beat of each clip (mandatory, in this order; each prompt starts with its framing):",
    ]
    for k, beat in enumerate(c.get("beats") or beats(n), start=1):
        title, job, _ = BEATS[beat]
        lines.append(f"- Clip {k}: {title} - {job}")
    lines += [
        "Dialogue: each clip has at most ONE short Vietnamese line (max 18 words, natural spoken Vietnamese) in "
        "'line', and 'speaker' = the NV tag of the person saying it (that person must be in the shot) or "
        f"'{NARRATOR}' for a voice-over. "
        + (f"The product name '{name}' must be said out loud, correctly, in the solution clip and in the last clip, "
           "naturally as a person would say it. " if name else "Name the product as the references show it. ")
        + "Never promise cures, 'best/number 1', or invented numbers (Vietnamese ad law).",
        "Write 'continuity': ONE Vietnamese sentence fixing what never changes between clips: each person's wardrobe, "
        "hair and makeup, the product's look, the colour palette, the light and the main location.",
        "Write 'hook_text' (max 7 Vietnamese words, shown on screen during the first 3 s, readable with sound off) and "
        "'cta_text' (max 7 words, the end card).",
        f'Return JSON: {{"continuity": "...", "hook_text": "...", "cta_text": "...", "shots": [{{"title": "3-6 words '
        f'Vietnamese", "beat": "hook", "prompt": "...", "refs": ["NV1", "SP1", "BC1"], "line": "...", '
        f'"speaker": "NV1"}}]}} with exactly {n} shots.',
    ]
    return lines


def voice_for(c: dict, speaker: str) -> str:
    """One fixed voice per speaker for the whole ad (chosen voice > note words > stable pick from the bank)."""
    from .films import VOICE_BANK, _FEMALE, _MALE   # films imports a lot: only when an ad prompt is built
    if speaker == NARRATOR:
        return c.get("voice") or "giọng nữ ấm, rõ chữ, thân thiện, nhịp vừa"
    ref = next((r for r in c.get("refs") or [] if r["tag"] == speaker), {})
    text = f"{ref.get('name', '')} {ref.get('note', '')}".lower()
    kind = "nu" if _FEMALE.search(text) and not _MALE.search(text) else "nam" if _MALE.search(text) else "nu"
    bank = VOICE_BANK[kind]
    return bank[int(hashlib.sha256((ref.get("name") or speaker).lower().encode()).hexdigest(), 16) % len(bank)]


def prompt_lines(c: dict, shot: dict, in_shot: set[str]) -> list[str]:
    """Lines added to a long-ad clip prompt: beat, continuity, product kind lock, the one speaker."""
    out = []
    beat = BEATS.get(shot.get("beat") or "")
    if beat:
        out.append(f"NHỊP QUẢNG CÁO: {beat[0]}: {beat[1]}.")
    if c.get("continuity"):
        out.append(f"LIÊN TỤC (giống hệt mọi cảnh khác của quảng cáo này): {c['continuity'].rstrip('.')}.")
    label, show, physical = PRODUCT_KINDS[kind_of(c)]
    name = product_name(c)
    if name or any(r["role"] == "product" for r in c.get("refs") or []):
        out.append(f"SẢN PHẨM: {name or 'sản phẩm'} ({label.lower()}). "
                   + ("Giữ nguyên hình dáng, màu, logo, chữ trên bao bì ở mọi cảnh. " + RIGID if physical else
                      "Không phải vật cầm nắm: thể hiện qua người dùng, màn hình, không gian; logo/giao diện đúng ảnh."))
    out.append(CLIP_RULES)
    line, speaker = str(shot.get("line") or "").strip(), str(shot.get("speaker") or "")
    names = {r["tag"]: r["name"] or r["tag"] for r in c.get("refs") or []}
    if line and speaker == NARRATOR:
        out.append(f"GIỌNG ĐỌC NGOÀI KHUNG HÌNH ({voice_for(c, NARRATOR)}), tiếng Việt, đọc đúng từng chữ: «{line}». "
                   "Không ai trong khung mở miệng nói.")
    elif line and speaker in in_shot:
        out.append(f"LỜI THOẠI: chỉ {names[speaker]} nói ({voice_for(c, speaker)}), tiếng Việt, đúng từng chữ: «{line}». "
                   "Người khác im lặng.")
    else:
        out.append("KHÔNG THOẠI: chỉ âm thanh môi trường và tiếng động thật.")
    out.append("Không chữ, phụ đề hay logo vẽ thêm trên hình: xưởng tự chèn sau.")
    return out


def subtitles(shots: list[dict], timeline: list[tuple[float, float]]) -> list[tuple[float, float, str]]:
    """Each spoken line under its own clip (sound-off viewers read them)."""
    out = []
    for shot, (start, end) in zip(shots, timeline):
        line = str(shot.get("line") or "").strip()
        if line:
            out.append((start + 0.2, max(start + 0.8, end - 0.15), line))
    return out


def final_path(folder: Path) -> Path:
    return folder / "quang-cao.mp4"


def assemble(c: dict, clips: list[tuple[dict, Path]], folder: Path) -> Path:
    """Join the finished clips in beat order (hard cuts, frozen ends trimmed), burn the spoken lines as subtitles,
    show the hook text over the first seconds and hold the last frame under the CTA card. 1080p, true colours."""
    import os

    from .media import assemble as join, finish_video, write_srt
    work = folder / ".dung"
    shots = [shot for shot, _ in clips]
    master, timeline = join([path for _, path in clips], work / "master.mp4", c["aspect"], transition="auto",
                            joins=["cut"] * (len(clips) - 1))
    lines = subtitles(shots, timeline)
    srt = write_srt(lines, work / "phu-de.srt") if lines else None
    out = finish_video(master, work / "quang-cao.mp4", aspect=c["aspect"], srt=srt, burn=bool(srt),
                       title=str(c.get("hook_text") or ""), cta=str(c.get("cta_text") or ""), upscale=True, look="off")
    final = final_path(folder)
    os.replace(out, final)
    return final
