"""Turn muse2api error text (mostly Chinese) into one of four actions."""

from __future__ import annotations

import re
from enum import Enum


class Verdict(Enum):
    RETRY = "retry"        # temporary: busy, timeout, network -> try again with backoff
    WAIT_QUOTA = "quota"   # account out of allowance -> pause the batch, try later
    REJECTED = "rejected"  # Muse refused / bad input -> needs a prompt or file change
    FATAL = "fatal"        # no usable account / wrong key -> stop the whole batch


# Order matters: the first match wins.
_RULES: list[tuple[Verdict, re.Pattern[str]]] = [
    (Verdict.FATAL, re.compile(
        r"没有可用(的生成)?账号|会话认证失败|已被 muse\.ai 登出|API key|Authorization|"
        r"HTTP 401", re.I)),
    # Muse also says it in words (Vietnamese/English text instead of a video): before REJECTED,
    # or a daily-limit answer is "softened" and retried, burning attempts
    # "额度查询失败 / 额度读取失败" = the quota could not be READ, not used up (parked a fresh account, 2026-12-02)
    (Verdict.WAIT_QUOTA, re.compile(r"额度(?!查询失败|读取失败)|quota|rate.?limit|HTTP 429|hết lượt|giới hạn video|daily limit|"
                                    r"(?:chạm|đạt|vượt|hết)\s+(?:giới hạn|hạn mức)|"
                                    r"reached (?:your|the|a) (?:daily |video )?limit", re.I)),
    # an account Muse will not make videos for in this country/region (a lasting limit of that
    # account, not of the prompt): wait like a used-up account so another account can take it
    (Verdict.WAIT_QUOTA, REGION_RE := re.compile(
        r"国家/地区|所在(?:的)?地区|không khả dụng[^.]{0,60}khu vực|ở khu vực của bạn|"
        r"not available in your (?:country|region)", re.I)),
    (Verdict.REJECTED, re.compile(
        r"模型未生成媒体|仅返回文本|refus|格式无效|编码无效|不受支持|超过 \d+ ?MiB|"
        r"参考素材最多|参考图必须|无法确认参考视频时长|HTTP 400|HTTP 422", re.I)),
]


def classify(message: str) -> Verdict:
    for verdict, pattern in _RULES:
        if pattern.search(message or ""):
            return verdict
    return Verdict.RETRY


class FactoryError(RuntimeError):
    """Error shown to the user as-is (already in Vietnamese)."""


# muse2api speaks Chinese; show users what happened in plain Vietnamese (first match wins)
_VI: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"首字响应超时|等待助手|回复超时|Still sending|VM 连接超时"),
     "Muse phản hồi quá chậm (đang quá tải). Thử lại sau ít phút."),
    (re.compile(r"没有可用(的生成)?账号|没有可用账号"), "Không còn tài khoản Muse dùng được. Vào Tài khoản để kiểm tra."),
    (re.compile(r"会话认证失败|登出|HTTP 401"), "Tài khoản Muse bị đăng xuất. Đăng nhập lại rồi nhập lại tài khoản."),
    (REGION_RE, "Một tài khoản Muse không được tạo video ở khu vực hiện tại (giới hạn lâu dài của tài khoản đó). "
               "Vào Tài khoản tắt tài khoản đó; Studio tự chuyển sang tài khoản khác."),
    (re.compile(r"额度(?!查询失败|读取失败)|quota|hết lượt|giới hạn video|daily limit|reached (?:your|the|a) (?:daily |video )?limit", re.I),
     "Tài khoản đã hết lượt Muse. Studio sẽ tự chạy tiếp khi có lượt mới."),
    (re.compile(r"模型未生成媒体|仅返回文本"), "Muse từ chối nội dung này. Viết lại mô tả nhẹ nhàng hơn."),
    (re.compile(r"找不到上传控件"), "Muse không mở được nút tải ảnh lên ở tài khoản này (trang Muse chưa tải xong). "
                                "Studio thử lại; nếu lặp lại, bấm Kiểm tra tài khoản đó."),
    (re.compile(r"排队时限|等待空闲账号|繁忙"), "Tất cả tài khoản đang bận. Thử lại sau."),
    (re.compile(r"超时"), "Quá thời gian chờ Muse."),
    (re.compile(r"HTTP 0:|không kết nối được"), "Server Muse chưa chạy. Mở start.bat."),
]


def vi_reason(message: str) -> str:
    """Plain Vietnamese for a muse2api error; unknown messages pass through (shortened)."""
    for pattern, text in _VI:
        if pattern.search(message or ""):
            return text
    bare = re.sub(r"^(?:HTTP \d+:\s*)+", "", message or "")  # ApiError adds the prefix again
    return (bare or "Lỗi không rõ")[:250]


_BUSY = re.compile(r"排队时限|排队超时|等待空闲账号|繁忙")


def is_busy(message: str | None) -> bool:
    """The server never got to the job (queue timeout, no free account): not the job's fault."""
    return bool(_BUSY.search(message or ""))


def is_transient(exc: Exception) -> bool:
    """Worth retrying the same request a bit later (overload, timeout, network)."""
    status = getattr(exc, "status", None)
    return status in (0, 500, 502, 503, 504) or bool(re.search(r"超时|繁忙|timeout|timed out", str(exc), re.I))
