# AutoCreateVideo

Dashboard tự động: **sản phẩm → kịch bản (VideoScript) → ảnh (Muse, nhiều lượt) → video (Muse)**.

## Chạy

1. Chạy VideoScript: `cd ..\VideoScript && node server.js` (mặc định http://localhost:3000).
2. Đăng nhập các tài khoản Muse trong MuseAI-API (popup "Quản lý tài khoản"). Tool đọc trực tiếp
   `..\MuseAI-API\.muse-web\accounts\` nên không cần bật MuseAI-API web khi chạy.
3. Chạy `run.bat` rồi mở http://127.0.0.1:8790 (dùng Python trong `..\MuseAI-API\.venv`).

## Quy trình mỗi sản phẩm

1. Chọn sản phẩm trực tiếp hoặc ngẫu nhiên N sản phẩm (tạo sản phẩm / tải ảnh ngay trên dashboard,
   hoặc chép thư mục ảnh vào `products/<mã_sản_phẩm>/` — tool tự nhận).
2. Gửi ảnh sản phẩm (ảnh ★ chính trước) + tham số sang VideoScript `/api/generate-job` → N kịch bản.
   Lưu `output/<task>/<sp>/scripts.json`.
3. Mỗi kịch bản là một việc trong hàng đợi Muse, chạy trong **một đoạn chat Muse mới**:
   - Lượt 1: gửi ảnh sản phẩm + `master_image_prompt_gpt` (số cảnh + ảnh 1B, mặc định 6 ảnh).
   - Muse chỉ làm tối đa ~4 ảnh/lượt và có thể loại ảnh lỗi → tool đọc nhãn ảnh ("Ảnh 1B — …"),
     gửi tiếp tin nhắn liệt kê đúng các ảnh còn thiếu cho tới khi đủ (tối đa `Số lượt ảnh tối đa`).
   - Đủ ảnh: sắp theo thứ tự 1A, 1B, 2…N, nén lại, gửi cùng `video_prompt_muse` trong cùng đoạn chat → tải video về `output/.../vK/video/`.

## Task, luồng và tài khoản

- Mỗi lần bấm **Tạo task & chạy** tạo một task riêng (ghi người tạo, cấu hình lúc tạo). Nhiều task — của
  nhiều người — chạy song song; lịch sử task hiển thị trên trang Sản xuất, bấm vào task để mở/thu gọn.
  Mỗi task có nút Dừng, Chạy lại mục lỗi, Tải video (.zip) và Xoá khỏi lịch sử (video và file vẫn giữ).
- "Số luồng Muse / task": số video một task làm cùng lúc. Mọi task dùng chung các tài khoản Muse;
  mỗi tài khoản chạy tối đa "Tối đa chat cùng lúc / tài khoản" (tính chung mọi task). Hết chỗ thì video
  chờ, tài khoản rảnh nhất nhận trước. Mỗi video luôn có đoạn chat Muse riêng.
- "Luồng viết kịch bản / task" giới hạn số lần gọi VideoScript cùng lúc trong một task.
- Cấu hình (`settings.json`) dùng chung cho mọi người dùng; mỗi task chụp lại cấu hình lúc bấm tạo.

## Dữ liệu

Tất cả nằm trong một file SQLite `autovideo.db`: người dùng / phiên đăng nhập, sản phẩm (mã, tên hiển thị,
ghi chú, danh sách ảnh, ảnh chính), task (lịch sử chạy + tiến độ), thư viện video (trạng thái, caption,
hashtag, lý do lỗi) và báo cáo lỗi. Ảnh sản phẩm vẫn ở `products/`, ảnh/video tạo ra vẫn ở `output/`.
Lần chạy đầu tự nhập dữ liệu cũ (`auth.db`, `library.json`, `runs/*.json`); các file cũ được giữ nguyên làm bản sao lưu.
Sao lưu: tắt server rồi chép `autovideo.db` (kèm `autovideo.db-wal` nếu có).

## Ghi chú

- Cấu hình lưu ở `settings.json` (có API key OpenCode — không chia sẻ file này). Để trống key thì VideoScript dùng
  `OPENCODE_API_KEY` trong `.env` của nó (nếu có).
- Tắt server giữa chừng thì các task đang chạy chuyển sang "Đã dừng"; bấm **Chạy lại mục lỗi** trên task
  để chạy tiếp (kịch bản đã đủ ảnh sẽ chỉ chạy lại bước video).
- Tránh dùng cùng tài khoản để tạo video trong MuseAI-API web khi tool đang chạy.

## Đăng nhập & public ra internet

- Mọi trang, API và file video đều yêu cầu đăng nhập; không có chức năng đăng ký.
- Tài khoản lưu trong `autovideo.db` (mật khẩu băm PBKDF2-SHA256). Lần chạy đầu tự tạo
  `admin` / `Minhquan@130599` — **đổi mật khẩu ngay** bằng nút "Đổi mật khẩu" trên dashboard
  (mật khẩu mặc định nằm trong mã nguồn). Có thể đặt sẵn mật khẩu khởi tạo khác bằng biến môi
  trường `AUTOVIDEO_ADMIN_PASSWORD` trước lần chạy đầu.
- Sai mật khẩu 10 lần trong 15 phút từ cùng một IP sẽ bị khoá 15 phút.
- Public qua Cloudflare: `cloudflared tunnel --url http://127.0.0.1:8790`. Chỉ public cổng 8790,
  **không** public VideoScript (3000) hay MuseAI-API (8787).
- Quên mật khẩu (không xoá database!):
  `..\MuseAI-API\.venv\Scripts\python.exe -m autovideo.reset_password admin "MatKhauMoi123"`.
  Lệnh này cũng dùng để thêm tài khoản cho người khác (`... reset_password ten_nguoi_dung "MatKhau"`).
