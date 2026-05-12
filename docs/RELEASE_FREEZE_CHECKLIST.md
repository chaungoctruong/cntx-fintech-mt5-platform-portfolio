# Release freeze — checklist (doc + config guardrail)

**Tiếng Việt:** checklist đóng băng phát hành — tài liệu + rào chắn cấu hình.

Dùng trước khi tag release hoặc trước khi **scale thêm** Windows runner. Mục tiêu: chốt artifact git + biên giới cấu hình; không “lệch một dòng env” giữa các node.

---

## A) Git & artifact

- [ ] `git status` **sạch** trên nhánh release (hoặc chỉ còn thay đổi đã review, không có file nhạy cảm).  
- [ ] Thay đổi **doc-only** (và/hoặc script preflight read-only) đã **tách commit** khỏi thay đổi logic runtime (nếu có).  
- [ ] **Tag release** đã tạo và đẩy remote, ví dụ:

  ```text
  v<MAJOR>.<MINOR>.<PATCH>-runner
  ```

  (Quy ước cụ thể do team chọn; ghi rõ tag trong manifest.)

- [ ] File `VERSION` trong repo đã **đối chiếu** với policy versioning (doc snapshot vs product) — ghi quyết định vào ticket release.

---

## B) Secrets & templates

- [ ] `runner/config/live_backend.env.example` và `.env.redis_template` **không** chứa secret thật (chỉ placeholder).  
- [ ] Không có file `.env` / credential trong commit (`git grep -n "\.env$"` / review PR).  
- [ ] Backup cấu hình production (`.env` **đã mã hóa**/vault export) đã lưu theo quy trình nội bộ — **không** dán vào git.

---

## C) Preflight & health

- [ ] Đã chạy `tools\preflight_windows_runner.ps1` trên **staging** hoặc máy mirror; tổng kết **FAIL = 0**.  
- [ ] WARN đã được ticket hóa hoặc chấp nhận rủi ro có chữ ký.  
- [ ] (Sau start tiến trình) `python -m runner.app.check_connectivity` và `runner_live_status` PASS theo runbook scale.

---

## D) Bàn giao & rollback

- [ ] **Config manifest** điền đủ (bản ngoài git): [CONFIG_MANIFEST_TEMPLATE.md](CONFIG_MANIFEST_TEMPLATE.md).  
- [ ] Runbook scale đã đọc: [SCALE_NEW_SERVER_RUNBOOK.md](SCALE_NEW_SERVER_RUNBOOK.md).  
- [ ] **Rollback command** rõ ràng (chỉ doc/tag, không đụng runtime data):

  ```powershell
  git checkout <previous-tag-or-branch>
  ```

  Hoặc revert commit doc:

  ```powershell
  git revert <doc_commit_sha>
  ```

- [ ] Nếu scale **sai** sau go-live: quy trình **tách node** (backend ngừng dispatch node đó) ưu tiên hơn sửa env lung tung trên nhiều máy.

---

## E) Sign-off

| Check | Owner | Date |
|-------|-------|------|
| Tag pushed | | |
| Preflight PASS | | |
| Manifest filed | | |
