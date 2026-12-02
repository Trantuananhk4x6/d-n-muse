# Muse Factory — render video Muse AI hàng loạt

Dùng **tài khoản Muse (muse.ai, của Meta)** của anh để sản xuất video 10 giây hàng loạt từ file CSV:
gửi job → theo dõi → tải về → kiểm tra file → thử lại khi lỗi → nối các cảnh thành video hoàn chỉnh
→ xuất báo cáo. Bị tắt máy, mất mạng hay Ctrl+C giữa chừng thì chạy lại đúng lệnh cũ là làm tiếp.
Video đã xong sẽ không bị render lại, nên không tốn thêm lượt.

```
jobs/*.csv ──► mf run ──► muse2api (Docker, Chromium đăng nhập Muse) ──► muse.ai
                 │                                                       │
                 └── output/<lô>/clips/*.mp4 ◄───── tải + ffprobe ◄──────┘
                     output/<lô>/final/<nhóm>.mp4   (nối clip, chuẩn -14 LUFS)
                     output/<lô>/report.csv, run.log
```

| Phần | Là gì |
|---|---|
| `backend/muse2api/` | [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api) (MIT): biến web muse.ai thành API, có pool nhiều tài khoản. `start.bat` tự tải về. |
| `backend/compose.yml` | Cấu hình Docker riêng cho máy này: chỉ mở `127.0.0.1` (bản gốc mở ra mạng LAN), có giới hạn RAM. |
| `factory/` | **Muse Factory + Muse Studio**: phần chạy hàng loạt và giao diện web tự viết, chỉ dùng thư viện chuẩn Python, có 21 test. |

## Muse Studio — giao diện web

Chạy `start.bat` (hoặc `studio.bat` nếu server đã chạy), Studio sẽ mở ở http://127.0.0.1:18620. Các màn:

| Màn | Dùng để |
|---|---|
| Tạo video | Gõ mô tả, chọn khung Dọc/Ngang/Vuông, 5-10s, 1-4 bản, kèm ảnh. Bấm Tạo video (hoặc Ctrl+Enter). |
| Hàng loạt | Kéo file CSV vào là chạy. Xem tiến độ từng lô, tạm dừng, chạy tiếp, thử lại video lỗi, nối video theo nhóm. |
| Xưởng phim / Nhân vật | Làm phim nhiều tập có nhân vật cố định (xem mục dưới). |
| Kho mẫu | Bộ video mẫu theo chủ đề; tái tạo video mẫu/thô thành video thật (xem mục dưới). |
| Thư viện | Xem mọi video đã xong, lọc theo lô, rê chuột để xem trước, tải về. |
| Tài khoản | Tình trạng từng tài khoản Muse, % lượt tuần đã dùng, ngày làm mới. Thêm tài khoản bằng cách dán cookie. |

Tắt Studio giữa chừng cũng không sao: mở lại thì nó tự theo dõi tiếp các video đang dựng.

## Xưởng phim AI — phim dài từ 1 phút tới vài giờ

Muse chỉ dựng được **10 giây cho mỗi lần**. Xưởng phim chia phim thành nhiều cảnh 10 giây, dựng từng cảnh rồi tự ghép lại:

```
Nhân vật (ảnh mặt) ─► Muse vẽ "ảnh chuẩn" ─┐
Ý tưởng + độ dài ──► Muse viết kịch bản ───┼─► mỗi cảnh = 1 clip 10s (mặt + lời thoại)
                                           │      │ liền mạch: khung cuối cảnh trước = khung mở cảnh sau
                                           └──────┴─► nối thành tap01.mp4, tap02.mp4… ─► tron-bo.mp4
```

1. **Nhân vật**: tải 1-4 ảnh gương mặt. Muse vẽ một ảnh chân dung chuẩn (nền trắng, nhìn thẳng), ảnh này được gắn vào
   mọi cảnh có nhân vật để giữ đúng gương mặt. Chỉ dùng mặt của anh, hoặc của người đã đồng ý.
2. **Phim mới**: đặt tên, ý tưởng, phong cách, độ dài (1 phút → 1 tiếng, hoặc tự chọn tối đa 60 tập × 30 cảnh), chọn diễn viên.
   Muse viết kịch bản từng tập: cảnh quay, ai xuất hiện, ai nói gì. Sửa cảnh nào cũng được.
3. **Dựng phim**: mỗi cảnh là 1 clip, rồi tự nối thành từng tập và **trọn bộ 1 file**. Sửa một cảnh rồi dựng lại thì
   chỉ cảnh đó render lại. Nhiều phim có thể dựng song song.

| Độ dài | Số cảnh | Thời gian dựng với 1 tài khoản (khoảng) |
|---|---|---|
| 1 phút | 6 | 12 phút |
| 10 phút | 60 | 2 giờ |
| 1 tiếng | 360 | 12 giờ |

Giới hạn thật là **lượt của Muse**: gói Free đủ khoảng 35 cảnh mỗi tuần cho mỗi tài khoản. Phim dài hơn vẫn chạy:
hết lượt thì Factory tự nghỉ rồi chạy tiếp khi có lượt mới. Muốn nhanh hơn thì nâng gói hoặc thêm tài khoản của anh.
Khi đăng lên TikTok/Facebook/YouTube, nhớ bật nhãn "nội dung do AI tạo".

## Quy trình xưởng phim chuyên nghiệp (bản nâng cấp)

Làm theo cách các xưởng phim AI ngắn đang dùng:

| Bước | Studio làm gì |
|---|---|
| **Nhân vật** | Từ 1-8 ảnh, Muse vẽ **4 góc chuẩn** (chính diện, nghiêng trái, nghiêng phải, toàn thân). Mỗi cảnh gắn ảnh góc phù hợp để giữ mặt. Thêm/xoá ảnh bất kỳ lúc nào. |
| **Khoá giọng** | Tải giọng mẫu 5-20 giây, hoặc bấm "Dùng giọng này" ở một cảnh đã dựng. Mọi câu thoại của nhân vật đó sẽ kèm giọng mẫu (`[音频1]`) và mô tả giọng. |
| **Biên kịch** | Muse lập **dàn ý cả phim** (logline, vai, cú giật / cú lật / kết treo từng tập), rồi viết từng tập theo công thức: 3 giây đầu phải giật, khoảng 10 giây một nhịp mới, cuối tập để treo, thoại ≤ 18 từ, xen kẽ cỡ cảnh, giữ trục 180°. Có 9 thể loại (Tổng tài, Xuyên không, Báo thù…). |
| **Kịch bản của bạn** | Dán kịch bản sẵn có (chia "Tập 1", "Tập 2"…). Studio chia cảnh và **giữ nguyên thoại**, chỉ thêm góc máy và ánh sáng. "Viết lại tập" kèm ghi chú ("kịch tính hơn", "thêm cảnh ghen"). |
| **Phân cảnh trước** | "Vẽ phân cảnh": Muse vẽ ảnh khung mở đầu cho từng cảnh (rẻ hơn video rất nhiều). Duyệt xong mới dựng, video bắt đầu đúng khung đó. |
| **Nhiều bản** | "Thêm bản" dựng thêm phiên bản cho một cảnh, bấm chọn bản đẹp nhất. Tập phim tự ghép lại với bản đã chọn. |
| **Sửa từng cảnh** | Sửa cảnh đã dựng sẽ **không** tự dựng lại (tránh tốn lượt). Cảnh hiện nhãn "Đã sửa", bấm "Dựng lại" khi muốn. |
| **Mượt, không khựng** | Giữ nguyên 24 hình/giây của Muse (trước đây đổi sang 30 hình/giây gây giật), tự cắt khung đứng hình và đoạn chậm dần ở đầu và cuối clip, nối cảnh kiểu "Thông minh" (xem mục "Giống mặt và nối cảnh liền mạch"). |
| **Hậu kỳ** | Phụ đề tự sinh từ thoại (in lên video hoặc file SRT), tên tập ở đầu video, nhạc nền tự nhỏ đi khi có thoại, chuẩn âm -14 LUFS, xuất 1080p. Đổi cài đặt rồi bấm "Xuất lại", không phải dựng lại cảnh. |

## Video quảng cáo

Xưởng phim → Phim mới → **Quảng cáo**. Nhập sản phẩm (kèm 1-4 ảnh sản phẩm), khách hàng, lợi ích, ưu đãi, CTA; chọn giọng
điệu, cấu trúc (Vấn đề–Giải pháp, AIDA, Trước–Sau, Kể chuyện cảm xúc, Người thật review, Trình diễn), độ dài 15-60 giây và
số phiên bản hook (để chạy A/B).

Mỗi phiên bản đi đúng nhịp: **Hook** 3 giây đầu → **Insight** (sự thật thầm kín, chạm cảm xúc, trước khi nói sản phẩm) →
vấn đề → **sản phẩm là lời giải** → chứng minh bằng hình ảnh → lợi ích thành cảm xúc → **CTA** rõ ràng. Các luật cũng được tuân
thủ: không "tốt nhất/số 1", không hứa chữa bệnh. Ảnh sản phẩm được khoá vào mọi cảnh có sản phẩm để giữ đúng hình dáng, màu,
nhãn. Cuối video có thẻ CTA, và mỗi phiên bản có "Gói đăng": ảnh bìa, tiêu đề, mô tả, hashtag.

## Máy quay chuyên nghiệp

Mỗi cảnh có cỡ cảnh (toàn, trung, cận, đặc tả, qua vai, POV, insert, từ trên xuống, flycam), ống kính (24/35/50/85/100/135mm),
chuyển động máy (dolly, steadicam, tracking, cẩu, rack focus, dolly zoom, whip pan) kèm **lý do di chuyển**, nguồn sáng, và
**một tông màu chung cho cả phim**. Biên kịch tuân theo tiến trình cỡ cảnh: thiết lập → tương tác → cảm xúc. Máy chỉ di chuyển
khi có lý do, ánh sáng có nguồn thật, có tiền cảnh tạo chiều sâu. Cảnh chỉ nối tiếp khung cuối của cảnh trước khi **cùng bối
cảnh**; chuyển sang nơi mới thì bắt đầu từ ảnh bối cảnh, nhờ vậy các cảnh khác nơi dựng được song song.

## Tốc độ và chống quá giờ

- **Dựng song song**: mỗi tài khoản Muse dựng `MUSE2API_JOBS_PER_ACCOUNT` video cùng lúc (mặc định 2; bản gốc muse2api
  chỉ cho 1). Số job Studio gửi = số tài khoản khoẻ × số đó. Đặt `MUSE2API_CONCURRENCY` = tài khoản × số đó, rồi chạy lại
  `start.bat`. Nếu Muse báo bận, quá giờ hoặc tài khoản bị đăng xuất thì hạ về 1.
- Khi cần viết kịch bản hay vẽ ảnh, Studio tạm giữ video mới cho đến khi tài khoản rảnh, để Muse trả lời ngay.
- muse2api vốn chỉ cho Muse 40 giây để bắt đầu trả lời. `backend/compose.yml` nâng lên 120 giây (`MUSE2API_FIRST_TOKEN_SECONDS`).
- Muse quá tải thì Studio tự thử lại sau 15 giây rồi 45 giây.
- Clip đen, đứng hình hoặc quá ngắn bị tự loại và dựng lại.
- **Cách tăng tốc bền nhất: thêm tài khoản Muse.** Mỗi tài khoản thêm là thêm `MUSE2API_JOBS_PER_ACCOUNT` luồng dựng.

## Đồng nhất mặt, quần áo, bối cảnh — "Bộ nhận diện"

Muse dựng mỗi cảnh độc lập. Nếu không khoá lại, nhân vật Muse tự nghĩ ra sẽ đổi mặt mỗi cảnh, quần áo thay đổi lung tung,
và cùng một căn phòng nhưng mỗi lần bày một kiểu. Bộ nhận diện giải quyết việc đó:

- **Nhân vật:** mỗi người có 1 mô tả cố định (tuổi, mặt, tóc, dáng, **trang phục mặc định**) và 1 ảnh. Nhân vật của bạn
  dùng ảnh thật (chọn ở "Vai do"); nhân vật Muse tự nghĩ ra thì Muse vẽ chân dung.
- **Bối cảnh:** mỗi nơi có 1 mô tả cố định và 1 ảnh toàn cảnh. Các cách gọi khác nhau ("Cửa phòng trọ", "Bếp phòng trọ")
  được gộp vào một nơi.
- Mọi cảnh có nhân vật hay bối cảnh đó đều gắn kèm ảnh và mô tả này.
- Phim mới: bộ nhận diện có sẵn khi Muse lập dàn ý. Phim cũ hoặc kịch bản dán vào: bấm **"Lập bộ nhận diện"**.
- Vẽ xong, các cảnh chưa dựng tự dùng prompt mới. Cảnh đã dựng hiện "Đã sửa", bấm **"Dựng lại cảnh đã sửa"** nếu muốn làm lại.

## Cùng một người, cùng một giọng — không nhầm thoại
- **Khoá giọng tự động**: mỗi nhân vật chưa có giọng mẫu sẽ có một "cảnh mở giọng" (câu thoại đầu tiên, ưu tiên
  cảnh nói một mình) được dựng trước. Studio tách giọng trong cảnh đó làm giọng mẫu của phim; mọi câu thoại sau của
  nhân vật chờ cảnh này xong rồi mới dựng, kèm giọng mẫu. Khi ghép tập, cao độ giọng từng câu được kéo về đúng giọng
  mẫu (Muse hay bỏ qua giọng mẫu, nên bước chỉnh sau cùng này mới là bước giữ giọng chắc chắn).
- Giọng bạn tải lên cho nhân vật luôn được ưu tiên và không bao giờ bị ghi đè.
- **Không nhầm thoại**: câu thoại ghi rõ người nói và vị trí (bên trái/phải khung), "một giọng duy nhất"; người
  nghe quay nghiêng hoặc quay lưng về máy (kiểu qua vai) nên Muse không cho họ nhép miệng câu của người khác.

## Giống mặt và nối cảnh liền mạch

**Giữ đúng mặt nhân vật**
- **Khoá mặt bằng khung mở đầu** (bật sẵn): bấm "Dựng phim" thì Studio vẽ trước một ảnh tĩnh cho mỗi cảnh có người mở
  đầu một cú máy mới, chấm xem có đúng mặt không, lệch thì vẽ lại (tối đa 3 lần). Video bắt đầu từ ảnh đó nên giữ mặt tốt
  hơn hẳn: phim có khung mở đầu đạt điểm giống mặt 0.43–0.59, phim không có chỉ 0.04–0.26. Cảnh đã dựng xong không bị
  vẽ lại; "Dựng lại" một cảnh cũng tự vẽ khung trước.
- Câu lệnh gửi Muse theo cách viết của Seedance/Veo: nói rõ ai ứng với ảnh nào ngay đầu câu lệnh; có ảnh thì không tả
  mặt bằng chữ nữa (chỉ tả quần áo); nhiều người trong một cảnh thì dặn "không trộn mặt".
- Nhân vật có ảnh thật thì người viết kịch bản không được tả mặt, tuổi, tóc, kính: trước đây nó tự bịa "đeo kính, 35 tuổi"
  cho người trong ảnh không đeo kính, và Muse vẽ theo chữ nên ra người khác. Mỗi cảnh tối đa 2 người rõ mặt; cảnh thoại
  dùng trung cận hoặc cận để mặt đủ lớn, ít bị méo.
- **Mọi ảnh thật** bạn tải lên luôn được gửi trước để khoá mặt; ảnh góc do Muse vẽ chỉ bù vào chỗ còn trống (chọn góc hợp
  với cảnh). Mỗi nhân vật tối đa 3 ảnh mẫu trong một cảnh. Ảnh đại diện nhân vật cũng là ảnh thật của bạn.
- Ảnh góc được vẽ lại theo lệnh "chụp lại chính người này": giữ khung mặt, mắt, mũi, môi, nốt ruồi, màu da, không làm đẹp.
  Góc nào vẫn không giống thì xoá góc đó, hoặc bấm vẽ lại.
- Các cảnh nối tiếp nhau dễ "trôi" mặt dần. Vì vậy cứ sau 4 cảnh nối liền, Studio cho cảnh tiếp theo bắt đầu lại từ ảnh thật
  để mặt về đúng.

**Nối cảnh không giật**
- Chuyển cảnh mặc định là **"Thông minh"**, êm để không chóng mặt: cảnh quay tiếp thì nối liền như một lần quay (0,25 giây);
  cùng nơi nhưng đổi góc thì hoà tan 0,6 giây; sang nơi mới hoà tan 1 giây. Không có cú cắt chớp.
- Mỗi cảnh luôn ở trên màn hình ít nhất 3 giây; phần cắt bỏ đầu/cuối không quá 20% độ dài cảnh. Trước một lần chuyển cảnh,
  nhịp cuối của cảnh (câu thoại, ánh nhìn) được giữ nguyên.
- Quảng cáo: khung cuối được giữ thêm 2 giây dưới thẻ kêu gọi (CTA) để người xem kịp đọc.
- Muse hay cho máy chậm dần ở đầu và cuối mỗi clip. Studio tự cắt bỏ đoạn đó để chỗ nối không bị khựng.
- Màu được chỉnh cho khớp nhau giữa các cảnh cùng một nơi.
- Biên kịch viết theo luật dựng phim: đổi góc rõ ràng hoặc quay tiếp đúng góc cũ, giữ hướng nhìn, cảnh sau tiếp đúng động tác
  cảnh trước, cảnh thoại quay gần để mặt to.

**Câu chuyện liền mạch, người thật**
- Cảnh sau xảy ra *vì* cảnh trước ("vì vậy… / nhưng…"), mỗi cảnh có mục đích và kết bằng một móc sang cảnh sau. Mỗi cảnh
  ghi rõ cách nối (tiếp động tác, nhìn theo ánh mắt, phản ứng, cắt khớp, đổi thời gian/nơi có dấu hiệu, song song).
- Mỗi cảnh là một hành động nhỏ làm trọn trong khoảng 10 giây, thoại tối đa 18 từ, nên không bị cắt khi chưa xong. Trước
  một lần cắt, Studio giữ nguyên nhịp cuối của cảnh.
- Muse được dặn đúng giải phẫu (2 tay, 5 ngón, không dính người), quần áo vải thật có nếp nhăn, đường may. Biên kịch tránh
  cảnh đông người, ôm nhau rối tay vì AI dễ vẽ thừa tay chân.

**Chấm điểm giống mặt tự động**
- Container `muse-faceqc` (chạy cùng `start.bat`, chỉ dùng CPU, model nhận diện mặt OpenCV YuNet + SFace) so mặt trong mỗi clip
  với ảnh thật của nhân vật. Điểm từ 0 đến 1; từ 0,36 trở lên gần như chắc chắn cùng một người.
- Clip có mặt lệch rõ (điểm dưới 0,18) được tự dựng lại **một lần**. Lần sau giữ luôn để không tốn lượt Muse vô ích.
  Điểm của mỗi clip được lưu cạnh clip (`<cảnh>.face.json`).
- Đo trên clip thật: Muse thường cho điểm 0,15–0,45, tức giữ mặt chưa tốt. Hãy viết mô tả ngoại hình **khớp với ảnh thật**
  (ảnh không đeo kính thì đừng ghi "đeo kính"), vì mô tả mâu thuẫn với ảnh sẽ kéo mặt lệch đi.

**Mẹo để mặt giống nhất**
- Tải 3-5 ảnh rõ mặt: chính diện, nghiêng 3/4, toàn thân, đủ sáng, không đeo kính râm.
- Cảnh quan trọng nên để mặt to (cận, trung cận). Cảnh toàn thì mặt nhỏ, AI dễ vẽ sai.
- Phim đã dựng trước đây: bấm **"Dựng lại cảnh đã sửa"** để các cảnh dùng cách khoá mặt mới.

## Làm theo cảnh mẫu và tự dựng

- Tải vài đoạn video mẫu vào **Kho mẫu**, rồi khi tạo phim chọn bộ mẫu đó và bật **"Làm theo từng cảnh mẫu"**: cảnh 1 quay
  giống đoạn mẫu 1, cảnh 2 giống đoạn 2… (góc máy, cỡ cảnh, chuyển động máy, nhịp, thời lượng). Người trong phim vẫn là nhân
  vật của bạn, nội dung theo kịch bản; mặt người, chữ, logo trong mẫu không bị sao chép. Hết mẫu thì quay vòng lại từ đầu.
- Không bật ô đó thì bộ mẫu chỉ dạy ánh sáng, màu, nhịp chung.
- **"Tự dựng video ngay khi viết xong kịch bản"** (bật sẵn): viết xong là Studio tự gửi Muse dựng, không cần bấm Dựng.

## Độ dài phim và chia tập

Chọn độ dài (1 phút → 2 giờ, hoặc nhập số phút). Chia tập có 3 cách: **Muse tự chia** theo nhịp truyện (mặc định),
**~1/2/3/5 phút mỗi tập**, hoặc **Tự nhập** số tập × số cảnh. Ô ước tính cho biết tổng cảnh, thời lượng, số lượt Muse,
số tuần với gói Free, giờ máy chạy, dung lượng ổ. Tối đa 60 tập × 30 cảnh (khoảng 5 giờ).

Phim dài được xử lý theo từng đợt: dàn ý lập theo đợt 12 tập, mỗi tập viết theo đợt 12 cảnh, và Muse viết thiếu thì Studio
tự hỏi thêm. Muse quá tải thì Studio tự thử lại. Bị ngắt giữa chừng thì bấm **"Viết tiếp"**. Tắt máy rồi mở lại, các phim
đang dựng tự chạy tiếp (trừ phim bạn bấm Tạm dừng).

**Với 1 tài khoản Muse:** tránh cùng lúc vừa viết kịch bản, vừa vẽ, vừa dựng video. Muse xử lý tuần tự trên một tài khoản,
nên việc viết dễ bị quá giờ. Thêm tài khoản thì các việc này chạy song song được.

## Kho mẫu — học từ video mẫu, biến video thô thành video thật

Cách làm giống các tool phim AI (ManiaAI…): cắt video mẫu thành từng đoạn 10 giây, rồi cho Muse **tái tạo từng đoạn**
với nhân vật hoặc sản phẩm của mình, sau đó ghép lại.

1. **Kho mẫu → Tạo bộ mẫu** theo chủ đề (Tổng tài, Xuyên không, Video thô…), rồi kéo video vào (tối đa 2 GB mỗi file).
   Studio tự đo thời lượng, số cú máy, nhịp dựng, và chia thành các đoạn ≤ 10 giây, ưu tiên cắt đúng điểm chuyển cảnh.
   Ghi thêm mô tả phong cách cho bộ mẫu (ánh sáng, màu, kiểu thoại).
2. **Tái tạo** một video: chọn nhân vật để thay mặt, ghi "muốn đổi gì", chọn giữ lời thoại gốc hay không, liền mạch hay không.
   Mỗi đoạn được gửi kèm làm `[视频1]` với các khoá: giữ bố cục, góc máy, nhịp; khoá gương mặt; không chép chữ, logo.
   Xong thì tự ghép thành `ban-moi.mp4` dài đúng như video gốc. Video thô tự quay (điện thoại, dựng nháp) cũng làm y như vậy.
3. **Phim theo bộ mẫu**: khi tạo phim mới, chọn "Học theo bộ mẫu". Mỗi cảnh sẽ mang theo một đoạn mẫu làm tham chiếu phong cách,
   cộng thêm mô tả và nhịp dựng đã học.
4. **Hàng loạt → Dán prompt**: dán danh sách prompt (mỗi dòng một video, ví dụ 200 dòng do ChatGPT viết) là chạy luôn.

Chỉ dùng video mẫu bạn có quyền sử dụng: video của mình, video đã mua bản quyền, hoặc mẫu được phép dùng.

## Nhạc nền bằng nhạc cụ thật
- Mục **Nhạc & Giọng**: bấm "Tải bộ nhạc cụ thật" một lần (~160 MB tải về, giữ lại ~25 MB). Từ đó AI soạn nhạc
  và chơi bằng tiếng thu âm thật: piano, dàn violin và cello, dây gảy (pizzicato), đàn hạc, chuông, **đàn tranh**,
  trống, hi-hat, vỗ tay, shaker, tom, chũm chọe, timpani. Bản quyền CC0 (Versilian Studios VCSL và VSCO 2 CE):
  dùng thương mại thoải mái, không cần ghi nguồn.
- Phong cách mới: **Dân tộc Việt (đàn tranh)** và **Piano mộc, sâu lắng**; "Điện ảnh" có thêm đàn hạc và timpani,
  "Vui tươi" dùng dây gảy và chuông. Chưa tải bộ nhạc cụ thì vẫn tạo được nhạc bằng tiếng tổng hợp như trước.
- Sáng tác như nhạc sĩ: giai điệu theo câu 4 ô nhịp (câu hỏi, lặp lại, câu đáp, ngân kết), nốt mạnh rơi đúng
  hợp âm, điệp khúc lặp đúng một giai điệu để dễ nhớ; hợp âm chuyển mượt (mỗi bè đi ít nhất); trống có nhấn phách,
  snare lót và dồn trống cuối câu; mọi nhạc cụ chung một tiếng vang phòng; sáo dẫn giai điệu dòng dân tộc,
  kèn horn cho dòng điện ảnh.

## Cài một lần

1. **Bật Docker Desktop**, rồi chạy `start.bat`. Lần đầu build mất khoảng 5-10 phút. Script tự tạo `.env` với key ngẫu nhiên rồi mở Muse Studio.
   Máy không có Docker (vd. Windows cũ): chạy `start-native.bat`. Script dùng Python + Chrome có sẵn, cài thư viện vào
   `backend\.venv` và vẫn lưu tài khoản ở `backend\data`. Riêng mốc 120 giây chờ Muse trả lời chat thì chỉ bản Docker có.
2. **Cài extension lấy đăng nhập**: mở `chrome://extensions` → bật *Developer mode* → *Load unpacked* →
   chọn thư mục `backend\muse2api\extension`.
3. **Nhập tài khoản Muse**: trong Chrome, mở https://muse.ai và đăng nhập bằng email + mật khẩu tới khi
   thấy khung chat. Bấm icon extension, điền `BASE URL = http://127.0.0.1:18610` và API Key (bắt đầu bằng `m2a_`),
   rồi bấm *读取并导入* (Đọc và nhập). Muốn thêm tài khoản thì đăng nhập tài khoản đó trong một Chrome profile khác và làm lại.
   Mật khẩu **không** lưu ở đâu cả, server chỉ giữ cookie đăng nhập (khoảng 48 giờ, tự gia hạn).
4. Kiểm tra: `mf doctor` → phải thấy `=> Sẵn sàng chạy.`

> Trước khi chạy hàng loạt, anh hãy vào muse.ai bằng tay tạo thử 1 video, để chắc tài khoản đã xong bước xác minh tuổi
> và khu vực của anh được dùng video.

## Chạy hàng ngày

```bat
mf run jobs\example.csv --dry-run     :: chỉ kiểm tra CSV, không tốn lượt
mf run jobs\example.csv --join        :: chạy + nối clip theo nhóm
mf status                             :: tiến độ các lô
mf status example                     :: kèm lý do từng job lỗi
mf run jobs\example.csv --retry-failed  :: sửa prompt xong cho job lỗi chạy lại
mf join example                       :: chỉ nối lại (sau khi thay clip)
```

### File CSV

Mở bằng Excel, lưu kiểu **CSV UTF-8**. Dấu `,` hay `;` đều được.

| Cột | Bắt buộc | Ý nghĩa |
|---|---|---|
| `prompt` | ✔ | Mô tả cảnh. Câu thoại để trong ngoặc kép thì nhân vật sẽ **nói** câu đó. Có thể chèn `{tên_cột}`. |
| `id` | | Mã duy nhất, dùng làm tên file. Bỏ trống thì tự đánh `row0001`… |
| `aspect` | | `9:16` (TikTok/Reels) · `16:9` · `1:1` |
| `duration` | | 1-10 giây |
| `images` | | Ảnh tham chiếu: đường dẫn (tính từ thư mục CSV) hoặc URL, nhiều ảnh thì ngăn bằng `\|`. Ảnh đầu là khung mở. |
| `group`, `order` | | Clip cùng `group` được nối theo `order` thành `final/<group>.mp4` |
| `extra` | | Chỉ dẫn thêm cuối prompt |
| *cột khác* | | Biến cho `{…}`, ví dụ `san_pham`, `mau`, `gia`. Một prompt mẫu cho ra 100 biến thể. |

Chỉnh prompt của một dòng rồi chạy lại thì **chỉ dòng đó** được render lại. Đổi `group`/`order` thì không phải render lại.

## Cách nó xử lý lỗi

| Muse/server báo | Factory làm gì |
|---|---|
| Bận, quá thời gian, mạng chập chờn | Thử lại sau 60s → 120s → 240s, tối đa `max_attempts` lần |
| Hết lượt tuần / giới hạn video 24 giờ | Tạm nghỉ cả lô `quota_wait` giây rồi chạy tiếp, **không** tính vào số lần thử |
| Muse từ chối, ảnh hỏng, file sai định dạng | Bỏ job đó (ghi lý do vào report), các job khác chạy tiếp |
| Hết tài khoản dùng được, sai key, bị đăng xuất | **Dừng cả lô** để không lãng phí. Sửa xong chạy lại lệnh cũ là làm tiếp |
| Server khởi động lại, mất task | Gửi lại, không tính lần thử |
| File tải về hỏng hoặc quá ngắn | Xoá file và render lại |

## Chạy nhanh hơn ("công nghiệp")

- **Thông lượng ≈ số tài khoản**. Mỗi video mất khoảng 1-2,5 phút, nên 1 tài khoản cho khoảng 25-40 video/giờ, nhưng Muse còn
  giới hạn **số video trong 24 giờ** và **lượt tuần** cho mỗi tài khoản (gói Free: mỗi video khoảng 2-3% lượt tuần).
  Muốn nhiều hơn thì nâng gói Power/Maximum hoặc thêm tài khoản **của anh** vào pool.
- Thêm tài khoản thì tăng cả `MUSE2API_CONCURRENCY` trong `.env` (rồi chạy lại `start.bat`) lẫn `max_inflight`
  trong `config.toml`, để hai số bằng nhau. Mỗi tab Chromium tốn khoảng 500 MB RAM.
- Có thể chạy nhiều lô song song trong 2 cửa sổ, vì server tự chia tài khoản. Tổng `max_inflight` không nên vượt
  `MUSE2API_CONCURRENCY`.
- Nếu Muse đổi giao diện làm job lỗi hàng loạt, chạy `update-backend.bat` để lấy bản muse2api mới. Repo gốc được cập nhật gần như hằng ngày.

## Lưu ý

- muse2api và Muse Factory **không phải của Meta**. Chúng điều khiển web muse.ai như người dùng bấm tay. Tự động hoá có thể
  trái điều khoản Muse, và tài khoản có thể bị kiểm tra bảo mật. Chỉ dùng tài khoản của chính anh, đừng đẩy số job quá tay.
- Gói Free không bảo đảm quyền dùng thương mại. Bán hàng thì xem lại điều khoản gói đang dùng, và gắn nhãn
  "nội dung AI" khi đăng TikTok/Facebook.
- Phương án trả phí ổn định hơn: [useapi.net Muse API](https://useapi.net/docs/api-muse-v1), giá 15 USD/tháng, nhập email + mật khẩu,
  có webhook. Nếu cần, có thể viết thêm backend cho Factory dùng API này.
- Trang admin chỉ mở trên `127.0.0.1`. Đừng đổi sang `0.0.0.0`, vì link `/v1/media/...` không cần key.

## Cho dev

```bat
set PYTHONPATH=factory;factory\tests
python -m unittest discover -s factory\tests -v
```
Cấu trúc code, quy ước và cách tiết kiệm token khi nhờ Claude sửa: xem `CLAUDE.md`.
