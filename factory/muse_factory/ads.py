"""Ad studio: short video ads built like a performance-creative team would.

Structure (every variant): HOOK (0-3 s pattern interrupt) -> INSIGHT (an unspoken truth the
viewer recognises, before any product) -> PROBLEM/TENSION -> the PRODUCT as the natural answer
-> PROOF (demo, before/after, real reaction) -> BENEFIT as a feeling -> CTA with a reason to act
now. Several variants differ in their hook angle (for A/B testing). Product photos are locked
into every product shot; the CTA is also burned in as an end card in post-production.
"""

from __future__ import annotations

import re
from typing import Callable

from .client import ApiError, MuseClient
from .errors import FactoryError
from .library import Library

FRAMEWORKS = {
    "auto": ("Muse tự chọn", "Chọn cấu trúc hợp nhất với sản phẩm và khách hàng."),
    "pas": ("Vấn đề – Khuấy động – Giải pháp", "Nêu nỗi đau, làm nó nhói hơn bằng một khoảnh khắc thật, rồi sản phẩm giải quyết."),
    "aida": ("AIDA", "Gây chú ý → khơi tò mò → khiến muốn có → kêu gọi hành động."),
    "bab": ("Trước – Sau", "Cuộc sống trước khi có sản phẩm → sau khi có → sản phẩm là cầu nối."),
    "story": ("Kể chuyện cảm xúc", "Một câu chuyện nhỏ đời thường chạm cảm xúc; sản phẩm xuất hiện tự nhiên ở khoảnh khắc then chốt."),
    "ugc": ("Người thật review", "Một người bình thường nói với ống kính như quay điện thoại: thật, gần gũi, có trải nghiệm cụ thể."),
    "demo": ("Trình diễn sản phẩm", "Cho thấy sản phẩm hoạt động: chi tiết, kết quả rõ ràng, so sánh trực quan."),
}
TONES = {
    "cam-dong": "cảm động, ấm áp, chạm tim",
    "hai-huoc": "hài hước, duyên, bất ngờ",
    "sang-trong": "sang trọng, tinh tế, chậm rãi",
    "nang-dong": "năng động, trẻ trung, nhịp nhanh",
    "chan-thuc": "chân thực, gần gũi như người thật",
}
HOOK_ANGLES = [
    "một câu hỏi chạm đúng nỗi đau của khách hàng",
    "kết quả trước–sau gây tò mò ngay khung đầu",
    "một khoảnh khắc đời thường ai cũng từng trải qua",
    "một sự thật/con số bất ngờ (không phóng đại)",
    "một lời thú nhận chân thật của nhân vật",
]
BEATS = ["hook", "insight", "problem", "solution", "proof", "benefit", "cta"]

AD_RULES = """Quy tắc quảng cáo hiệu quả (bắt buộc):
- HOOK trong 3 giây đầu: hình ảnh hoặc câu nói khiến người lướt phải dừng lại. Không mở đầu bằng logo hay chào hỏi.
  Người xem rơi rất nhanh (còn ~50% ở giây 2, ~20% ở giây 3), nên giây đầu phải có chuyển động/hình lạ ngay.
- Hook phải HIỂU ĐƯỢC KHI TẮT TIẾNG: điều gây tò mò nằm trong hình (hành động, vật thể, biểu cảm), không chỉ trong lời.
- Hook gọi đúng người mua (thấy ngay "cái này dành cho mình"), và lời hứa ở hook khớp đúng thứ được bán ở cuối.
- Sản phẩm/thương hiệu lộ diện sớm (trong 1/3 đầu video); để tới cuối mới thấy thì người xem không nhớ là của ai.
- Các phiên bản phải khác nhau bằng HÌNH ẢNH mở đầu (bối cảnh, hành động, khung hình), không chỉ đổi câu chữ.
- INSIGHT: một sự thật thầm kín của khách hàng (điều họ cảm thấy nhưng ít khi nói ra), chạm cảm xúc,
  xuất hiện TRƯỚC khi nói về sản phẩm.
- Sản phẩm xuất hiện như lời giải tự nhiên, không bán hàng lộ liễu. Cho thấy bằng hình ảnh (show, don't tell).
- PROOF: chứng minh bằng hành động, kết quả, cảm nhận thật — không dùng số liệu bịa.
- BENEFIT nói bằng cảm xúc khách nhận được, không liệt kê thông số.
- CTA rõ ràng, một hành động duy nhất, có lý do làm ngay (ưu đãi, số lượng, thời hạn nếu có thật).
- Tuân thủ luật quảng cáo Việt Nam: không "tốt nhất/số 1/duy nhất", không hứa chữa bệnh, không so sánh hạ thấp đối thủ.
- Thoại ngắn, tự nhiên như người thật nói, tối đa 18 từ mỗi câu."""

AD_PROMPT = """Viết kịch bản video quảng cáo {seconds} giây, khung {aspect}, phiên bản {k}/{n}.
Sản phẩm: {product}{brand}
Khách hàng mục tiêu: {audience}
Insight gợi ý (có thể đào sâu hơn): {insight}
Lợi ích chính: {benefits}
Ưu đãi / lời kêu gọi: {offer}
Giọng điệu: {tone}
Cấu trúc: {framework}
Góc hook của phiên bản này: {angle} (khác hẳn các phiên bản khác).
Phong cách hình ảnh: {style}
Nhân vật có sẵn: {cast}
{rules}
{dop}
Đúng {scenes} cảnh. Mỗi cảnh thêm khoá "beat" (một trong {beats}) và "product" (true nếu sản phẩm xuất hiện trong khung).
Cảnh đầu là "hook", cảnh cuối là "cta".
{fields}
Trả về JSON: {{"title": "tên ngắn của phiên bản", "insight": "insight dùng trong phiên bản", "hook_line": "câu hook",
"cta_line": "lời kêu gọi hiện ở thẻ cuối (tối đa 8 từ)", "scenes": [ ...các cảnh... ]}}"""


def clean_brief(body: dict) -> dict:
    """The ad brief from the form; product is required, everything else optional."""
    product = str(body.get("product") or "").strip()
    if not product:
        raise FactoryError("Quảng cáo cần tên sản phẩm")
    seconds = int(body.get("seconds") or 30)
    framework = str(body.get("framework") or "auto")
    tone = str(body.get("tone") or "chan-thuc")
    return {
        "product": product[:120], "brand": str(body.get("brand") or "").strip()[:80],
        "audience": str(body.get("audience") or "").strip()[:300],
        "insight": str(body.get("insight") or "").strip()[:500],
        "benefits": str(body.get("benefits") or "").strip()[:500],
        "offer": str(body.get("offer") or "").strip()[:200],
        "cta": str(body.get("cta") or "").strip()[:80],
        "tone": tone if tone in TONES else "chan-thuc",
        "framework": framework if framework in FRAMEWORKS else "auto",
        "seconds": max(10, min(120, seconds)),
        "variants": max(1, min(5, int(body.get("variants") or 1))),
        "product_images": [],
    }


def scenes_for(seconds: int) -> int:
    """Ad shots are short: ~6 s each (Muse renders 5-10 s), at least a hook + a CTA."""
    return max(2, min(20, round(seconds / 6)))


def write_ads(lib: Library, client: MuseClient, fid: str, chat: Callable[[MuseClient, str], dict],
              should_stop: Callable[[], bool] = lambda: False) -> dict:
    """One episode per variant (A, B, C...), each a complete ad with its own hook angle."""
    from .films import style_text
    from .writer import RULES, SCENE_FIELDS, _cast, clean_scene

    film = lib.film(fid)
    brief = film["ad"]
    _cast_list, names, cast_text = _cast(lib, film)
    dop = RULES.split("Quy tắc đạo diễn hình ảnh", 1)[-1]
    lib.update_film(fid, script_status="writing", script_error=None, episodes=[], script_step="Tìm insight và hook")
    episodes: list[dict] = []
    try:
        for k in range(1, brief["variants"] + 1):
            if should_stop():
                break
            lib.update_film(fid, script_step=f"Viết phiên bản {chr(64 + k)} ({k}/{brief['variants']})")
            raw = chat(client, AD_PROMPT.format(
                seconds=brief["seconds"], aspect=film["aspect"], k=k, n=brief["variants"],
                product=brief["product"], brand=f" (thương hiệu {brief['brand']})" if brief["brand"] else "",
                audience=brief["audience"] or "tự xác định khách hàng phù hợp nhất",
                insight=brief["insight"] or "tự tìm insight sâu sắc nhất",
                benefits=brief["benefits"] or "tự rút ra từ sản phẩm", offer=brief["offer"] or "không có ưu đãi đặc biệt",
                tone=TONES[brief["tone"]], framework=FRAMEWORKS[brief["framework"]][1],
                angle=HOOK_ANGLES[(k - 1) % len(HOOK_ANGLES)], style=style_text(film), cast=cast_text,
                rules=AD_RULES, dop="Quy tắc đạo diễn hình ảnh" + dop, scenes=scenes_for(brief["seconds"]),
                beats=", ".join(BEATS), fields=SCENE_FIELDS))
            scenes = []
            for item in raw.get("scenes") or []:
                scene = clean_scene(item, names)
                if not scene:
                    continue
                beat = str(item.get("beat") or "").strip().lower()
                scene["beat"] = beat if beat in BEATS else ""
                scene["product"] = bool(item.get("product")) or scene["beat"] in ("solution", "proof", "cta")
                scenes.append(scene)
            if not scenes:
                raise FactoryError(f"Muse không viết được phiên bản {chr(64 + k)}")
            scenes[0]["beat"], scenes[-1]["beat"] = scenes[0]["beat"] or "hook", scenes[-1]["beat"] or "cta"
            if scenes[-1]["beat"] == "cta":
                scenes[-1]["product"] = True  # the closing CTA shot always shows the product
            cta = str(raw.get("cta_line") or brief["cta"] or brief["offer"] or "Mua ngay").strip()[:60]
            episodes.append({"title": f"Phiên bản {chr(64 + k)}: {str(raw.get('title') or '').strip()[:60]}".rstrip(": "),
                             "summary": str(raw.get("insight") or "").strip()[:300],
                             "hook_line": str(raw.get("hook_line") or "").strip()[:200],
                             "cta_line": cta, "scenes": scenes})
            lib.update_film(fid, episodes=episodes)
        return lib.update_film(fid, script_status="ready", script_step="", episodes_planned=len(episodes),
                               scenes_per_episode=max(len(e["scenes"]) for e in episodes))
    except (ApiError, FactoryError) as exc:
        lib.update_film(fid, script_status="failed", script_step="",
                        script_error=re.sub(r"^(?:HTTP \d+:\s*)+", "", str(exc))[:250])
        raise


def product_lines(lib: Library, film: dict, scene: dict, first_token: int) -> tuple[list[str], list[str]]:
    """KHOÁ SẢN PHẨM line + product photo refs for a scene showing the product."""
    brief = film.get("ad") or {}
    if not brief or not scene.get("product"):
        return [], []
    folder = lib.film_dir(film["id"]) / "product"
    refs = [str(folder / n) for n in brief.get("product_images") or [] if (folder / n).is_file()][:2]
    tokens = "".join(f"[图{first_token + i}]" for i in range(len(refs)))
    line = (f"KHOÁ SẢN PHẨM {brief['product']}: " + (f"giữ đúng hình dáng, màu sắc, chất liệu và nhãn trên bao bì như "
            f"{tokens}; " if refs else "") + "sản phẩm sạch, sáng, nổi bật, được cầm/dùng tự nhiên, không méo hình.")
    return [line], refs
