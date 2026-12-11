# Xưởng render công nghiệp: khảo sát repo + skill (2026-12-02)

Tài liệu này gồm 3 phần: (1) repo này đang có gì — đo thật trong mã nguồn, (2) repo/skill bên ngoài
đáng học, (3) đường nâng cấp để "render phim/tiểu thuyết" ở mức xưởng, không phải mức demo.

Số sao/giấy phép lấy trực tiếp từ GitHub API ngày 2026-12-02. Máy này **không tìm kiếm web được**
(`Insufficient Balance` ở tool search), nên phần "mượn gì" là đọc mã + kinh nghiệm, không phải
trích dẫn tài liệu của họ.

---

## 1. Hiện trạng repo (đo thật)

| Thành phần | Quy mô | Ghi chú |
|---|---|---|
| `factory/muse_factory/` | 40 module Python, stdlib | `studio.py` 146 KB, `films.py` 64 KB, `synth.py` 36 KB |
| Giao diện `web/` | 9 màn, ~12.000 dòng JS/CSS thuần | `films.js` 1150 dòng, `app.js` 618, `index.html` 654 |
| Test | 32 file trong `factory/tests/` | có `fake_server.py` giả lập Muse |
| Backend | `muse2api` (vendored, MIT) + 3 container phụ | `faceqc` chấm mặt CPU, `faceswap` |

### Điểm mạnh — thứ các tool ngoài kia thường thiếu

1. **Vòng lặp chất lượng có đo**: `qc.py` (đen/đứng hình/nhiễu/nháy/cắt lỗi) + `likeness.py` (điểm mặt
   SFace, phát hiện trôi mặt giữa clip) → clip dưới ngưỡng bị **dựng lại**, giữ bản tốt hơn (`<job>.best`).
2. **Khoá giọng bằng xử lý tín hiệu, không tin prompt**: `voicematch.py` đo cao độ, kéo từng câu về giọng
   mẫu bằng rubberband. Đây là bài học từ chính dữ liệu: Muse bỏ qua `[音频1]` (99 Hz trả về 123–162 Hz).
3. **Kế hoạch nối cảnh** (`films.chain_flags`, `join_plan`, `media.assemble`): chỉ nối khi cùng bối cảnh
   **và** cùng họ cỡ cảnh, cắt đúng khung bàn giao, tự cắt đuôi đứng hình/chậm dần.
4. **Kinh tế học của quota**: `quota_guard`, `errors.classify` → WAIT_QUOTA/REJECTED/FATAL, không tính lượt
   khi lỗi do server. Đây là thứ mọi studio thật đều cần mà repo hobby không có.
5. **Tự chữa**: `heal.soften` viết lại prompt khi Muse từ chối, `Studio._revive` xếp lại clip chết.

### Khoảng trống so với mức "công nghiệp"

| # | Thiếu | Hệ quả |
|---|---|---|
| 1 | Không có **run inspector** (xem 1 cảnh = 1 node: input ảnh, prompt, take, điểm QC, chi phí) | Khi cảnh xấu, phải đọc log/JSON mới hiểu vì sao |
| 2 | Không có **timeline** thật (kéo thả, waveform, xem khung) | Duyệt phim dài 360 cảnh bằng danh sách là cực hình |
| 3 | Không có **hàng đợi trực quan** (vị trí, ETA, uỷ tiên, tạm dừng từng job) | Chỉ thấy "đang chạy / xong" |
| 4 | **Một nhà cung cấp** (Muse) | Muse là 10 s/720p; không có Kling/Seedance/Wan cho cảnh cần đẹp hơn |
| 5 | **QC hẹp**: mới có mặt + đen/đứng hình | Không chấm được nét, nháy, phụ đề lệch, độ khớp keyframe |
| 6 | **Chọn bản bằng tay** (`Thêm bản`) | 360 cảnh × 3 bản = không ai ngồi chọn |
| 7 | **Không xuất EDL/OTIO** | Không đưa sang DaVinci/Premiere để dựng lại |
| 8 | **Không có "shot card" chuẩn** (recipe đầy đủ để tái lập) | Đã có `spec_hash` + recipe cache, nhưng chưa thành định dạng mở |
| 9 | Nhập tiểu thuyết mới ở mức "dán kịch bản" | Chưa có chương → beat → scene graph, chưa theo dõi nhân vật xuyên chương |

Số liệu nền có sẵn trong `docs/findings.md`: khung bàn giao giống ảnh thật chỉ **0.156**, khung 0 của clip
nối tiếp giống khung bàn giao **0.898** (Muse chép lại đúng mặt sai), điểm mặt ổn định thật chỉ **0.15–0.45**.

---

## 2. Repo nên học

### 2.1 ComfyUI & hệ node video — chuẩn de-facto của "công nghiệp"

| Repo | Sao | Giấy phép | Ngôn ngữ | Cập nhật | Mượn gì |
|---|---:|---|---|---|---|
| [Comfy-Org/ComfyUI](https://github.com/Comfy-Org/ComfyUI) | 149.5k | GPL-3.0 | Python | 2026-12-02 | Kiến trúc graph + queue; cách đóng gói "workflow" thành file chia sẻ được |
| [Comfy-Org/ComfyUI_frontend](https://github.com/Comfy-Org/ComfyUI_frontend) | 2.1k | GPL-3.0 | TypeScript | 2026-12-02 | Cấu trúc store/command của một UI node chạy production |
| [Comfy-Org/ComfyUI-Manager](https://github.com/Comfy-Org/ComfyUI-Manager) | 17.0k | GPL-3.0 | Python | 2026-12-02 | "Registry" node: cài/bật/tắt, kiểm tra phiên bản |
| [kijai/ComfyUI-WanVideoWrapper](https://github.com/kijai/ComfyUI-WanVideoWrapper) | 6.8k | Apache-2.0 | Python | 2026-11-13 | Cách bọc model video lớn (Wan) thành node: chia đoạn, nối, VAE tile |
| [kijai/ComfyUI-KJNodes](https://github.com/kijai/ComfyUI-KJNodes) | 3.5k | GPL-3.0 | Python | 2026-12-01 | Tiện ích ảnh/mask/color — nhiều mẹo hậu kỳ |
| [Kosinkadink/ComfyUI-VideoHelperSuite](https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite) | 1.9k | GPL-3.0 | Python | 2026-11-24 | Chuẩn load/save video + audio trong pipeline node |
| [cubiq/ComfyUI_IPAdapter_plus](https://github.com/cubiq/ComfyUI_IPAdapter_plus) | 6.2k | GPL-3.0 | Python | 2025-04-14 | Khoá phong cách/nhân vật bằng ảnh tham chiếu |
| [city96/ComfyUI-GGUF](https://github.com/city96/ComfyUI-GGUF) | 4.3k | Apache-2.0 | Python | 2026-01-12 | Lượng tử hoá để chạy model 14B trên GPU nhỏ |

### 2.2 Tiểu thuyết / truyện → phim (Trung Quốc)

| Repo | Sao | Giấy phép | Ngôn ngữ | Cập nhật | Mượn gì |
|---|---:|---|---|---|---|
| [harry0703/MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) | 147.1k | MIT | Python | 2026-12-01 | Pipeline 1 nút: chủ đề → thoại →素材 → phụ đề → BGM; UX hàng loạt đơn giản nhất |
| [HBAI-Ltd/Toonflow-app](https://github.com/HBAI-Ltd/Toonflow-app) | 23.4k | MIT | TypeScript | 2026-11-27 | **Gần repo này nhất**: canvas vô hạn, agent, kịch bản → tài sản → clip trong một mặt phẳng |
| [linyqh/NarratoAI](https://github.com/linyqh/NarratoAI) | 12.0k | MIT | Python | 2026-10-24 | Tự động dựng từ footage có sẵn + thuyết minh; cách căn phụ đề theo thoại |
| [jianchang512/pyvideotrans](https://github.com/jianchang512/pyvideotrans) | 19.9k | GPL-3.0 | Python | 2026-12-01 | Lồng tiếng/dịch video — cần nếu đưa phim sang thị trường khác |
| [ddcat-ai/open-ai-canvas](https://github.com/ddcat-ai/open-ai-canvas) | 2.1k | MIT | TypeScript | 2026-12-01 | 影策: canvas cho phim AI, phân cảnh + quản lý tài sản + agent |
| [alecm20/story-flicks](https://github.com/alecm20/story-flicks) | 2.6k | (không rõ) | Python | 2025-03-12 | Bản tối giản "chủ đề → video"; đã ngừng cập nhật, chỉ đọc để tham khảo |
| [EvoLinkAI/ai-short-drama](https://github.com/EvoLinkAI/ai-short-drama) | 71 | (không rõ) | TypeScript | 2026-06-24 | Kiến trúc novel → kịch bản → storyboard → ảnh → video → voiceover, nhiều model |

### 2.3 Model video Trung Quốc (nguồn "đẹp" thật sự)

| Repo / sản phẩm | Trạng thái | Vì sao đáng |
|---|---|---|
| [Wan-Video/Wan2.2](https://github.com/Wan-Video/Wan2.2) | 19.1k, Apache-2.0, 2026-09-21 | Mã nguồn mở mạnh nhất hiện tại (Alibaba); có I2V + TI2V 5B chạy máy nhỏ |
| [Tencent-Hunyuan/HunyuanVideo](https://github.com/Tencent-Hunyuan/HunyuanVideo) | 12.9k, 2026-10-08 | Chuyển động mượt, chất điện ảnh |
| `THUDM/CogVideoX` | chưa xác minh (API hết lượt) | Nhẹ, nhiều bản fine-tune cho phim ngắn |
| 可灵 Kling (Kuaishou), 即梦 Jimeng/Seedance (ByteDance), 海螺 Hailuo (MiniMax), Vidu | API thương mại | Chất lượng cao nhất hiện nay; dùng làm "model cho cảnh đinh" |
| [hpcaitech/Open-Sora](https://github.com/hpcaitech/Open-Sora) | 30.0k, Apache-2.0, 2026-04-09 | Tham chiếu huấn luyện/tinh chỉnh video model |

### 2.4 Khoá nhân vật & khớp khẩu hình

| Repo | Sao | Giấy phép | Cập nhật | Mượn gì |
|---|---:|---|---|---|
| [facefusion/facefusion](https://github.com/facefusion/facefusion) | 30.9k | (tuỳ chọn) | 2026-12-01 | Pipeline swap mặt theo dõi video; repo đã có `faceswap.py` chưa commit |
| [instantX-research/InstantID](https://github.com/instantX-research/InstantID) | 12.0k | Apache-2.0 | 2024-07-18 | Khoá mặt 1 ảnh, giữ được góc nghiêng |
| [TencentARC/PhotoMaker](https://github.com/TencentARC/PhotoMaker) | 10.1k | (không rõ) | 2024-10-31 | Khoá mặt từ nhiều ảnh, ổn định danh tính |
| [ToTheBeginning/PuLID](https://github.com/ToTheBeginning/PuLID) | 3.6k | Apache-2.0 | 2025-07-31 | Khoá mặt nhẹ, chất lượng cao, dùng trong ComfyUI |
| [TMElyralab/MuseTalk](https://github.com/TMElyralab/MuseTalk) | 7.1k | MIT | 2026-11-30 | Lip-sync thời gian thực, sửa khẩu hình sau khi render |
| [bytedance/LatentSync](https://github.com/bytedance/LatentSync) | 6.4k | Apache-2.0 | 2025-06-20 | Lip-sync chất lượng cao hơn Wav2Lip |

### 2.5 Hậu kỳ, QC, ghép

| Repo | Sao | Giấy phép | Mượn gì |
|---|---:|---|---|
| [remotion-dev/remotion](https://github.com/remotion-dev/remotion) | 77.1k | (tuỳ chọn) | Sinh title/lower-third/CTA bằng React thay cho `drawtext` của ffmpeg |
| [Breakthrough/PySceneDetect](https://github.com/Breakthrough/PySceneDetect) | 5.7k | BSD-3 | Cắt cảnh chính xác hơn `ffmpeg scene` (đang dùng trong `samples.py`) |
| `Netflix/vmaf` | chưa xác minh | BSD | Chấm chất lượng nén giữa các lần ghép |
| `OpenTimelineIO` | chưa xác minh | Apache-2.0 | Xuất timeline sang Resolve/Premiere |

### 2.6 UI để học (nếu muốn "dạng node")

| Thư viện | Dùng để |
|---|---|
| LiteGraph.js (trong ComfyUI) | Node graph hiệu năng cao, có sẵn slot/widget |
| React Flow | Nhanh nhất để có canvas kéo thả, hệ sinh thái lớn |
| Rete.js | Kiểu node "lập trình" chặt hơn, hợp pipeline có kiểu dữ liệu |

---

## 3. Skill nên dùng / cài

### Có sẵn trong phiên này (dùng được ngay)

| Skill | Dùng để |
|---|---|
| `hyperframes` + `hyperframes-cli` + `hyperframes-registry` | Dựng video bằng HTML → render: trailer, title card, explainer, caption. ~450 block dựng sẵn |
| `media-use` | Lấy/tạo nhạc, SFX, ảnh, voiceover, phụ đề, grade màu cho video HyperFrames |
| `remotion-to-hyperframes` | Chuyển code Remotion/Lottie/Three.js sang HyperFrames, đối chiếu từng khung |
| `slideshow` | Deck thuyết trình có hotspot/ghi chú — dùng cho pitch dự án phim |
| `figma` | Kéo thiết kế/brand vào video |
| `office-*` | Xuất kịch bản/bảng phân cảnh ra Word/Excel/PPT để gửi khách |

Điểm quan trọng: nhóm HyperFrames **không** thay được khâu render cảnh AI (Muse/Wan/Kling), nhưng thay được
toàn bộ phần "đồ hoạ chuyển động": intro phim, tên tập, credit, CTA quảng cáo — đúng chỗ `media.py` đang
dùng `drawtext` khá thô.

### Nên cài thêm

| Skill / nguồn | Dùng để |
|---|---|
| [zysilm/ai-video-producer-skill](https://github.com/zysilm/ai-video-producer-skill) | Skill cho Claude Code: WAN 2.2 (I2V, first-last-frame) + Qwen Image Edit 2511 qua ComfyUI, chạy local GPU. Đúng mẫu để viết skill nội bộ cho repo này |
| [anthropics/skills](https://github.com/anthropics/skills) | Mẫu cấu trúc skill chuẩn (SKILL.md, khi nào load, ví dụ) |

---

## 4. "Xịn nhất" — 3 tầng nâng cấp

### Tầng A — Studio thành "edit bay" (2–3 tuần, không tốn lượt Muse)

1. **Run inspector**: bấm một cảnh → panel phải hiện ảnh vào, prompt, take, điểm QC từng khung, số lần thử,
   lý do retry, chi phí. Dữ liệu đã có (`spec_hash`, `face.json`, `run.log`) — chỉ cần API + UI.
2. **Timeline filmstrip**: dải khung hình đầu/cuối mỗi cảnh, kéo đổi thứ tự, xem waveform thoại.
   `media.py` đã có `timeline` trả về; đưa lên UI là dựng được.
3. **Queue panel**: hàng đợi thật (vị trí, ETA theo tốc độ đo được, tạm dừng từng job, uỷ tiên cảnh đinh).
4. **Command palette (Ctrl+K)** + phím tắt: nhảy cảnh, dựng lại, duyệt nhanh 360 cảnh.
5. **So sánh take cạnh nhau** (2 khung sync) thay vì bấm từng bản.

### Tầng B — pipeline công nghiệp (3–6 tuần)

1. **Lớp provider**: `providers/muse.py`, `providers/kling.py`, `providers/seedance.py`, `providers/wan_local.py`
   cùng một interface (`submit`, `poll`, `download`). Cảnh đinh chọn model đắt, cảnh phụ dùng Muse.
   `client.py` + `errors.classify` đã gần đúng hình dạng này.
2. **QC mở rộng**: nét (Laplacian variance), nháy (đã có), khớp keyframe (SSIM — `spikes/first_frame_test.py`
   đã viết), phụ đề lệch (so mốc thoại), loudness. Gom thành **bảng điểm** thay vì cờ đúng/sai.
3. **Tự chọn bản**: chấm N bản, lấy bản cao điểm; chỉ đẩy người duyệt khi các bản sát nhau.
4. **Shot card JSON** chuẩn (prompt, refs, seed, model, take, điểm) + **xuất OTIO/EDL**.
5. **Cost ledger**: bảng lượt/tiền theo phim, theo cảnh, theo model — để biết cảnh nào đắt vô ích.

### Tầng C — nhà máy tiểu thuyết (1–2 tháng)

1. **Nhập tiểu thuyết theo chương** → chắt lọc beat → scene graph, giữ nguyên thoại gốc khi cần.
2. **Bible xuyên chương**: nhân vật/địa điểm/trang phục tự cập nhật khi đọc chương mới (đã có `identity.py`).
3. **Theo dõi tiến độ theo chương** + "đã dựng tới chương N" + publish schedule (`publish.py` đã có).
4. **Cổng đồng thuận/bản quyền**: mỗi nhân vật thật phải có cờ đồng ý trước khi render (đang là lời dặn
   trong README, nên thành ràng buộc kỹ thuật).

---

## 5. Việc nên làm ngay (thứ tự đề xuất)

| # | Việc | File đụng tới | Vì sao trước |
|---|---|---|---|
| 1 | API `/api/films/<id>/scene/<sid>` trả đủ dữ liệu inspector | `studio.py`, `films.py` | Mở đường cho cả Tầng A |
| 2 | Timeline filmstrip + waveform | `web/films.js`, `films.css`, `media.py` | Cải thiện lớn nhất về cảm giác "pro" |
| 3 | Queue panel | `studio.py` (`Slots`, `Runner`), `web/` | Đang có sẵn trạng thái, chỉ thiếu UI |
| 4 | Bảng điểm QC (thay cờ) | `qc.py`, `likeness.py` | Nền cho auto-pick |
| 5 | Xuất OTIO | `media.py` | Bàn giao cho người dựng thật |

---

## 6. Cần chốt trước khi làm

1. **"confUI" là giao diện nào?** Bạn nói không phải ComfyUI. Gửi link hoặc ảnh chụp là tôi bám đúng gu
   (node graph? canvas vô hạn? hay chỉ là bố cục 3 cột kiểu DaVinci?).
2. **Có GPU local không?** Có thì thêm nhánh Wan 2.2/Hunyuan chạy local (miễn phí lượt, chất lượng cao hơn
   Muse 10 s/720p). Không thì chỉ đi đường API (Kling/Seedance).
3. **Ngân sách API/tháng** — quyết định tỉ lệ cảnh "đinh" dùng model đắt.
> Các script `spikes/` nhắc ở trên đã xoá khỏi repo (2026-12-03); lấy lại bằng `git show a1c97cc:spikes/<tên file>`.
