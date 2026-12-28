# Sisan Zalo Sender

Hệ thống gửi danh sách phòng trống từ Google Sheets (`WEB_FEED`) và ảnh Google Drive lên các nhóm Zalo theo album + caption đã kiểm chứng DOM, điều khiển từ xa qua Telegram Bot (chỉ nhận tin từ tài khoản riêng đã cấu hình).

> Quy ước làm việc, đường dẫn chuẩn và lệnh kiểm tra chính thức nằm tại [AGENTS.md](AGENTS.md).

## Kiến trúc & bản đồ file

```text
sisan-zalo-sender/
├── AGENTS.md                       # Nguồn sự thật về quy ước và kiểm thử
├── config.example.json             # Mẫu cấu hình sheet_id, targets, routes (không chứa dữ liệu thật)
├── requirements.txt                # Thư viện Python 3.12
├── sisan_sender/
│   ├── settings.py                 # Đọc cấu hình ngoài repo (SISAN_HOME), chặn chạy gửi từ Codespaces/CI
│   ├── feed.py                     # Đọc CSV WEB_FEED, lọc phòng trống, tải ảnh tạm an toàn
│   ├── browser.py                  # Gắn đúng profile Edge/Chromium cục bộ qua CDP 127.0.0.1:9223
│   ├── transaction.py              # Chọn album qua file chooser, bắt lỗi xử lý ảnh Zalo, xác minh DOM
│   ├── ledger.py                   # SQLite làm nguồn trạng thái duy nhất, chống gửi trùng
│   ├── worker.py                   # Bộ gửi đơn luồng, không tự retry ghi khi UPLOAD_STARTED
│   ├── listener.py                 # Nhận lệnh Telegram (/prepare_test, /prepare, /prepare_all, /confirm, /pause, /resume, /stop, /report)
│   ├── runtime.py                  # Giám sát worker + listener và sao lưu checkpoint SQLite (tùy chọn)
│   └── test_sender.py              # Bộ kiểm thử offline
├── deploy/
│   ├── sisan.env.example           # Mẫu biến môi trường cho Linux/VPS
│   └── systemd/                    # Mẫu unit systemd cho Chromium và supervisor
├── .devcontainer/devcontainer.json # Môi trường Codespaces chỉ dùng phát triển & kiểm thử offline
└── .github/workflows/check.yml     # CI kiểm thử offline
```

## Chuẩn bị cấu hình riêng (ngoài Git)

Tạo thư mục riêng `~/.sisan-sender` (hoặc đặt biến `SISAN_HOME`):

1. Chép `config.example.json` thành `~/.sisan-sender/config.json`, điền `sheet_id`, `targets` (tên nhóm → danh sách ID `g...`) và `routes`.
2. Nếu chuyển từ máy cũ, đặt file `legacy-keys.json` (tùy chọn) trong `~/.sisan-sender/` để giữ lịch sử chống gửi trùng.
3. Đặt biến môi trường `TELEGRAM_TOKEN` và `TELEGRAM_CHAT_ID` (trên Windows cũng hỗ trợ bộ file DPAPI cũ trong `SISAN_HOME`). Tùy chọn đặt `SISAN_CHECKPOINT_DIR` nếu muốn nhân bản `checkpoint.sqlite`.

## Cách chạy

### Trên Windows (máy cá nhân)
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
cd sisan_sender
..\.venv\Scripts\python -B worker.py status
..\.venv\Scripts\python -B runtime.py
```

### Trên Linux / VPS (ví dụ Oracle Cloud Always Free)
1. Cài Python 3.12, Chromium và một phiên desktop riêng (chỉ truy cập qua kênh riêng như SSH tunnel/Tailscale, không mở cổng CDP ra Internet).
2. Tạo venv và cài `requirements.txt` trong thư mục repo.
3. Chép `deploy/sisan.env.example` thành `~/.sisan-sender/sisan.env` (`chmod 600`) và điền giá trị thật.
4. Cài hai unit trong `deploy/systemd/` vào `~/.config/systemd/user/`, chạy `systemctl --user daemon-reload`, mở `sisan-browser.service` để quét QR Zalo, sau đó chạy `sisan.service`.
5. Luôn kiểm chứng một phòng qua `/prepare_test` và `/confirm <MÃ>` trước khi chạy đợt thật (`/prepare`).

### Lưu ý về GitHub Codespaces
GitHub không cho phép dùng Codespaces để chạy ứng dụng phục vụ thực tế (production). Cấu hình `.devcontainer` trong repo này chỉ phục vụ phát triển và kiểm thử mã offline.
