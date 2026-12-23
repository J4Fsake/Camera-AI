# Security checklist: xử lý secret bị lộ (task P0-1)

`CameraServer/.env` đã nằm trong commit `19e5833` (Initial Commit) và repo có remote `origin` trên GitHub. Hãy coi mọi giá trị trong file đó là **đã lộ**: bất kỳ ai từng clone hoặc fork repo, hoặc công cụ quét secret của bên thứ ba, đều có thể đã có bản sao.

Từ task P0-1, `.env`, `storage/`, `__pycache__/`, `.vs/` và video không còn được track nữa. Nhưng chúng **vẫn còn trong history**. Làm theo thứ tự dưới đây: **rotate trước, purge sau**. Purge history không thu hồi được bản sao người khác đã có.

## 1. Rotate secret (làm ngay)

- [ ] **Gmail app password** (`app_password`)
  1. Google Account → Security → 2-Step Verification → App passwords.
  2. Xoá app password đang dùng cho server.
  3. Tạo password mới và ghi vào `.env` ở gốc repo (chỉ file trên máy, không commit; file cũ `CameraServer/.env` cũng không được commit).
  4. Vào Security → Recent security activity, kiểm tra có đăng nhập lạ không.

- [ ] **Telegram bot token** (`telegram_bot_token`)
  1. Mở chat với @BotFather → `/revoke` → chọn bot. Token cũ hết hiệu lực ngay.
  2. Dùng `/token` để lấy token mới, ghi vào `.env`.

- [ ] **Supabase key** (`VITE_SUPABASE_PUBLISHABLE_KEY`): kiểm tra đây là anon hay service_role. Lệnh dưới chỉ in trường `role` của JWT, không in key:
  ```bash
  cd CameraServer
  python -c "import base64,json,os;from dotenv import load_dotenv;load_dotenv();p=os.environ['VITE_SUPABASE_PUBLISHABLE_KEY'].split('.')[1];print(json.loads(base64.urlsafe_b64decode(p+'='*(-len(p)%4))).get('role'))"
  ```
  - `anon`: key này vốn được thiết kế để public (nó cũng nằm trong bundle của website). Không bắt buộc rotate. Dữ liệu được bảo vệ bằng RLS, nên hãy đảm bảo RLS đang bật trên mọi bảng.
  - `service_role`: **rotate ngay** (Supabase Dashboard → Project Settings → API → JWT secret / API keys → roll). Key này bỏ qua RLS và có toàn quyền trên database.
  - Nếu key có dạng `sb_publishable_...` (không phải JWT) thì đó là publishable key mới, tương đương anon.

- [ ] Khởi động lại server (`cd CameraServer && uvicorn app.main:app ...`) và gửi thử một cảnh báo, để chắc chắn secret mới hoạt động. Có thể dùng `python unit_test/test_notifications.py` sau khi đặt `TEST_EMAIL` và `TEST_TELEGRAM_CHAT_ID` trong `.env`.

## 2. Dọn history (sau khi đã rotate)

> ⚠️ Bước này **rewrite toàn bộ history** và cần **force push**. Mọi commit hash sẽ đổi, clone cũ không còn dùng được, pull request đang mở sẽ hỏng. Claude không tự chạy bước này.

1. Commit thay đổi của P0-1 trước, rồi backup repo:
   ```bash
   git clone --mirror https://github.com/J4Fsake/Camera-AI.git Camera-AI-backup.git
   ```
2. Cài `git-filter-repo` (`pip install git-filter-repo`), rồi chạy trên một **bản clone mới**:
   ```bash
   git clone https://github.com/J4Fsake/Camera-AI.git Camera-AI-clean && cd Camera-AI-clean
   git filter-repo --invert-paths \
     --path CameraServer/.env \
     --path CameraServer/storage \
     --path Clients/.vs \
     --path Clients/storage \
     --path-glob '*/__pycache__/*'
   ```
   Lệnh trên xoá luôn `storage/` khỏi history: video, snapshot, ảnh khuôn mặt và embedding (dữ liệu sinh trắc học của người thật). Nếu muốn giữ vài ảnh demo, hãy thêm lại chúng bằng commit mới, đừng giữ trong history.
   Cách khác là dùng BFG: `bfg --delete-files .env` và `bfg --delete-folders storage`.
3. Kiểm tra lại:
   ```bash
   git log --all --oneline -- CameraServer/.env   # phải rỗng
   git count-objects -vH                         # size-pack giảm đáng kể so với 1.73 GiB
   ```
4. Force push (filter-repo xoá `origin`, nên phải thêm lại):
   ```bash
   git remote add origin https://github.com/J4Fsake/Camera-AI.git
   git push --force --all && git push --force --tags
   ```
5. Báo mọi người đang có bản clone hoặc fork: **xoá bản cũ và clone lại**, không được pull/merge từ bản cũ (nếu làm vậy secret sẽ quay lại history).
6. GitHub vẫn có thể giữ commit cũ trong cache, fork hoặc PR refs. Nếu repo public, gửi yêu cầu xoá cached views tới GitHub Support. Và vì vậy bước 1 (rotate) mới là bước bắt buộc.

## 3. Phòng ngừa

- [ ] Cài pre-commit hook quét secret, ví dụ [gitleaks](https://github.com/gitleaks/gitleaks): `gitleaks protect --staged`. Sẽ thêm vào CI ở task P4-1.
- [ ] Bật GitHub **Secret scanning** và **Push protection** (Settings → Code security).
- [ ] Người mới vào dự án: `cp .env.example .env` (ở gốc repo, file cấu hình duy nhất) rồi tự điền giá trị. Không gửi `.env` qua chat hay email.
