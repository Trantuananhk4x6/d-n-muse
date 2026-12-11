# Kết quả đo Giai đoạn 0 (2026-12-01)

Đo trên các clip đã render thật trong `output/` (6 phim, 6 nhân vật), chấm mặt bằng faceqc
(SFace, ngưỡng cùng người 0.36). Không đổi code chính. Số liệu gốc: `spikes/out/*.json`.

Chạy lại:

    python spikes/angle_audit.py
    python spikes/first_frame_test.py --limit 60
    python spikes/morph_test.py --limit 18

## 1. Muse có dùng [图1] làm khung đầu thật không? (`first_frame_test.py`, 60 cảnh)

Thước đo: SSIM giữa khung 0 của clip và [图1]. Mốc so sánh: hai khung liền nhau của cùng clip
(trung vị 0.90–0.99) và một ảnh mở đầu của cảnh khác địa điểm (trung vị 0.208).

| Loại [图1] | Số cảnh | SSIM khung 0 ~ [图1] (trung vị) | Mặt khung 0 ~ mặt [图1] | Mặt [图1] ~ ảnh thật | Mặt khung 0 ~ ảnh thật |
|---|---|---|---|---|---|
| Khung bàn giao (nối tiếp) | 54 | 0.976 | 0.898 | 0.156 | 0.180 |
| Keyframe | 6 | 0.244 | 0.615 | 0.424 | 0.268 |

- **Nối tiếp: có.** 40/54 cảnh có SSIM >= 0.88, tức khung 0 chính là khung bàn giao. 13/54 cảnh
  dưới 0.5: Muse không bắt đầu từ ảnh đó.
- **Mặt sai đã nằm sẵn trong ảnh đưa vào.** Khung bàn giao chỉ giống ảnh thật 0.156, và khung 0
  chép lại đúng khuôn mặt đó (0.898). Nối tiếp truyền mặt sai từ cảnh trước sang cảnh sau.
- **Keyframe: chưa kết luận được, mẫu chỉ 6 cảnh.** 4/6 cảnh có SSIM 0.17–0.29 (khung đầu không
  trùng keyframe), 1 cảnh 0.57, 1 cảnh 0.97. Ở cảnh mới nhất (1201e7d741 t02-sd78d76) bố cục khác
  keyframe (SSIM 0.285) nhưng khuôn mặt vẫn theo keyframe (0.875); keyframe ~ ảnh thật 0.414,
  khung 0 ~ ảnh thật 0.373. Cần thêm cảnh có keyframe để đo lại.

Giới hạn của phép đo: SSIM ép hai ảnh về cùng khung vuông 480 px, nên khác tỉ lệ khung cũng làm
điểm thấp. Loại [图1] được suy từ file còn trên đĩa (keyframe hoặc `frames/<cảnh trước>.jpg` cũ hơn
clip), không phải từ nhật ký lúc render.

## 2. Đầu clip nối tiếp có biến dạng mặt không? (`morph_test.py`, 18 clip nối tiếp + 6 clip keyframe)

Đo 36 khung đầu (1,5 giây): độ chênh giữa hai khung liên tiếp (YDIF) và điểm mặt từng khung.

- **Không thấy đỉnh nhiễu cố định ở đầu clip.** 6/18 clip nối tiếp có khung chênh gấp 3 lần mức
  ổn định, nhưng các khung đó nằm rải ở vị trí 1–32, không dồn vào vài khung đầu. Độ chênh khung 1
  (trung vị 2.9) còn thấp hơn mức ổn định của clip (5.6).
- **Khung đầu bị lặp ở số ít clip.** 3/24 clip có khung 1 gần như đứng yên (YDIF 0.11–0.16) rồi
  mới chuyển động. Đây là thứ `PICKUP_FRAMES = 2` đang bỏ đi.
- **Mặt trôi dần, không phải giật ở đầu.** Điểm mặt so với mặt trong [图1] rơi từ 0.854 (khung 0)
  xuống 0.354 (khung 36) ở clip nối tiếp. So với ảnh thật thì thấp suốt: 0.183 ở khung 0, 0.161 khi
  ổn định. Tức trong 1,5 giây đầu Muse đã vẽ lại khuôn mặt, và không vẽ về phía người thật.
- Cột "mặt xấu đến khung" trong kết quả không đáng tin: mọi điểm đều quanh 0.15 nên chênh 0.10 chỉ
  là nhiễu.

Hệ quả cho Giai đoạn 1 mục 3: cắt thêm khung đầu không chữa được mặt trôi. Phát hiện tự động chỉ
nên nhắm khung lặp ở đầu (YDIF gần 0), giới hạn trên vài khung.

## 3. Ảnh góc Muse vẽ có đạt không? (`angle_audit.py`, 44 ảnh góc)

- 40 ảnh chấm được: thấp nhất 0.117, cao nhất 0.814. 3 ảnh dưới 0.36 (đều là "ngang trái":
  0.117, 0.150, 0.332), 2 ảnh dưới 0.28. 4 ảnh không thấy mặt (nhân vật "Méo" không phải mặt người).
- 15 ảnh góc đang được gửi làm ảnh mẫu: **0 ảnh dưới 0.36**.
- Ba ảnh dưới ngưỡng đang lưu điểm trống (chưa chấm) nên về nguyên tắc vẫn lọt qua bộ lọc hiện
  tại; chúng chưa được gửi chỉ vì đứng cuối thứ tự ưu tiên.

Hệ quả cho Giai đoạn 2 mục 1: nâng ngưỡng ảnh góc từ 0.28 lên 0.36 không đổi gì trên dữ liệu hôm
nay. Nên chặn thêm ảnh góc chưa có điểm.

## Kết luận

1. Ảnh mẫu nhân vật không phải nguồn sai mặt.
2. Nguồn chính là nối tiếp: khung bàn giao mang mặt sai (0.156) và Muse dùng nó làm khung đầu thật.
3. Ngay cả khi [图1] đúng mặt, Muse vẫn vẽ lại khuôn mặt trong 1,5 giây đầu. Prompt không sửa
   được việc này; cần Giai đoạn 3 (đưa mặt thật vào bằng xử lý ảnh) hoặc Giai đoạn 4.
4. Chỗ nối: không đo được nhiễu do Muse tạo ở đầu clip; nhiễu/nhoè còn lại đến từ khâu ghép
   (hoà trộn khung, nén nhiều lần), đúng phạm vi Giai đoạn 1.

## Chưa đo

- Độ chênh khung quanh từng điểm nối trong bản ghép cuối (phần nghiệm thu của Giai đoạn 1).
- Số lần nén có mất dữ liệu trong một lần ghép hiện tại.
- Keyframe với mẫu đủ lớn (hiện chỉ 6 cảnh).

> Các script `spikes/` nhắc ở trên đã xoá khỏi repo (2026-12-03); lấy lại bằng `git show a1c97cc:spikes/<tên file>`.
