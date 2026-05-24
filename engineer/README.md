# Engineer Runtime: Template và Slot

Runbook agent bắt buộc đọc trước khi chuẩn bị template/slot MT5: [MT5_TEMPLATE_SLOT_RUNBOOK.md](MT5_TEMPLATE_SLOT_RUNBOOK.md)

Thư mục `engineer/` chỉ dùng để lưu **template MT5 gốc** và **slot MT5 production** cho Windows runner. Khi scale thêm node, nhân viên hoặc agent chỉ cần bám theo hai phần này.

## 1. Template

Đường dẫn chính:

```text
engineer/templates/templates
```

Template là bản MT5 gốc để clone ra các slot. Không chạy user thật trực tiếp trong template.

Template bắt buộc phải có:

```text
engineer/templates/templates/terminal64.exe
engineer/templates/templates/Config/servers.dat
```

Quy tắc:

- Chỉ dùng template để làm nguồn clone slot.
- Không đăng nhập tài khoản user thật trong template.
- Không bật bot trong template.
- Không xóa `Config/servers.dat`, vì thiếu file này MT5 có thể không tìm được broker/server.
- Khi cần cập nhật broker/server, mở template để cấu hình xong rồi mới đồng bộ lại slot theo runbook vận hành.

## 2. Slot

Đường dẫn chính:

```text
engineer/slots
```

Mỗi slot là một bản MT5 riêng cho một user/bot runtime.

Node production hiện dùng tối đa 10 slot:

```text
slot_01
slot_02
slot_03
slot_04
slot_05
slot_06
slot_07
slot_08
slot_09
slot_10
```

Quy tắc:

- Mỗi user đang chạy bot chỉ được giữ một slot active.
- Không copy, xóa, đổi tên slot khi runner đang chạy.
- Không dùng chung một thư mục slot cho nhiều user.
- Khi user tắt bot, runner phải cleanup đúng slot đó và trả slot về trạng thái sẵn sàng.
- Không tạo slot ngoài giới hạn node nếu backend đang cấu hình node 10 slot.

## 3. Bootstrap node mới

Sau khi pull code về VPS mới và sửa `.env` cho đúng runner mới, chạy:

```powershell
cd C:\cntxlab-windows-runner-v1\hethongwindownsmt5
.\scripts\bootstrap_new_node.ps1 -SlotCount 10
```

Script này sẽ:

- kiểm tra template;
- tạo slot thiếu từ template;
- compile EA Bridge nếu đủ MetaEditor;
- cài và start runner service.

Nếu VPS mới bị popup trắng/Open Account vì broker server list chưa sẵn sàng, chạy một lần trước bootstrap:

```powershell
.\engineer\prepare_template_first_run.ps1 -Server "Exness-MT5Trial17"
```

Script này chỉ chuẩn bị template và tạo marker `.cntx_template_prepared`; không dùng user thật và không chạy lại nếu đã có marker, trừ khi thêm `-Force`.

## 4. Kiểm tra sau khi tạo node

Kỳ vọng:

```text
10 slot sẵn sàng
0 slot broken
0 command pending
0 event retry pending
```

Kiểm tra nhanh:

```powershell
Get-Service CntxRunnerCluster
python -c "from runner.monitoring.runner_metrics import collect_runner_metrics; import json; print(json.dumps(collect_runner_metrics(), indent=2, default=str))"
```

## 5. Không được làm

- Không lưu password, API key, Redis password, token trong `engineer/`.
- Không đưa lại logic verification cũ vào template hoặc slot.
- Không đăng nhập user trực tiếp bằng tay trong slot production nếu runner đang quản lý slot đó.
- Không chỉnh template/slot khi đang có MT5 terminal thuộc `engineer/slots` chạy.
