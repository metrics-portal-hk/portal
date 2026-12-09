"""HKJC 便捷入口腳本：支援完整抓取與快速即時賠率更新（--odds-only）。

使用範例：
    python scraper/fetch_hkjc.py --odds-only                  # 快速刷新全部場次 WIN/PLA 賠率並重算 EV
    python scraper/fetch_hkjc.py --odds-only --races 9        # 僅刷新第 9 場開跑前即時賠率
    python scraper/fetch_hkjc.py --date 2026-12-09 --venue HV # 完整抓取指定賽馬日
"""

from __future__ import annotations

import sys
from pathlib import Path

# 確保以 `python scraper/fetch_hkjc.py` 直接執行時可正確匯入 scraper 套件
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scraper.run import main

if __name__ == "__main__":
    main()
