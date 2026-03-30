# -*- coding: utf-8 -*-
import os
import sys
from pathlib import Path

# Ghim runner/app (chua shared) vao sys.path; load .env tu C:\he_thong_spider\spider\spider\.env
def _bootstrap():
    this = Path(__file__).resolve()
    app_dir = this.parent / "runner" / "app"
    if app_dir.is_dir() and (app_dir / "shared").is_dir():
        root = str(app_dir)
        if root not in sys.path:
            sys.path.insert(0, root)
    else:
        for parent in this.parents:
            if (parent / "shared").is_dir():
                if str(parent) not in sys.path:
                    sys.path.insert(0, str(parent))
                break
    try:
        from shared.config import load_env, ensure_required_env
        load_env()
        ensure_required_env()
    except SystemExit:
        raise
    except Exception as e:
        print("[FATAL] Khong load duoc .env hoac thieu NODE_ID/TEMPLATES_ROOT:", e)
        sys.exit(1)

_bootstrap()


def check_report():
    print("=" * 50)
    print("HỆ THỐNG KIỂM TRA SỨC KHỎE SPIDER AI")
    print("=" * 50)

    # 1. Kiểm tra Môi trường (Environment)
    print("\n[1] KIỂM TRA MÔI TRƯỜNG:")
    env_vars = ["NODE_ID", "TEMPLATES_ROOT", "MT5_INSTANCES_DIR", "REDIS_URL"]
    for var in env_vars:
        val = os.getenv(var, "MISSING")
        status = "OK" if val != "MISSING" else "THIẾU"
        print(f"  - {var}: {val} [{status}]")

    # 2. Kiểm tra Template (Trái tim của hệ thống)
    print("\n[2] KIỂM TRA TEMPLATE (QUAN TRỌNG):")
    t_root = Path(os.getenv("TEMPLATES_ROOT", ""))
    if t_root.exists():
        files_to_check = {
            "terminal64.exe": "Bắt buộc để chạy MT5",
            "config/terminal.ini": "Cấu hình Expert/RAM/GPU",
            "config/servers.dat": "Dùng để chặn bảng Open Account (CỰC KỲ QUAN TRỌNG)",
        }
        for f, desc in files_to_check.items():
            f_path = t_root / f
            status = "OK" if f_path.exists() else "THIẾU"
            print(f"  - {f}: [{status}] ({desc})")
    else:
        print("  Thư mục Template không tồn tại!")

    # 3. Kiểm tra module 'shared' (Lỗi Import)
    print("\n[3] KIỂM TRA ĐƯỜNG DẪN MODULE:")
    try:
        import shared
        print("  - Module 'shared': Đã tìm thấy")
    except ImportError:
        print("  - Module 'shared': KHÔNG TÌM THẤY (Cần sửa sys.path)")
        sys.exit(1)

    # 4. Kiểm tra 70 Slot (Xác suất lỗi)
    print("\n[4] KIỂM TRA SLOT HIỆN TẠI (RANDOM CHECK):")
    s_root = Path(os.getenv("MT5_INSTANCES_DIR", ""))
    if s_root.exists():
        slots = list(s_root.glob("slot_*"))
        print(f"  - Tổng số slot đã tạo: {len(slots)}")
        if slots:
            test_slot = slots[0]
            ini = test_slot / "config/terminal.ini"
            if ini.exists():
                content = ini.read_text(encoding="utf-16le", errors="ignore")
                opencl = "Đã tắt" if "EnableOpenCL=0" in content or "OpenCL=0" in content else "CHƯA TẮT (Nặng CPU)"
                maxbars = "Đã tối ưu" if "MaxBars=10" in content else "CHƯA TỐI ƯU (Nặng RAM)"
                print(f"  - Slot test ({test_slot.name}): OpenCL: {opencl}, MaxBars: {maxbars}")
    else:
        print("  MT5_INSTANCES_DIR chưa tồn tại (bình thường nếu chưa chạy slot).")

    print("\n" + "=" * 50)
    print("Hoàn tất kiểm tra. Nếu tất cả OK thì hệ thống sẵn sàng.")
    print("=" * 50)


if __name__ == "__main__":
    # Load .env va sys.path truoc khi check
    _this = Path(__file__).resolve()
    for _p in _this.parents:
        if (_p / "shared").is_dir():
            if str(_p) not in sys.path:
                sys.path.insert(0, str(_p))
            break
    try:
        from shared.config import load_env, ensure_required_env
        load_env()
        ensure_required_env()
    except SystemExit:
        raise
    except Exception:
        print("FATAL: Load .env that bai. Kiem tra C:\\he_thong_spider\\spider\\spider\\.env")
        sys.exit(1)
    check_report()
