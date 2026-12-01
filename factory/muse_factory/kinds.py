"""Character kinds: a person, an animal or an object.

Why: every prompt used to be written for people (two hands, five fingers, skin pores, clothes,
"same ethnicity"), so a cat character came back as a woman in a cat sweater and a talking
teapot grew arms. Video models follow the strongest signal in the prompt, so each kind gets
its own identity lock, anatomy line and reference angles, and the human cues are dropped
entirely for animals and objects (the practice in Kling/Jimeng/Seedance guides: one fixed
identity block per subject, species stated first, plus explicit "not a person" negatives).

`guess(name, description)` picks a kind from Vietnamese/English/Chinese words when the user
left it on "auto"; the user can always correct it in Studio.
"""

from __future__ import annotations

import re
import unicodedata

HUMAN, ANIMAL, OBJECT = "nguoi", "con-vat", "do-vat"
KINDS = (HUMAN, ANIMAL, OBJECT)
LABELS = {HUMAN: "Người", ANIMAL: "Con vật", OBJECT: "Đồ vật"}

# words that make a subject an animal / an object; checked on whole words (accents kept)
ANIMAL_WORDS = (
    "mèo", "chó", "cún", "chú cún", "thỏ", "khỉ", "hổ", "cọp", "sư tử", "báo", "voi", "ngựa", "vẹt",
    "rùa", "ếch", "cóc", "cáo", "sói", "chuột", "heo", "lợn", "vịt", "ngỗng", "cừu", "trâu", "nai", "hươu",
    "sóc", "chim", "cú", "đại bàng", "chim cánh cụt", "cá heo", "cá mập", "cá voi", "khủng long", "rồng",
    "kỳ lân", "bò sát", "thằn lằn", "tắc kè", "nhím", "dơi", "chồn", "rái cá", "hà mã", "tê giác", "hươu cao cổ",
    "lạc đà", "ngựa vằn", "chuột hamster", "hamster", "gấu trúc", "gấu", "gà", "gà con", "cá", "bò", "dê",
    "bướm", "ong", "kiến", "thú cưng", "con vật", "động vật", "loài",
    "cat", "kitten", "kitty", "dog", "puppy", "rabbit", "bunny", "monkey", "tiger", "lion", "elephant", "horse",
    "parrot", "turtle", "frog", "fox", "wolf", "mouse", "rat", "pig", "duck", "sheep", "deer", "squirrel",
    "bird", "owl", "eagle", "penguin", "dolphin", "shark", "whale", "dinosaur", "dragon", "hamster", "panda",
    "bear", "chicken", "cow", "goat", "animal", "pet",
    "猫", "狗", "兔", "猴", "虎", "狮", "象", "马", "鸟", "鱼", "熊猫", "熊", "狐狸", "狼", "鼠", "猪", "鸭", "羊",
    "鹿", "龙", "动物", "宠物",
)
# short words that are animals only after "con" ("cá tính", "gà mờ", "dê xồm", "bò bít tết")
AFTER_CON = ("cá", "gà", "bò", "dê", "ong", "báo", "cú", "gấu", "kiến")
OBJECT_WORDS = (
    "đồ vật", "đồ chơi", "gấu bông", "thú bông", "búp bê", "chiếc", "ấm trà", "ấm", "cốc", "tách", "ly",
    "chai", "lọ", "bình", "hộp", "điện thoại", "laptop", "máy tính", "ghế", "cái bàn", "đèn", "đồng hồ", "balo",
    "ba lô", "túi xách", "túi", "giày", "dép", "mũ", "nón", "ô tô", "xe hơi", "xe máy", "xe đạp", "xe", "quả bóng",
    "bóng", "sách", "cây bút", "bút", "gối", "ô", "dù", "nồi", "chảo", "tủ lạnh", "tivi", "robot đồ chơi",
    "sản phẩm", "vật",
    "object", "toy", "plush", "teddy", "doll", "teapot", "cup", "mug", "bottle", "jar", "box", "phone", "laptop",
    "chair", "table", "lamp", "clock", "backpack", "bag", "shoe", "hat", "car", "bike", "bicycle", "ball", "book",
    "pen", "pillow", "umbrella", "product",
    "物品", "玩具", "玩偶", "杯", "瓶", "盒", "手机", "椅", "灯", "钟", "包", "鞋", "帽", "车", "球", "书",
)
# in a description only unmistakable object words count: people's outfits mention bags, hats, watches
OBJECT_STRONG = ("đồ vật", "đồ chơi", "gấu bông", "thú bông", "búp bê", "object", "toy", "plush", "teddy", "doll",
                 "物品", "玩具", "玩偶")
HUMAN_STRONG = (
    "người", "cô gái", "chàng trai", "em bé", "bé gái", "bé trai", "cậu bé", "phụ nữ", "đàn ông", "thiếu nữ",
    "học sinh", "sinh viên", "nhân viên", "giám đốc", "bác sĩ", "ông lão", "bà lão", "cụ ông", "cụ bà",
    "man", "woman", "girl", "boy", "lady", "guy", "person", "kid", "child",
    "女孩", "男孩", "女人", "男人", "人",
)
HUMAN_WEAK = ("tuổi", "tóc", "da", "áo", "quần", "váy", "years old", "岁")


def normalize(kind: object) -> str:
    """Any stored/posted value -> one of KINDS ("" / unknown -> "" meaning not chosen)."""
    text = str(kind or "").strip().lower()
    aliases = {"human": HUMAN, "person": HUMAN, "người": HUMAN, "animal": ANIMAL, "con vật": ANIMAL,
               "object": OBJECT, "đồ vật": OBJECT, "thing": OBJECT}
    text = aliases.get(text, text)
    return text if text in KINDS else ""


def _first(text: str, words: tuple[str, ...]) -> int:
    """Position of the earliest whole-word match of any word in text, or -1."""
    best = -1
    for w in words:
        cjk = any("㐀" <= c <= "鿿" for c in w)
        pattern = re.escape(w) if cjk else rf"(?<!\w){re.escape(w)}(?!\w)"
        m = re.search(pattern, text)
        if m and (best < 0 or m.start() < best):
            best = m.start()
    return best


def _animal_at(text: str) -> int:
    pos = _first(text, tuple(w for w in ANIMAL_WORDS if w not in AFTER_CON))
    con = _first(text, tuple(f"con {w}" for w in AFTER_CON))
    hits = [p for p in (pos, con) if p >= 0]
    return min(hits) if hits else -1


def _earliest(hits: dict[str, int]) -> str | None:
    """Kind with the earliest position; a tie ("gấu bông" vs "gấu") goes to the object."""
    hits = {k: p for k, p in hits.items() if p >= 0}
    if not hits:
        return None
    return min(hits, key=lambda k: (hits[k], {OBJECT: 0, ANIMAL: 1, HUMAN: 2}[k]))


def guess(name: str, description: str = "", kind: object = "") -> str:
    """Kind of a subject. An explicit kind wins. Otherwise the name decides ("Mèo Mun", "Ấm Trà")
    unless the description plainly says it is a person ("Mèo" as a girl's nickname); without
    a telling name, whichever the description mentions first ("con mèo đen 3 tuổi" is a cat,
    "25 tuổi, ôm con mèo" is a person). People by default."""
    chosen = normalize(kind)
    if chosen:
        return chosen
    name_l, desc = (name or "").lower(), (description or "").lower()
    by_name = _earliest({OBJECT: _first(name_l, OBJECT_WORDS), ANIMAL: _animal_at(name_l)})
    ani, obj = _animal_at(desc), _first(desc, OBJECT_STRONG)
    if by_name:
        person = _first(desc, HUMAN_STRONG)
        others = [p for p in (ani, obj) if p >= 0]
        return HUMAN if person >= 0 and (not others or person < min(others)) else by_name
    human = min([p for p in (_first(desc, HUMAN_STRONG), _first(desc, HUMAN_WEAK)) if p >= 0], default=-1)
    return _earliest({OBJECT: obj, ANIMAL: ani, HUMAN: human}) or HUMAN


def of(entry: dict | None, member: dict | None = None) -> str:
    """Kind of an identity entry / library character (stored kind, else guessed)."""
    for src in (member, entry):
        if src and normalize(src.get("kind")):
            return normalize(src.get("kind"))
    src = member or entry or {}
    return guess(src.get("name") or "", src.get("description") or src.get("look") or "")


# ---- prompt pieces ----------------------------------------------------------------------------
def lock_line(kind: str, name: str, tokens: str, look: str = "", scope: str = "") -> str:
    """Identity lock for a non-human subject in a video/image prompt (people keep films.py's line)."""
    outfit = f" Đặc điểm cố định: {look}." if look else ""
    if kind == ANIMAL:
        return (f"KHOÁ NHÂN VẬT {name} (CON VẬT, không phải người): đúng con vật trong {tokens}, cùng loài, cùng "
                f"giống, cùng màu lông/da, hoa văn, vết đốm, màu mắt, hình tai, đuôi, kích thước cơ thể và phụ kiện "
                f"(vòng cổ, nơ) nếu có. Vẫn là con vật thật: đi và đứng bằng chân như loài đó, không mặc quần áo, "
                f"không đứng thẳng hai chân, không có bàn tay hay khuôn mặt người, trừ khi mô tả ghi rõ."
                f"{outfit}{scope} Giữ nguyên suốt bối cảnh.")
    return (f"KHOÁ NHÂN VẬT {name} (ĐỒ VẬT, không phải người): đúng đồ vật trong {tokens}, cùng hình dáng, tỉ lệ, "
            f"kích thước, màu sắc, chất liệu, hoạ tiết, chữ/logo in sẵn và vết trầy nếu có. Không mọc tay chân, "
            f"không có mặt người, không biến thành người hay sinh vật, trừ khi mô tả ghi rõ; chỉ chuyển động khi "
            f"kịch bản bảo vậy.{outfit}{scope} Giữ nguyên suốt bối cảnh.")


def scope_line(kind: str, tokens: str) -> str:
    if kind == ANIMAL:
        return f" Từ {tokens} chỉ lấy con vật; bỏ qua nền và người khác trong ảnh."
    return f" Từ {tokens} chỉ lấy đồ vật; bỏ qua nền, tay người cầm và vật khác trong ảnh."


def plain_line(kind: str, name: str, look: str) -> str:
    """No reference image: the written look must still say what it is."""
    what = {ANIMAL: "con vật, không phải người", OBJECT: "đồ vật, không phải người"}[kind]
    return f"NHÂN VẬT {name} ({what}): {look or 'giữ đúng như mô tả'}. Giữ đúng như vậy ở mọi cảnh."


ANIMAL_BODY = ("CON VẬT: đúng loài, đúng số chân, có đuôi/tai/lông như loài thật; lông từng sợi, dáng đi, "
               "cách ngồi và phản ứng như con vật thật quay bằng máy thật; không đứng thẳng như người, không mặc "
               "quần áo, không có bàn tay hay khuôn mặt người (trừ khi mô tả ghi rõ).")
OBJECT_BODY = ("ĐỒ VẬT: giữ đúng hình khối, tỉ lệ và chất liệu thật (gỗ, kim loại, sứ, vải, nhựa...), có phản "
               "chiếu và bóng đổ đúng ánh sáng; không méo, không mọc tay chân hay mặt (trừ khi mô tả ghi rõ).")


def body_lines(kinds: set[str]) -> list[str]:
    out = []
    if ANIMAL in kinds:
        out.append(ANIMAL_BODY)
    if OBJECT in kinds:
        out.append(OBJECT_BODY)
    return out


def speech_line(kind: str) -> str:
    """Extra direction when a non-human subject has a line of dialogue."""
    if kind == ANIMAL:
        return (" Con vật nói như phim thú cưng biết nói: miệng mấp máy theo lời, vẫn là con vật thật, "
                "không biến thành người.")
    if kind == OBJECT:
        return " Đồ vật nói như lồng tiếng: rung nhẹ hoặc sáng lên theo lời, không mọc miệng hay mặt người."
    return ""


# animal body language for close shots (people use films.EXPRESSIONS)
ANIMAL_CUES = {
    "vui": "tai dựng, đuôi vẫy, mắt sáng, nhảy nhẹ",
    "buồn": "tai cụp, cúi đầu, mắt rũ xuống, nằm im",
    "giận": "lông dựng, nhe răng, tai ép ra sau",
    "sợ": "co người lại, tai ép sát, đồng tử giãn to, lùi lại",
    "ngạc nhiên": "tai dựng thẳng, đầu nghiêng, mắt mở to",
    "yêu thương": "dụi đầu, nheo mắt chậm, đuôi cong nhẹ",
    "lo lắng": "đi qua đi lại, tai xoay liên tục, liếm môi",
    "nhẹ nhõm": "thả lỏng người, nằm duỗi, thở ra",
}


# ---- reference angles (characters.make_angles) ------------------------------------------------
VIEWS = {
    HUMAN: None,  # characters.ANGLES as is
    ANIMAL: {
        "chinh-dien": "cận cảnh đầu con vật nhìn thẳng vào ống kính, thấy rõ mắt, mũi, tai, hoa văn mặt",
        "nghieng-trai": "toàn thân nhìn ngang từ bên trái (profile), thấy rõ dáng, số chân, đuôi",
        "nghieng-phai": "ba phần tư từ bên phải, đứng tự nhiên trên bốn chân (hoặc tư thế đúng loài)",
        "toan-than": "toàn thân từ trên cao chéo xuống, thấy rõ hoa văn lưng và đuôi",
    },
    OBJECT: {
        "chinh-dien": "chụp sản phẩm chính diện, thấy rõ mặt trước, chữ/logo nếu có",
        "nghieng-trai": "góc ba phần tư từ bên trái, thấy rõ khối và độ dày",
        "nghieng-phai": "nhìn ngang từ bên phải, thấy rõ tỉ lệ cao/rộng",
        "toan-than": "từ trên cao chéo xuống, thấy rõ mặt trên và toàn bộ hình dáng",
    },
}

ANIMAL_ANGLE_PROMPT = (
    "Chụp lại CHÍNH con vật trong {tokens} ở góc mới: {view}. Đây là ảnh tham chiếu nhận diện của một CON VẬT "
    "(không phải người): chỉ đổi góc máy, mọi thứ khác giữ y hệt ảnh gốc: cùng loài, giống, màu lông, hoa văn, "
    "vết đốm, màu mắt, hình tai, đuôi, kích thước, phụ kiện. {desc}Tư thế tự nhiên của loài đó, không đứng hai "
    "chân như người, không mặc quần áo, không có bàn tay hay khuôn mặt người, không nhân hoá. Ảnh chụp máy ảnh "
    "thật, lông từng sợi, ánh sáng mềm tự nhiên, nền xám nhạt trơn, sắc nét. Một con vật duy nhất, không "
    "người, không chữ, không logo."
)
OBJECT_ANGLE_PROMPT = (
    "Chụp lại CHÍNH đồ vật trong {tokens} ở góc mới: {view}. Đây là ảnh tham chiếu nhận diện của một ĐỒ VẬT "
    "(không phải người, không phải sinh vật): chỉ đổi góc máy, giữ y hệt hình dáng, tỉ lệ, màu sắc, chất liệu, "
    "hoạ tiết, chữ/logo in sẵn và vết trầy. {desc}Không thêm tay chân, mắt hay miệng, không tay người cầm. "
    "Ảnh chụp sản phẩm thật, ánh sáng studio mềm, bóng đổ nhẹ, nền xám nhạt trơn, sắc nét. Một đồ vật duy "
    "nhất, không chữ thêm."
)
PORTRAIT = {
    ANIMAL: ("Ảnh tham chiếu nhân vật CON VẬT trong phim (không phải người), ảnh thật sắc nét: {name}. {look} "
             "Toàn thân, tư thế tự nhiên của loài, không mặc quần áo, không nhân hoá, nền xám nhạt trơn, ánh sáng "
             "studio đều. Phong cách: {style}. Không người, không chữ, không logo."),
    OBJECT: ("Ảnh tham chiếu nhân vật ĐỒ VẬT trong phim (không phải người), ảnh sản phẩm sắc nét: {name}. {look} "
             "Thấy rõ toàn bộ hình dáng, không tay chân hay mặt, nền xám nhạt trơn, ánh sáng studio đều. "
             "Phong cách: {style}. Không người, không chữ thêm."),
}
