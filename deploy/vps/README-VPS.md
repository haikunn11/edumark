# EduMark AI — Hướng Dẫn Triển Khai VPS 24/7 (2 Tên Miền Tách Biệt)

Kiến trúc sản xuất chuẩn bảo mật cao tách hoàn toàn **Cổng Giáo Viên** (`app.domain.vn`) và **Cổng Quản Trị** (`admin.domain.vn`) trên cùng một VPS Ubuntu/Debian (tối thiểu 2 vCPU, 2 GB RAM, 20 GB SSD):

- **PostgreSQL 16 (`edumark-vps-db`)**: Mạng nội bộ `edumark_net`, **KHÔNG mở bất kỳ port nào ra Internet/host**.
- **Backend API (`edumark-vps-api`)**: Chạy non-root `USER edumark`, `ENVIRONMENT=production`, fail-closed bắt buộc `DATABASE_URL` + mã hóa Fernet/HKDF `EDUMARK_DB_ENCRYPTION_KEY`, lưu `EduMarkAI.apk` & sổ điểm bền vững trong volume `edumark_data`.
- **Admin Portal (`edumark-vps-admin`)**: Container `nginxinc/nginx-unprivileged` chỉ đọc (`read_only: true`), tách biệt 100% khỏi PWA giáo viên.
- **Caddy 2 (`edumark-vps-caddy`)**: Duy nhất mở cổng `80/443`, tự cấp HTTPS Let's Encrypt, chặn toàn bộ `/api/v1/admin/*` trên `app.domain.vn`, định tuyến `/api/v1/*` 1-hop trực tiếp trên `admin.domain.vn` (bảo toàn IP thật `X-Forwarded-For`).

---

## Bước 1 — Trỏ DNS & Cấu Hình Tường Lửa UFW (Chỉ 22 / 80 / 443)

1. Tạo 2 bản ghi **DNS A** trỏ về IP công khai của VPS:
   - `app.domain.vn` → `<IP_VPS>`
   - `admin.domain.vn` → `<IP_VPS>`
2. Mở duy nhất cổng SSH, HTTP và HTTPS trên VPS:
   ```bash
   sudo ufw default deny incoming
   sudo ufw default allow outgoing
   sudo ufw allow 22/tcp
   sudo ufw allow 80/tcp
   sudo ufw allow 443/tcp
   sudo ufw enable
   ```

## Bước 2 — Cài Docker & Tạo File Bí Mật `.env.vps`

```bash
git clone https://github.com/haikunn11/edumark.git /opt/edumark
cd /opt/edumark/deploy/vps
cp .env.vps.example .env.vps
chmod 600 .env.vps
```

Sinh 3 khóa bí mật mạnh (tách biệt hoàn toàn nhau):

```bash
python3 - <<'PY'
import base64, secrets
print("POSTGRES_PASSWORD        =", secrets.token_urlsafe(32))
print("EDUMARK_DB_ENCRYPTION_KEY=", base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
print("ADMIN_API_TOKEN          =", secrets.token_urlsafe(36))
PY
```

Điền `APP_DOMAIN`, `ADMIN_DOMAIN`, `ACME_EMAIL`, và 3 khóa vừa sinh vào `deploy/vps/.env.vps`.

## Bước 3 — Khởi Chạy Stack 24/7

```bash
chmod +x /opt/edumark/deploy/vps/deploy.sh /opt/edumark/deploy/vps/backup_postgres.sh
/opt/edumark/deploy/vps/deploy.sh
```

Kiểm tra nhanh sau triển khai:
- Mở `https://app.domain.vn/app` (PWA giáo viên).
- Kiểm tra `curl -i https://app.domain.vn/api/v1/admin/overview` phải trả về **HTTP 403**.
- Mở `https://admin.domain.vn/` và đăng nhập bằng `ADMIN_API_TOKEN`.

## Bước 4 — Lên Lịch Backup PostgreSQL Tự Động 03:00 Mỗi Ngày (Lưu 14 Ngày)

```bash
(crontab -l 2>/dev/null; echo "0 3 * * * /opt/edumark/deploy/vps/backup_postgres.sh >> /var/log/edumark-backup.log 2>&1") | crontab -
```

Chạy thử ngay lần đầu để kiểm chứng:

```bash
/opt/edumark/deploy/vps/backup_postgres.sh
ls -lh /opt/edumark/deploy/vps/backups/
```

## Bước 5 — Diễn Tập Khôi Phục (Restore Drill)

```bash
cd /opt/edumark/deploy/vps
set -a && source .env.vps && set +a
gunzip -c backups/edumark_YYYYMMDD_HHMMSS.sql.gz | \
  docker compose -f docker-compose.vps.yml --env-file .env.vps \
    exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

## Chạy Cục Bộ 2 Cổng Trên Máy Tính (Local Dev)

- Terminal 1 (API + PWA Giáo viên trên cổng `8008`):
  ```bash
  uvicorn backend.app.main:app --host 127.0.0.1 --port 8008
  ```
- Terminal 2 (Cổng Quản trị riêng trên cổng `8090`, chỉ bind `127.0.0.1`):
  ```bash
  python scripts/start_admin_portal.py --port 8090 --api-url http://127.0.0.1:8008
  ```
  Truy cập Admin Portal tại `http://127.0.0.1:8090/`.
