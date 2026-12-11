# Quyết định kỹ thuật

## 2026-12-01 — Ghép mặt thật sau khi render (Giai đoạn 3)

**Vì sao:** đo ở Giai đoạn 0 (docs/findings.md) cho thấy Muse tự vẽ lại mặt trong 1,5 giây đầu.
Mặt trong clip chỉ giống ảnh thật khoảng 0.16, trong khi cùng một người phải đạt 0.36. Sửa prompt
không chữa được, nên mặt được ghép lại sau khi render.

**Cách làm:**
- Container `backend/faceswap` (CPU, cổng 18640) lo phần chạy model: tìm mặt, trích đặc trưng
  ArcFace, ghép mặt, làm nét mặt.
- `factory/muse_factory/faceswap.py` quyết định ghép ai: bám từng khuôn mặt qua các khung, đối chiếu
  với người mà cảnh cần có, rồi mới ghép.
- Bước ghép chạy trong `Studio._verify`, ngay sau QC hình và trước khi chấm mặt. Khung bàn giao cho
  cảnh nối tiếp vì thế lấy từ clip đã có mặt thật.
- Bản render gốc được giữ ở `<job>.raw.mp4`, kết quả ghi vào `<job>.swap.json`.

**Điều kiện ghép (tất cả phải đúng):**
- Nhân vật là người, có trong thư viện và đã tích `face_consent`. Thiếu cờ này thì không ghép.
- Chỉ ghép cho người có trong cast của cảnh. Người qua đường (xuất hiện dưới `MIN_SHARE` = 20% số
  khung), người ở hậu cảnh (mặt nhỏ hơn `PROMINENT` = 45% mặt lớn nhất) và mặt nhỏ hơn
  `MIN_FACE_PX` = 48 px đều được giữ nguyên như Muse vẽ.
- Khi số mặt nhiều hơn số người trong cast, một mặt phải đạt cosine ArcFace ≥ `ASSIGN_MIN` = 0.20
  mới được gán cho nhân vật.
- Nếu hai cách gán mặt–người có tổng điểm chênh nhau dưới `ASSIGN_MARGIN` = 0.05 thì coi như đoán
  mò: những mặt đó không được ghép.
- Người trong cast không tích đồng ý vẫn được tính khi gán. Nhờ vậy mặt của họ không bị gán nhầm
  cho người khác.

**Giấy phép model:**
- Chưa có model ghép mặt mã nguồn mở nào rõ ràng được phép dùng thương mại.
- inswapper_128 và ArcFace buffalo_l (InsightFace) chỉ được dùng phi thương mại. Muốn dùng thương
  mại phải mua giấy phép của InsightFace.
- hyperswap ghi giấy phép "ResearchRAIL". SimSwap là CC BY-NC. blendswap là CC BY-NC-SA. Repo GHOST
  là Apache-2.0 nhưng vẫn cần ArcFace w600k_r50.
- GFPGAN 1.4 là Apache-2.0 nhưng kéo theo thành phần StyleGAN2 của NVIDIA, chỉ được dùng cho nghiên
  cứu.

→ **Mặc định chỉ dùng nội bộ hoặc thử nghiệm.** Video đăng bán hay chạy quảng cáo cần giấy phép
InsightFace trước. Container trả về giấy phép đang dùng ở `/health`, và giá trị này được ghi vào
`<job>.swap.json`.

**Nghiệm thu:** chạy `python spikes/swap_test.py` trên clip thật. Trung vị điểm mặt sau khi ghép
phải ≥ 0.36 (faceqc dùng SFace, khác model với ArcFace mà bộ ghép dùng).

## 2026-12-01 — Chuỗi nén video (giảm nhiễu)

**Vì sao:** phim xuất ra bị nhiễu và trông xấu. Đo bằng `python spikes/encode_audit.py`: 4 clip
Muse thật của 2 phim (720p, H.264 2–5 Mbps, không gắn nhãn màu), mỗi clip lấy 4 giây. Mỗi bước
được so với bản gốc chưa nén lại. Kết quả nằm ở `spikes/out/encode_audit*.json`.

**Chuỗi cũ:** `normalize_clip` (crf 18) → `_xfade` (crf 18; phim trên 24 cảnh qua thêm một lượt
xfade nữa) → `finish_video` (lanczos 1080p + unsharp, crf 18). Tổng cộng mỗi khung bị nén mất dữ
liệu 3–4 lần.

| Bước (trung bình 4 clip) | PSNR-Y | SSIM | VMAF | nhiễu thêm* | độ gắt** | Mbps |
|---|---|---|---|---|---|---|
| cũ: normalize | 47.9 | 0.993 | – | 0.96 | 0.99 | 3.0 |
| cũ: xfade | 46.2 | 0.991 | – | 1.09 | 0.99 | 2.9 |
| cũ: xfade lượt 2 | 45.3 | 0.989 | – | 1.17 | 0.99 | 2.8 |
| cũ: bản cuối (unsharp 0.6) | 43.2 | 0.984 | 98.6 | 1.25 | 1.17 | 6.9 |
| unsharp hai lớp 0.9 + 0.35 (bản đang có trên đĩa) | 41.1 | 0.982 | 99.8 | 1.60 | 1.38 | 7.8 |
| mới: normalize crf 4 | 54.1 | 0.998 | – | 0.58 | 1.00 | 19.8 |
| mới: bản cuối | 47.9 | 0.992 | 99.8 | 0.93 | 1.07 | 9.6 |
| mới + look `dien-anh` (không giới hạn bitrate) | – | – | – | – | 1.45 | 42.2 |
| mới + look `dien-anh` + VBV 20M | – | – | – | – | 1.40 | 16.8 |

\* RMS phần chi tiết mịn (luma trừ gblur σ 1.5) lệch so với gốc; 0 = giống hệt.
\*\* năng lượng chi tiết mịn so với gốc; > 1 = gắt hơn hoặc nhiễu hơn gốc.
Look có chỉnh màu nên PSNR không còn ý nghĩa; chỉ xem độ gắt và Mbps.

**Chuỗi mới (`media.py`):**
- `NORM_X264` crf 4 cho các phần cắt sẵn trong `.norm`: khoảng 25 MB cho mỗi clip 10 giây. Phim
  180 cảnh tốn khoảng 4,5 GB, bản cũ khoảng 0,7 GB. File `.norm` cũ không có đuôi `-m1` có thể xoá.
- `MASTER_X264` (`-qp 0`) cho các lượt xfade và file raw của tập: không mất dữ liệu.
- `DELIVERY_X264` crf 16, preset slow, tune film, High, yuv420p, faststart, VBV 20M/40M: lần nén
  mất dữ liệu duy nhất. Bản cuối nặng hơn khoảng 1,4 lần, lượt encode chậm hơn khoảng 2 lần.
- `SHARPEN` đổi lại một lớp `unsharp=3:3:0.3`.
- `join_clips` (lô thường) ra file giao luôn (`master=False`). `films.produce_episode` nhận file raw
  không mất dữ liệu rồi `finish_video` nén một lần.

**Màu:** Y của nguồn nằm trong khoảng 5–250, phân vị 10–90% nằm trong 18–155. Đây là dải hẹp (tv)
và chuỗi không đổi dải hay ma trận màu, nên không có lỗi bạc màu hay mất chi tiết vùng tối do dải
màu. Nhãn màu vẫn để trống như nguồn, vì không biết Muse dùng bt709 hay bt601.

**Chưa đo:** banding (chưa có số), xfade thật giữa hai clip (thay bằng nén lại cùng thông số), chữ,
phụ đề, fade, và zscale (lỗi khi đo).

**Còn mở:** look mặc định `dien-anh` thêm `noise=alls=3:allf=t`. Đây là nguồn nhiễu lớn nhất (độ gắt
1.40–1.72) và dễ bị nền tảng nén lại thành vệt khối. Nên bỏ nhiễu này hoặc để look mặc định là
`off`. Việc này do phiên sở hữu LOOKS quyết định.

> Các script `spikes/` nhắc ở trên đã xoá khỏi repo (2026-12-03); lấy lại bằng `git show a1c97cc:spikes/<tên file>`.
