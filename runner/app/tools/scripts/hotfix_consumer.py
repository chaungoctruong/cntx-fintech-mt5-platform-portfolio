import os
import re

def fix_consumer():
    search_dir = r"C:\he_thong_spider\spider\spider\runner\app"
    target_string = "prepare_account compatibility: no runtime"
    patched = False
    
    for root, _, files in os.walk(search_dir):
        for file in files:
            if not file.endswith(".py"): continue
            filepath = os.path.join(root, file)
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    content = f.read()
            except:
                continue
                
            if target_string in content:
                print(f"[HOTFIX] Found target in {filepath}. Patching...")
                
                # Loại bỏ hoàn toàn các lệnh publish event mock
                content = re.sub(
                    r"[ \t]*(?:self\.)?[a-zA-Z0-9_.]*(?:publish|emit|push_event)\(\s*\{[^\}]*?prepare_account_enqueued[^\}]*?\}\s*\)",
                    "\n        pass  # removed prepare_account_enqueued",
                    content, flags=re.DOTALL
                )
                content = re.sub(
                    r"[ \t]*(?:self\.)?[a-zA-Z0-9_.]*(?:publish|emit|push_event)\(\s*\{[^\}]*?credentials_acknowledged[^\}]*?\}\s*\)",
                    "\n        pass  # removed credentials_acknowledged",
                    content, flags=re.DOTALL
                )
                
                with open(filepath, "w", encoding="utf-8") as f:
                    f.write(content)
                print(f"[HOTFIX] Successfully patched {filepath}")

if __name__ == "__main__":
    fix_consumer()