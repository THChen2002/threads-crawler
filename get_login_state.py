# -*- coding: utf-8 -*-
"""
互動式取得 Threads 登入狀態。
啟動瀏覽器讓使用者手動登入，完成後自動產生 base64 編碼的 storage state，
可直接貼入 .env 的 THREADS_LOGIN_STATE。
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        page.goto("https://www.threads.net/login")
        print("瀏覽器已開啟，請在視窗中登入 Threads。")
        print("登入完成後，回到終端機按 Enter 繼續...")
        input()

        state = context.storage_state()
        browser.close()

    # 只保留 cookies，去掉 origins（localStorage）以大幅縮小體積
    slim_state = {"cookies": state.get("cookies", []), "origins": []}
    state_json = json.dumps(slim_state, ensure_ascii=False)
    state_b64 = base64.b64encode(state_json.encode("utf-8")).decode("utf-8")

    # 寫入 .env
    env_path = Path(__file__).resolve().parent / ".env"
    key = "THREADS_LOGIN_STATE"

    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
        updated = False
        for i, line in enumerate(lines):
            if line.startswith(f"{key}="):
                lines[i] = f"{key}={state_b64}"
                updated = True
                break
        if not updated:
            lines.append(f"{key}={state_b64}")
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        env_path.write_text(f"{key}={state_b64}\n", encoding="utf-8")

    print(f"\n已將登入狀態寫入 {env_path}")
    print("現在可以執行 python main.py 開始爬蟲。")


if __name__ == "__main__":
    main()
