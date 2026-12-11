"""The screenwriter: series bible -> episodes -> shot-ready scenes, written by the Muse agent.

Two layers, like professional AI short-drama pipelines:
  * the story for the audience (hook, conflict, reversal, cliffhanger, short punchy lines)
  * the shot for the AI (location, shot size, camera move, mood, who is on screen)
Users can also paste their own script; it is broken into scenes without changing the plot
or the dialogue.
"""

from __future__ import annotations

import json
import math
import re
import secrets
import time
from typing import Callable

from .client import ApiError, MuseClient
from . import brain, identity, kinds
from .errors import FactoryError, is_transient, vi_reason
from .library import Library

MAX_SCENES = 30
MAX_EPISODES = 60
MAX_CAST_IN_SCENE = 3
OUTLINE_CHUNK = 12   # episodes per outline request (a 60-episode outline in one answer gets cut off)
SCENE_CHUNK = 12     # scenes per request (long JSON answers get truncated)
IMPORT_CHUNK = 5000  # characters of a pasted script per request
SIZES = ["toàn cảnh", "trung cảnh", "cận cảnh", "đặc tả", "qua vai", "góc thấp", "góc cao", "flycam",
         "góc nhìn nhân vật (POV)", "cận đồ vật (insert)", "từ trên xuống"]
MOVES = ["máy tĩnh", "đẩy vào chậm", "kéo ra", "lia ngang", "đi theo nhân vật", "xoay quanh",
         "cầm tay rung nhẹ", "cẩu lên", "cẩu xuống", "trượt ngang song song (tracking)",
         "steadicam đi trước nhân vật", "đẩy nhanh vào mặt", "đổi tiêu cự (rack focus)",
         "dolly zoom", "lia nhanh chuyển cảnh (whip pan)"]
LENSES = ["24mm góc rộng", "35mm", "50mm", "85mm chân dung", "100mm macro", "135mm tele"]
# motivated ways a shot joins the previous one (scene["link"] = one of these + a short detail)
LINKS = ["tiếp nối hành động", "nhìn theo ánh mắt", "phản ứng", "cắt khớp hình/âm",
         "chuyển thời gian/nơi chốn (có dấu hiệu hình ảnh)", "song song"]

GENRES = {
    "tong-tai": ("Tổng tài", "Nữ chính nghèo nhưng mạnh mẽ, tổng tài lạnh lùng; hiểu lầm, ghen tuông, "
                 "vả mặt kẻ khinh người, thân phận thật được hé lộ."),
    "xuyen-khong": ("Xuyên không", "Nhân vật hiện đại xuyên về cổ đại; dùng kiến thức hiện đại gây bất ngờ, "
                    "cung đấu, báo thù kiếp trước, sảng văn liên tục."),
    "bao-thu": ("Báo thù", "Bị phản bội, tái sinh hoặc ẩn thân phận; từng bước trả thù, mỗi tập một lần vả mặt."),
    "ngon-tinh": ("Ngôn tình", "Gặp gỡ định mệnh, rung động, rào cản, hiểu lầm rồi hoá giải; nhiều khoảnh khắc ngọt."),
    "gia-dinh": ("Gia đình", "Mẹ chồng nàng dâu, con cái hiếu thảo hay bất hiếu, bí mật gia đình, kết cảm động."),
    "chien-than": ("Chiến thần trở về", "Nhân vật bị coi thường hoá ra là người quyền lực, ra tay đúng lúc, sảng khoái."),
    "hai": ("Hài", "Tình huống trớ trêu, phản ứng ngược đời, cú chốt hài ở cuối mỗi cảnh."),
    "kinh-di": ("Kinh dị nhẹ", "Không khí rùng rợn, âm thanh lạ, hé lộ dần, cú hù cuối tập; không máu me."),
    "quang-cao": ("Quảng cáo kể chuyện", "Vấn đề của khách hàng, sản phẩm xuất hiện như lời giải, "
                  "kết bằng lợi ích rõ ràng và lời kêu gọi."),
}

RULES = """Quy tắc phim ngắn ăn khách (bắt buộc):
- 3 giây đầu tập phải có cú giật: hành động gây sốc, câu thoại gây tò mò hoặc mâu thuẫn bùng nổ.
- Khoảng mỗi 10 giây có một nhịp mới: xung đột, bất ngờ hoặc thông tin mới. Giữa tập có một cú lật.
- Cuối tập dừng đúng lúc căng nhất (cliffhanger) để người xem muốn xem tập sau.
- Cảnh nối cảnh bằng nhân quả: cảnh sau xảy ra "vì vậy" hoặc "nhưng" do cảnh trước, không bao giờ chỉ là "và rồi".
- Mỗi cảnh có một mục đích rõ (mục tiêu, trở ngại hoặc bước ngoặt) và kết bằng một móc dẫn sang cảnh sau;
  cảnh nào bỏ đi mà truyện vẫn hiểu được thì không viết.
- Đổi thời gian hay nơi chốn phải có lý do và người xem nhận ra ngay (trời tối dần, đồng hồ, biển tên, nhân vật bước ra cửa).
- Thoại ngắn, tự nhiên, có ẩn ý, tối đa 18 từ mỗi câu để nói xong trước khi cắt. Thể hiện bằng hành động, ít kể lể.
- Mỗi cảnh tối đa MỘT người nói, "speaker" ghi đúng tên nhân vật đó. Đối đáp thì tách thành các cảnh nối tiếp
  (cảnh – phản cảnh), người nói thấy rõ mặt trong khung; người còn lại chỉ nghe và phản ứng.
- Mặt người giữ đúng khi đủ lớn trong khung: tối đa 2 người rõ mặt trong một cảnh (người khác ở hậu cảnh, quay lưng
  hoặc tách sang cảnh riêng). Cảnh có thoại hay cảm xúc dùng trung cận hoặc cận; toàn cảnh dành cho không gian, người nhỏ.
- Mỗi cảnh là MỘT cú máy liên tục ≤ 10 giây. Xen kẽ cỡ cảnh (toàn, trung, cận, đặc tả), không lặp một cỡ quá 2 lần liền.
- Mỗi cảnh trọn MỘT hành động nhỏ làm xong trong thời lượng của nó: thấy rõ lúc bắt đầu và lúc xong, kết ở một nhịp
  tự nhiên (ánh nhìn, phản ứng, đặt đồ xuống). Việc dài hơn 10 giây thì tách thành nhiều cảnh liền nhau.
- Hành động đúng cơ chế ngoài đời, đủ từng bước: mở nắp/cửa rồi mới lấy đồ bên trong, châm đèn có kính thì mở
  cửa kính trước; không viết việc không thể xảy ra (đốt xuyên qua kính, đi xuyên cửa đóng).
- Cùng bối cảnh thì cùng trang phục và ánh sáng.
Quy tắc đạo diễn hình ảnh (như phim điện ảnh lớn):
- Mỗi chuyển động máy phải có lý do: đi theo nhân vật di chuyển, hoặc đẩy vào khi cảm xúc dâng lên.
- Mỗi cảnh tối đa MỘT chuyển động máy, ghi rõ cỡ cảnh lúc đầu, cỡ cảnh lúc cuối và tốc độ.
- Tiến trình cỡ cảnh trong một bối cảnh: thiết lập (toàn cảnh, 24mm, cẩu/flycam) → tương tác (trung cảnh/qua vai,
  35-50mm) → cảm xúc (cận/đặc tả, 85mm, đẩy vào chậm). Xen cận đồ vật (insert) cho chi tiết quan trọng.
- Cao trào dùng góc thấp, dolly zoom hoặc đẩy nhanh vào mặt; cảnh buồn dùng máy tĩnh, nhiều khoảng trống.
- Ánh sáng có nguồn thật (cửa sổ, đèn bàn, hoàng hôn, đèn neon), có viền sáng tách nhân vật khỏi nền,
  có tiền cảnh mờ tạo chiều sâu.
Quy tắc dựng nối liền mạch (như một video quay liền):
- Hai cảnh liền nhau cùng bối cảnh: hoặc quay tiếp đúng cú máy trước (cùng cỡ, cùng góc), hoặc đổi cỡ cảnh
  ít nhất hai bậc (toàn → cận) hay đổi góc máy từ 30 độ trở lên; không nhảy nhẹ cùng góc (jump cut).
- Giữ trục 180 độ và hướng di chuyển trên màn hình; ánh mắt hai người nhìn khớp nhau giữa hai cảnh.
- Cảnh hai người: ghi rõ ai luôn ở bên trái, ai bên phải khung và giữ nguyên suốt bối cảnh. Đối đáp
  (shot/reverse-shot) dùng cùng ống kính, cùng khoảng cách cho cả hai người.
- Hướng nhìn viết thành câu khẳng định ("Lan nhìn sang phải, về phía Minh"), không viết câu phủ định.
- Nối bằng hành động (match on action): cảnh trước làm xong việc của nó và vừa bắt đầu động tác mới, cảnh sau
  tiếp đúng động tác đó.
- Trạng thái cuối cảnh trước phải giải thích được trạng thái đầu cảnh sau; nếu không, thêm cảnh nối hoặc ghi rõ
  nhảy thời gian. Thay đổi lâu dài (vết thương, áo rách, tóc ướt) giữ nguyên đến khi kịch bản giải quyết.
- Cắt khớp hình hay vật che khung: tả vật lý, không tả hiệu ứng (ví dụ "vạt áo len tối lướt qua ống kính đến khi
  che kín khung hình"); cảnh sau có cùng vật đó, cùng hướng. Không viết "rồi cắt sang" trong một cảnh.
- Thoại và nhịp cảm xúc quay trung cận hoặc gần hơn để mặt to, rõ; cảnh toàn ngắn và ít khi cần nhận ra nhân vật.
- Khung cuối vẫn sống (người thở, chớp mắt, máy trôi nhẹ), không đứng hình, không chậm dần rồi dừng hẳn.
Quy tắc hình người (để AI vẽ đúng tay chân, quần áo):
- Tối đa 2-3 người rõ trong khung; tay làm việc đơn giản, dễ nhìn (cầm ly, đặt điện thoại xuống, chỉ tay).
- Tránh ôm quấn nhiều tay, đưa đồ qua nhiều người, đám đông chồng lên nhau.
- Trang phục tả cụ thể chất vải, màu, kiểu dáng (ví dụ "sơ mi cotton trắng tay dài, quần tây xám"),
  giữ nguyên cho mỗi nhân vật trong cùng một bối cảnh."""

SCENE_FIELDS = """Mỗi cảnh là JSON với các khoá:
"location": bối cảnh ngắn gọn (nơi chốn, thời điểm, ánh sáng),
"shot": mô tả hình ảnh cụ thể: ai làm gì, biểu cảm, đạo cụ, chuyển động (viết để AI vẽ được, không nói về chữ/phụ đề),
"size": một trong [{sizes}],
"camera": một trong [{moves}],
"camera_note": máy di chuyển thế nào và vì sao (ví dụ "đẩy chậm vào mắt Lan khi cô nhận ra sự thật"),
"lens": một trong [{lenses}],
"light": nguồn sáng và chất sáng (ví dụ "nắng chiều xiên qua rèm, viền sáng vàng trên tóc"),
"mood": không khí/cảm xúc 2-5 từ,
"characters": tên nhân vật xuất hiện (tối đa 3, chỉ dùng tên trong danh sách),
"speaker": ai nói (tên nhân vật hoặc vai phụ như "Ông chủ"), "" nếu không thoại,
"dialogue": câu thoại tiếng Việt, "" nếu không thoại,
"sound": âm thanh nghe được trong cảnh như phim thật: tiếng động khớp từng hành động và âm nền của bối cảnh
  (ví dụ "bước giày trên sàn bê tông, thùng carton đặt xuống bịch, xe nâng rì rì phía xa"); không ghi nhạc,
  không ghi tiếng người nói,
"link": cảnh này nối với cảnh trước thế nào: một trong [{links}] + chi tiết ngắn
  (ví dụ "nhìn theo ánh mắt: Lan nhìn xuống chiếc nhẫn trên bàn"); cảnh đầu tập ghi "mở đầu",
"end_state": khung cuối của cảnh, mỗi người: ai + bên trái/phải khung hình + tư thế + hướng nhìn + tay nào cầm gì
  (ví dụ "Lan đứng bên trái khung, tay phải cầm cốc cà phê, nhìn sang Minh"); cảnh sau bắt đầu đúng từ trạng thái này,
"duration": số giây 5-10.""".format(sizes=", ".join(SIZES), moves=", ".join(MOVES), lenses=", ".join(LENSES),
                                    links=", ".join(LINKS))

SYSTEM = ("Bạn là biên kịch trưởng của một xưởng phim ngắn dọc. Chỉ trả về JSON hợp lệ, không giải thích, "
          "không dùng công cụ, không tạo ảnh hay video.")

BIBLE_PROMPT = """Lập "kinh thánh phim" (series bible) cho phim "{title}", {total} tập, mỗi tập {scenes} cảnh ~10 giây.
Thể loại: {genre}. Công thức thể loại: {formula}
Ý tưởng: {idea}
Phong cách hình ảnh: {style}
Nhân vật có sẵn (giữ đúng tên):
{cast}
{rules}
Trả về JSON:
{{"logline": "1 câu", "world": "bối cảnh chung, thời đại, địa điểm chính",
 "characters": [{{"name": "...", "role": "vai trò", "want": "khao khát", "secret": "bí mật", "look": "giới tính, tuổi, khuôn mặt, kiểu tóc, vóc dáng, TRANG PHỤC mặc định cụ thể (chất vải, màu, kiểu dáng) — cố định suốt phim", "voice": "giọng cố định suốt phim: nam/nữ, tuổi, âm sắc, vùng miền, tốc độ"}}],
 "locations": [{{"name": "tên ngắn, ví dụ Phòng trọ Khang", "look": "không gian, đồ đạc chính, màu tường/sàn, ánh sáng chủ đạo — cố định"}}],
 "episodes": [{{"n": 1, "title": "...", "hook": "cú giật 3 giây đầu", "beats": "diễn biến chính 2-3 câu", "twist": "cú lật", "cliffhanger": "cảnh kết treo"}}]}}
Trong "episodes" chỉ lập dàn ý cho tập 1 đến tập {upto} (các tập sau sẽ lập ở lượt khác), nhưng cốt truyện tổng phải đủ cho {total} tập.{auto}"""

AUTO_SPLIT = """
TỰ CHIA TẬP: phim có tổng đúng {scenes} cảnh (~{minutes} phút). Bạn tự quyết số tập (1-60) và số cảnh của
từng tập (4-30) theo nhịp truyện: tập mở đầu gọn để giữ chân người xem, tập cao trào có thể dài hơn; phim dọc
mạng xã hội thường 1-3 phút mỗi tập. Thêm khoá "plan": [số cảnh tập 1, số cảnh tập 2, ...] (tổng = {scenes}).
Khi đó "{{total}} tập" ở trên chỉ là gợi ý, hãy theo "plan" của bạn."""

OUTLINE_PROMPT = """Tiếp tục lập dàn ý phim "{title}" ({total} tập). Logline: {logline}. Bối cảnh: {world}
Nhân vật: {characters}
Các tập gần nhất:
{recent}
{rules}
Lập dàn ý cho tập {a} đến tập {b}: mỗi tập có cú giật mở đầu, diễn biến, cú lật, kết treo; mạch truyện leo thang dần,
mỗi diễn biến là hệ quả của diễn biến trước ("vì vậy", "nhưng").
{ending}
Trả về JSON: {{"episodes": [{{"n": {a}, "title": "...", "hook": "...", "beats": "...", "twist": "...", "cliffhanger": "..."}}]}}"""

EPISODE_PROMPT = """Viết phân cảnh tập {ep}/{total} của phim "{title}".
Logline: {logline}
Bối cảnh: {world}
Nhân vật:
{cast}
Dàn ý tập này: {outline}
{previous}
{rules}
Đúng {scenes} cảnh{part}.
{fields}
Trả về JSON: {{"title": "Tên tập", "summary": "tóm tắt 1 câu", "scenes": [ ...các cảnh... ]}}"""

IMPORT_PROMPT = """Chuyển đoạn kịch bản sau thành phân cảnh quay cho AI.
GIỮ NGUYÊN tình tiết, thứ tự và lời thoại gốc (không thêm bớt, không sửa thoại, câu thoại dài thì tách
thành nhiều cảnh liền nhau). Chỉ bổ sung mô tả hình ảnh, cỡ cảnh, máy quay, không khí.
Nhân vật có ảnh (dùng đúng tên này khi họ xuất hiện):
{cast}
Phong cách hình ảnh: {style}
{fields}
Kịch bản:
\"\"\"
{text}
\"\"\"
Trả về JSON: {{"title": "Tên tập", "summary": "tóm tắt 1 câu", "scenes": [ ...các cảnh... ]}}"""

REWRITE_PROMPT = """Viết lại tập phim sau theo yêu cầu: "{note}".
Giữ nhân vật, giữ mạch truyện với các tập khác. {rules}
Tập hiện tại (JSON):
{current}
{fields}
Trả về JSON cùng dạng: {{"title": "...", "summary": "...", "scenes": [...]}}"""


def scene_id() -> str:
    return "s" + secrets.token_hex(3)


def _json_blocks(text: str) -> list[tuple[int, dict]]:
    """Every top-level {} that parses on its own, as (length, object); nested ones are skipped."""
    decoder, out, i = json.JSONDecoder(), [], text.find("{")
    while i >= 0:
        try:
            obj, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(obj, dict):
            out.append((end - i, obj))
        i = text.find("{", end)
    return out


def extract_json(text: str) -> dict:
    text = re.sub(r"```(?:json)?", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise FactoryError("Muse không trả về kịch bản đúng định dạng")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as exc:
        # a cut-off draft before the real answer (idea from moonreel): keep the largest complete {} block
        found = _json_blocks(text)
        if not found:
            raise FactoryError(f"Kịch bản Muse trả về bị lỗi định dạng: {exc}") from None
        data = max(found, key=lambda b: b[0])[1]
    if not isinstance(data, dict):
        raise FactoryError("Kịch bản Muse trả về không đúng dạng")
    return data


def _clamp(value: object, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _pick(value: object, options: list[str], default: str) -> str:
    """Map Muse's free text onto one of our options (case-insensitive, either containing the other)."""
    text = str(value or "").strip().lower()
    if not text:
        return default
    return next((o for o in options if o.lower() in text or text in o.lower()), default)


def clean_scene(item: dict, cast_names: dict[str, str]) -> dict | None:
    if not isinstance(item, dict) or not str(item.get("shot") or "").strip():
        return None
    names = [cast_names[n.strip().lower()] for n in item.get("characters") or []
             if isinstance(n, str) and n.strip().lower() in cast_names][:MAX_CAST_IN_SCENE]
    raw_speaker = str(item.get("speaker") or "").strip().strip('"“”')[:30]
    speaker = cast_names.get(raw_speaker.lower(), raw_speaker)  # side roles may speak too
    dialogue = str(item.get("dialogue") or "").strip().strip('"“”')[:200]
    if speaker in cast_names.values() and speaker not in names and len(names) < MAX_CAST_IN_SCENE:
        names.append(speaker)
    sid = str(item.get("id") or "")
    return {
        "id": sid if re.fullmatch(r"s[0-9a-f]{6}", sid) else scene_id(),
        "location": str(item.get("location") or "").strip()[:200],
        "shot": str(item["shot"]).strip()[:700],
        "size": _pick(item.get("size"), SIZES, "trung cảnh"),
        "camera": _pick(item.get("camera"), MOVES, "máy tĩnh"),
        "camera_note": str(item.get("camera_note") or "").strip()[:200],
        "lens": _pick(item.get("lens"), LENSES, ""),
        "light": str(item.get("light") or "").strip()[:200],
        "mood": str(item.get("mood") or "").strip()[:60],
        "sound": str(item.get("sound") or "").strip()[:200],   # foley + ambience Muse should render
        "link": str(item.get("link") or "").strip()[:120],  # how this shot joins the previous one
        "end_state": str(item.get("end_state") or "").strip()[:150],  # last frame: the next shot starts here
        "characters": names,
        "speaker": speaker if dialogue else "",
        "dialogue": dialogue if speaker else "",
        "duration": _clamp(item.get("duration"), 5, 10, 10),
        "keyframe": item.get("keyframe") if isinstance(item.get("keyframe"), str) else None,
        "takes": [t for t in item.get("takes") or [] if isinstance(t, str)][:6],
        "pick": item.get("pick") if isinstance(item.get("pick"), str) else None,
        # ad scenes: the story beat and whether the product is in frame (kept through editor saves)
        "beat": str(item.get("beat") or "").strip().lower() if str(item.get("beat") or "").strip().lower()
        in ("hook", "insight", "problem", "solution", "proof", "benefit", "cta") else "",
        "product": bool(item.get("product")),
    }


def clean_episode(raw: dict, cast_names: dict[str, str], number: int) -> dict:
    """Normalise one episode from the model (or from the editor)."""
    scenes = [s for s in (clean_scene(i, cast_names) for i in (raw.get("scenes") or [])[:MAX_SCENES]) if s]
    if not scenes:
        raise FactoryError(f"Tập {number} chưa có cảnh nào")
    episode = {"title": str(raw.get("title") or f"Tập {number}").strip()[:80],
               "summary": str(raw.get("summary") or "").strip()[:300], "scenes": scenes}
    for key in ("hook_line", "cta_line"):  # ad variants
        if raw.get(key):
            episode[key] = str(raw[key]).strip()[:200]
    return episode


# a cast member with real photos: the picture is the face, so a written face (glasses, age, hair)
# that differs from it pulls Muse away from the person
PHOTO_NOTE = "có ảnh thật: mặt, tuổi, kiểu tóc, kính, râu theo ảnh; không tả những thứ đó, chỉ tả trang phục và thần thái"


def _kind_note(char: dict) -> str:
    """Tell the writer a cat is a cat: it acts like the animal (or object), not a person."""
    kind = kinds.of(char)
    if kind == kinds.ANIMAL:
        return " (CON VẬT, không phải người: hành động, phản ứng như con vật thật; chỉ nói nếu phim cho thú biết nói)"
    if kind == kinds.OBJECT:
        return " (ĐỒ VẬT, không phải người: chỉ cử động hay nói nếu câu chuyện cần)"
    return ""


def _cast(lib: Library, film: dict) -> tuple[list[dict], dict[str, str], str]:
    """Cast members + characters of the film's identity bible: their names are the only
    names a scene may list, and their fixed looks/outfits are shown to the writer."""
    cast = [lib.character(c) for c in film["cast"] if lib.char_dir(c).exists()]
    names = {c["name"].lower(): c["name"] for c in cast}
    lines = [f"- {c['name']}{_kind_note(c)}"
             + (f" ({PHOTO_NOTE})" if c.get("photos") and kinds.of(c) == kinds.HUMAN else "")
             + f": {c.get('description') or ('chưa tả trang phục' if c.get('photos') else 'không mô tả')}"
             for c in cast]
    for c in (film.get("identity") or {}).get("characters") or []:
        if c["name"].lower() not in names:
            names[c["name"].lower()] = c["name"]
            lines.append(f"- {c['name']}{_kind_note(c)}: {c.get('look') or ''}")
    text = "\n".join(lines) or "- (chưa có nhân vật cố định; tự đặt vai, dùng tên vai như \"Cô gái\", \"Ông chủ\")"
    locs = (film.get("identity") or {}).get("locations") or []
    if locs:
        text += "\nBối cảnh cố định (\"location\" phải bắt đầu bằng đúng một tên này):\n" + "\n".join(
            f"- {loc['name']}: {loc.get('look') or ''}" for loc in locs)
    return cast, names, text


def _style(film: dict) -> str:
    from .films import style_text  # local import: films imports writer
    return style_text(film)


def _genre(film: dict) -> tuple[str, str]:
    return GENRES.get(film.get("genre") or "", ("Tự do", "Bám sát ý tưởng, nhịp nhanh, nhiều cảm xúc."))


RETRY_DELAYS = (15.0, 45.0)   # Muse overloaded / first-token timeout: wait, then ask again
_sleep = time.sleep


def _chat(client: MuseClient, prompt: str, tries: int = 2,
          images: list[tuple[str, bytes]] | None = None) -> dict:
    """One JSON answer from Muse. A malformed answer is asked again once; an overloaded or
    timed-out Muse is retried after RETRY_DELAYS. Errors come out in plain Vietnamese.
    images = [(media_type, bytes)] the writer looks at (optional)."""
    last: Exception | None = None
    bad_json, waits = 0, list(RETRY_DELAYS)
    while True:
        try:
            lessons = brain.hints()   # what earlier renders taught (refused phrases, owner's rules)
            system = f"{SYSTEM}\n\n{lessons}" if lessons else SYSTEM
            raw = client.chat(prompt, system, images=images) if images else client.chat(prompt, system)
            return extract_json(raw)
        except FactoryError as exc:
            last, bad_json = exc, bad_json + 1
            if bad_json >= tries:
                raise
        except ApiError as exc:
            if not (is_transient(exc) and waits):
                raise ApiError(exc.status, vi_reason(str(exc))) from None
            last = exc
            _sleep(waits.pop(0))
        if last is None:  # pragma: no cover - loop always sets last before continuing
            raise FactoryError("Muse không trả lời")


def normalize_plan(plan: object, total: int) -> list[int]:
    """Muse's episode plan -> scene counts that sum to exactly `total`, each 2..30, at most
    60 episodes. Returns [] if the plan is unusable."""
    if not isinstance(plan, list):
        return []
    counts: list[int] = []
    for item in plan[:MAX_EPISODES]:
        try:
            counts.append(min(MAX_SCENES, max(2, int(float(item)))))
        except (TypeError, ValueError):
            continue
    if not counts:
        return []
    while sum(counts) - total >= 2 and len(counts) > 1 and sum(counts) - counts[-1] >= total:
        counts.pop()  # far too many episodes for the length: drop from the end
    diff, i = total - sum(counts), 0
    while diff and i < 20 * MAX_EPISODES * MAX_SCENES:
        k = i % len(counts)
        if diff > 0 and counts[k] < MAX_SCENES:
            counts[k], diff = counts[k] + 1, diff - 1
        elif diff < 0 and counts[k] > 2:
            counts[k], diff = counts[k] - 1, diff + 1
        i += 1
        if i % len(counts) == 0 and diff > 0 and all(c == MAX_SCENES for c in counts) and len(counts) < MAX_EPISODES:
            counts.append(min(MAX_SCENES, max(2, diff)))  # every episode full: open a new one
            diff -= counts[-1]
    return counts


def write_bible(lib: Library, client: MuseClient, fid: str) -> dict:
    """Series bible + episode outlines, the outlines in chunks of 12 episodes. With
    split == "auto", Muse also decides how many episodes and how many scenes each."""
    film = lib.film(fid)
    _cast_list, _names, cast_text = _cast(lib, film)
    genre, formula = _genre(film)
    total = film["episodes_planned"]
    auto = film.get("split") == "auto" and film.get("target_scenes")
    bible = _chat(client, BIBLE_PROMPT.format(
        title=film["title"], total=total, scenes=film["scenes_per_episode"], upto=min(total, OUTLINE_CHUNK),
        genre=genre, formula=formula, idea=film.get("idea") or film["title"], style=_style(film),
        cast=cast_text, rules=RULES,
        auto=AUTO_SPLIT.format(scenes=film.get("target_scenes"), minutes=round(film["target_scenes"] / 6))
        if auto else ""))
    if auto:
        counts = normalize_plan(bible.get("plan"), int(film["target_scenes"]))
        if counts:
            film = lib.update_film(fid, episodes_planned=len(counts), scene_counts=counts,
                                   scenes_per_episode=max(counts))
            total = len(counts)
    outline = [e for e in bible.get("episodes") or [] if isinstance(e, dict)][:OUTLINE_CHUNK]
    chars = "; ".join(f"{c.get('name')} ({c.get('role', '')})" for c in bible.get("characters") or []
                      if isinstance(c, dict))
    while len(outline) < total:
        a, b = len(outline) + 1, min(total, len(outline) + OUTLINE_CHUNK)
        lib.update_film(fid, script_step=f"Lập dàn ý tập {a}-{b}/{total}")
        recent = "\n".join(f"- Tập {a - len(outline[-3:]) + i}: {e.get('title', '')}: {e.get('beats', '')} "
                           f"(kết: {e.get('cliffhanger', '')})" for i, e in enumerate(outline[-3:]))
        more = _chat(client, OUTLINE_PROMPT.format(
            title=film["title"], total=total, logline=bible.get("logline", ""), world=bible.get("world", ""),
            characters=chars, recent=recent, rules=RULES, a=a, b=b,
            ending="Tập cuối phải khép lại mọi tuyến truyện một cách thoả mãn." if b == total else ""))
        got = [e for e in more.get("episodes") or [] if isinstance(e, dict)][:b - a + 1]
        if not got:  # nothing usable: keep going with a generic outline rather than fail the film
            got = [{"title": f"Tập {n}", "beats": "tự phát triển tiếp mạch truyện"} for n in range(a, b + 1)]
        for k, e in enumerate(got):
            e["n"] = a + k
        outline.extend(got)
    bible["episodes"] = outline[:total]
    film = lib.film(fid)
    cast = [lib.character(c) for c in film["cast"] if lib.char_dir(c).exists()]
    film["identity"] = identity.merge(film, bible.get("characters"), bible.get("locations"), cast)
    film["bible"] = bible
    return lib.save_film(film)


def _outline(bible: dict, n: int) -> str:
    ep = next((e for e in bible.get("episodes") or [] if e.get("n") == n), None)
    if not ep and len(bible.get("episodes") or []) >= n:
        ep = bible["episodes"][n - 1]
    if not ep:
        return "tự phát triển tiếp mạch truyện"
    return (f"{ep.get('title', '')}. Mở đầu: {ep.get('hook', '')}. Diễn biến: {ep.get('beats', '')}. "
            f"Cú lật: {ep.get('twist', '')}. Kết treo: {ep.get('cliffhanger', '')}.")


def _write_episode(client: MuseClient, film: dict, bible: dict, ep: int, episodes: list[dict],
                   names: dict[str, str], cast_text: str) -> tuple[dict, str]:
    """One episode, requested in parts of <=12 scenes; short answers are topped up.
    Returns (episode, warning)."""
    from .films import episode_target  # films imports writer
    want = episode_target(film, ep)
    looks = "\n".join(f"- {c.get('name')}: {c.get('role', '')}; ngoại hình cố định: {c.get('look', '')}"
                      for c in bible.get("characters") or [] if isinstance(c, dict))
    previous = ""
    if episodes:
        recap = episodes[-10:]  # a long series: the last 10 summaries keep the prompt small
        first = len(episodes) - len(recap) + 1
        previous = ("Đã xảy ra:\n" + "\n".join(f"- Tập {first + i}: {e['summary'] or e['title']}"
                                                for i, e in enumerate(recap))
                    + f"\nCảnh cuối tập trước: {episodes[-1]['scenes'][-1]['shot']}")
    title, summary, scenes = f"Tập {ep}", "", []
    tries, max_tries = 0, math.ceil(want / SCENE_CHUNK) + 2
    while len(scenes) < want and tries < max_tries:
        tries += 1
        n = min(SCENE_CHUNK, want - len(scenes))
        part = ""
        if want > SCENE_CHUNK or scenes:
            part = (f" (cảnh {len(scenes) + 1} đến {len(scenes) + n} trong tổng {want} cảnh của tập"
                    + (f"; nối tiếp ngay sau cảnh: {scenes[-1]['shot']}" if scenes else "") + ")")
        raw = _chat(client, EPISODE_PROMPT.format(
            ep=ep, total=film["episodes_planned"], title=film["title"],
            logline=bible.get("logline", film.get("idea", "")), world=bible.get("world", ""),
            cast=cast_text + ("\n" + looks if looks else ""), outline=_outline(bible, ep),
            previous=previous, rules=RULES, scenes=n, part=part, fields=SCENE_FIELDS))
        new = [s for s in (clean_scene(i, names) for i in (raw.get("scenes") or [])) if s][:n]
        if not scenes:
            title = str(raw.get("title") or title).strip()[:80]
            summary = str(raw.get("summary") or "").strip()[:300]
        scenes.extend(new)
    if not scenes:
        raise FactoryError(f"Muse không viết được cảnh nào cho tập {ep}")
    warning = f"Tập {ep} chỉ có {len(scenes)}/{want} cảnh" if len(scenes) < want else ""
    return {"title": title, "summary": summary, "scenes": scenes}, warning


def write_script(lib: Library, client: MuseClient, fid: str, resume: bool = False,
                 should_stop: Callable[[], bool] = lambda: False) -> dict:
    """Bible first, then each episode from its outline. resume=True keeps the bible and the
    episodes already written (e.g. Muse went down at episode 17 of 30) and continues."""
    film = lib.film(fid)
    keep = resume and bool(film.get("bible"))
    episodes: list[dict] = list(film.get("episodes") or []) if keep else []
    warnings: list[str] = list(film.get("script_warnings") or []) if keep else []
    lib.update_film(fid, script_status="writing", script_error=None, episodes=episodes, script_warnings=warnings,
                    script_step="Viết tiếp" if keep else "Lập dàn ý")
    try:
        film = lib.film(fid) if keep else write_bible(lib, client, fid)
        _cast_list, names, cast_text = _cast(lib, film)
        bible = film.get("bible") or {}
        for ep in range(len(episodes) + 1, film["episodes_planned"] + 1):
            if should_stop():
                break
            lib.update_film(fid, script_step=f"Viết tập {ep}/{film['episodes_planned']}")
            episode, warning = _write_episode(client, film, bible, ep, episodes, names, cast_text)
            episodes.append(episode)
            if warning:
                warnings.append(warning)
            lib.update_film(fid, episodes=episodes, script_warnings=warnings)
        return lib.update_film(fid, script_status="ready", script_step="")
    except (ApiError, FactoryError) as exc:
        done = len(lib.film(fid).get("episodes") or [])
        lib.update_film(fid, script_status="failed", script_step="",
                        script_error=f"Dừng ở tập {done + 1}: {_reason(exc)}. Bấm Viết tiếp để làm tiếp.")
        raise


def _reason(exc: Exception) -> str:
    """Error text for the user: no "HTTP 502:" prefix, no trailing full stop."""
    return re.sub(r"^(?:HTTP \d+:\s*)+", "", str(exc))[:250].rstrip(" .")


def split_script(text: str) -> list[str]:
    """Split a pasted script on 'Tập 1', 'TẬP 2:', 'Episode 3'... headings."""
    parts = re.split(r"(?im)^\s*(?:#+\s*)?(?:tập|tap|episode|ep)\s*\d+\b.*$", text.strip())
    parts = [p.strip() for p in parts if p.strip()]
    return parts or ([text.strip()] if text.strip() else [])


def chunk_text(text: str, size: int = IMPORT_CHUNK) -> list[str]:
    """Cut on blank lines, then line ends, so a scene or a line of dialogue is never split."""
    chunks: list[str] = []
    cur = ""
    for block in re.split(r"\n\s*\n", text.strip()):
        while len(block) > size:  # one enormous paragraph: cut at the last line break before the limit
            cut = block.rfind("\n", 0, size)
            cut = cut if cut > size // 3 else size
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(block[:cut].strip())
            block = block[cut:].strip()
        if cur and len(cur) + len(block) + 2 > size:
            chunks.append(cur)
            cur = block
        else:
            cur = f"{cur}\n\n{block}" if cur else block
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def import_script(lib: Library, client: MuseClient, fid: str, text: str) -> dict:
    """Turn a pasted script into episodes without dropping any of it: each episode's text is
    converted in ~5000-character chunks; an episode longer than 30 scenes becomes parts
    ("Tập 3 (phần 2)")."""
    parts = split_script(text)
    if not parts:
        raise FactoryError("Kịch bản trống")
    film = lib.update_film(fid, script_status="writing", script_error=None, episodes=[], script_warnings=[],
                           episodes_planned=len(parts), script_step="Đọc kịch bản", source_script=text[:400000])
    _cast_list, names, cast_text = _cast(lib, film)
    episodes: list[dict] = []
    try:
        for n, part in enumerate(parts, start=1):
            chunks = chunk_text(part)
            title, summary, scenes = f"Tập {n}", "", []
            for k, chunk in enumerate(chunks, start=1):
                lib.update_film(fid, script_step=f"Chia cảnh tập {n}/{len(parts)}"
                                + (f", đoạn {k}/{len(chunks)}" if len(chunks) > 1 else ""))
                raw = _chat(client, IMPORT_PROMPT.format(cast=cast_text, style=_style(film),
                                                         fields=SCENE_FIELDS, text=chunk))
                if k == 1:
                    title = str(raw.get("title") or title).strip()[:80]
                    summary = str(raw.get("summary") or "").strip()[:300]
                scenes += [s for s in (clean_scene(i, names) for i in raw.get("scenes") or []) if s]
            if not scenes:
                raise FactoryError(f"Không chia được cảnh nào cho tập {n}")
            pieces = [scenes[i:i + MAX_SCENES] for i in range(0, len(scenes), MAX_SCENES)]
            for k, piece in enumerate(pieces, start=1):
                label = title if len(pieces) == 1 else f"{title} (phần {k})"
                episodes.append({"title": label[:80], "summary": summary if k == 1 else "", "scenes": piece})
            lib.update_film(fid, episodes=episodes, episodes_planned=max(len(parts), len(episodes)))
        lib.update_film(fid, script_step="Lập bộ nhận diện nhân vật, bối cảnh")
        try:
            identity.analyze(lib, client, fid, _chat)
        except Exception as exc:  # the script itself is fine: report it, the UI offers "Thử lại"
            lib.update_film(fid, identity_status=f"Lỗi bộ nhận diện: {vi_reason(str(exc))}")
        return lib.update_film(fid, script_status="ready", script_step="", episodes_planned=len(episodes),
                               scenes_per_episode=max(len(e["scenes"]) for e in episodes))
    except (ApiError, FactoryError) as exc:
        lib.update_film(fid, script_status="failed", script_error=str(exc)[:300], script_step="")
        raise


def rewrite_episode(lib: Library, client: MuseClient, fid: str, index: int, note: str) -> dict:
    film = lib.film(fid)
    episodes = list(film.get("episodes") or [])
    if not 0 <= index < len(episodes):
        raise LookupError(index)
    _cast_list, names, _text = _cast(lib, film)
    lib.update_film(fid, script_status="writing", script_step=f"Viết lại tập {index + 1}")
    try:
        current = json.dumps({k: episodes[index][k] for k in ("title", "summary", "scenes")}, ensure_ascii=False)
        raw = _chat(client, REWRITE_PROMPT.format(note=note.strip()[:500] or "hay hơn, kịch tính hơn",
                                                  rules=RULES, current=current, fields=SCENE_FIELDS))
        episodes[index] = clean_episode(raw, names, index + 1)
        return lib.update_film(fid, episodes=episodes, script_status="ready", script_step="")
    except (ApiError, FactoryError) as exc:
        lib.update_film(fid, script_status="ready", script_error=str(exc)[:300], script_step="")
        raise


def save_episodes(lib: Library, fid: str, episodes: list) -> dict:
    film = lib.film(fid)
    _cast_list, names, _text = _cast(lib, film)
    cleaned = [clean_episode(e if isinstance(e, dict) else {}, names, i)
               for i, e in enumerate(episodes[:60], start=1)]
    return lib.update_film(fid, episodes=cleaned, episodes_planned=len(cleaned),
                           script_status="ready", script_error=None)
