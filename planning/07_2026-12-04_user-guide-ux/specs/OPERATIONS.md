# OPERATIONS — Vận Hành, Cập Nhật Expo Go & Phát Hành APK (v1.1.0)

> **Tier:** 🟢

---

## 1. Cập Nhật Tức Thì Cho iPhone (`Expo Go`)
- Tiến trình Metro Tunnel (`npx expo start --tunnel ngrok --go --port 8082`) tự động bundle code mới của `v1.1.0`; người dùng mở hoặc kéo làm mới trong **Expo Go** sẽ thấy ngay Onboarding lần đầu & nút `❓`.

## 2. Xuất Bản `EduMarkAI-Standalone.apk` (`v1.1.0`) Cho Samsung
- Sau khi toàn bộ cổng kiểm thử local xanh 100% và Chủ dự án xác nhận `git commit` + `git push`, workflow `.github/workflows/build-expo-apk.yml` sẽ tự động biên dịch, ký chứng chỉ Release và cập nhật gói `EduMarkAI-Standalone.apk` trên GitHub Releases (`latest-apk`).

## 3. Rollback
- Nếu cần quay lui giao diện Hướng dẫn, revert commit `v1.1.0`; cờ `edumark_onboarding_v1_done` độc lập hoàn toàn với cơ sở dữ liệu `local_exams` / `local_submissions` nên không ảnh hưởng dữ liệu bài chấm của giáo viên.
