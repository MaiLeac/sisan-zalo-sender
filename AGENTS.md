# Quy ước cho AI trong `sisan-zalo-sender`

- **GitHub:** `MaiLeac/sisan-zalo-sender` (private, nhánh `main`)
- **Nơi làm việc local:** `C:\Users\ACER\.gemini\antigravity\scratch\sisan-zalo-sender`
- **Kho skill dùng chung:** `C:\Users\ACER\.gemini\antigravity\scratch\agent-skills`

## Việc → file cần đọc
- Cấu hình riêng & chặn chạy ngoài máy thật: `sisan_sender/settings.py`, `config.example.json`
- Đọc Google Sheets `WEB_FEED` & tải ảnh album: `sisan_sender/feed.py`
- Kết nối Edge/Chromium cục bộ qua CDP `127.0.0.1:9223`: `sisan_sender/browser.py`
- Giao dịch gửi album + caption & kiểm chứng DOM: `sisan_sender/transaction.py`
- Hàng đợi SQLite, chống gửi trùng & trạng thái đợt: `sisan_sender/ledger.py`
- Worker gửi đơn tuyến & supervisor + backup checkpoint: `sisan_sender/worker.py`, `sisan_sender/runtime.py`
- Điều khiển Telegram Bot (chỉ nhận chat riêng allowlist): `sisan_sender/listener.py`
- Triển khai Linux/Oracle Always Free: `deploy/systemd/sisan.service`, `deploy/systemd/sisan-browser.service`

## Cổng kiểm tra bắt buộc (offline)
Chạy trước khi commit (khớp `.github/workflows/check.yml` và `.devcontainer/devcontainer.json`):
```powershell
python -B -m unittest discover -s sisan_sender -v
```

## Luật cứng
- **Tìm vàng.** So mẫu retry với ledger, ghi cơ chế dùng/bỏ trong commit. Thử offline bằng giao dịch giả bị ngắt sau UPLOAD_STARTED. Loại cách gửi lại khi chưa có ALBUM_PASS, phải giữ BLOCKED.
1. **Không bí mật trong Git:** Tuyệt đối không commit token Telegram, `sheet_id` thật, ID/tên nhóm Zalo thật, dữ liệu phòng, ảnh, phiên trình duyệt (`profile/`) hay `queue.sqlite`. Toàn bộ đặt ngoài repo tại `SISAN_HOME` (mặc định `~/.sisan-sender`).
2. **Không gửi thật từ Codespaces/CI:** Codespaces chỉ dùng sửa mã và chạy test offline theo điều khoản GitHub; `require_sender()` chặn mọi lệnh gửi khi có `CODESPACES` hoặc `CI`.
3. **Không tự gửi lại mù:** Pha `UPLOAD_STARTED` chưa có bằng chứng `ALBUM_PASS` phải dừng `BLOCKED` để soát thủ công, không xóa hàng đợi hay retry tự động; giữ thư mục ảnh staging khi gián đoạn để tránh lỗi xử lý ảnh trên Zalo.
4. **Không công khai CDP:** Giữ cổng `9223` chỉ nghe `127.0.0.1`, không dùng `--no-sandbox`.
5. **Đồng bộ tài liệu & Git:** Khi đổi lệnh kiểm tra hay đường dẫn, sửa đồng bộ `AGENTS.md` và `README.md` trong cùng commit.
6. **Sao lưu ngoài Git lên Google Drive:** Khi cập nhật cấu hình/dữ liệu tại `SISAN_HOME` (`~/.sisan-sender`: `config.json`, `legacy-keys.json*`, `telegram_sender_config.json`, `state/queue.sqlite`), sao lưu ngay bản mới nhất lên Google Drive (`Antigravity-Backups/sisan-zalo-sender/` qua `gdrive`) để khôi phục nhanh khi đổi máy.
