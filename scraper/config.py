"""HKJC 爬蟲設定、端點網址、本地快取 TTL 與香港賽馬術語常數。"""

from pathlib import Path

# 專案路徑設定
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
HISTORY_DIR = DATA_DIR / "history"
HORSE_CACHE_DIR = DATA_DIR / "horse_cache"
LATEST_RACEDAY_PATH = DATA_DIR / "latest_raceday.json"
INDEX_PATH = DATA_DIR / "index.json"
CACHE_DIR = PROJECT_ROOT / "cache"
HISTORY_RETENTION_DAYS = 16

# HKJC 官方端點（繁體中文）
BASE_URL = "https://racing.hkjc.com"
RACECARD_URL = f"{BASE_URL}/zh-hk/local/information/racecard"
LOCAL_RESULTS_URL = f"{BASE_URL}/zh-hk/local/information/localresults"
SECTIONAL_TIME_URL = f"{BASE_URL}/zh-hk/local/information/displaysectionaltime"
RACE_REPORT_EXT_URL = f"{BASE_URL}/zh-hk/local/information/racereportext"
RACE_REPORT_FULL_URL = f"{BASE_URL}/zh-hk/local/information/racereportfull"
SELECT_HORSE_URL = f"{BASE_URL}/zh-hk/local/information/selecthorse"
HORSE_DETAIL_URL = f"{BASE_URL}/zh-hk/local/information/horse"
VET_RECORD_RACE_URL = f"{BASE_URL}/zh-hk/local/information/veterinaryrecord"
VET_RECORD_HORSE_URL = f"{BASE_URL}/zh-hk/local/information/ovehorse"
BARRIER_TRIAL_URL = f"{BASE_URL}/zh-hk/local/information/btresult"
TRACKWORK_URL = f"{BASE_URL}/zh-hk/local/information/trackworkresult"
STANDARD_TIME_URL = f"{BASE_URL}/zh-hk/local/information/coursestandardtime"
ODDS_GRAPHQL_URL = "https://info.cld.hkjc.com/graphql/base/"
ODDS_GRAPHQL_GET_URL = "https://info.cld.hkjc.com/graphql/base-get/"
BET_WP_URL_TEMPLATE = "https://bet.hkjc.com/ch/racing/wp/{date}/{venue}/{race_no}"

# 請求速率與重試規範（嚴格遵守 1.5 至 3.0 秒隨機延遲）
MIN_DELAY_SEC = 1.5
MAX_DELAY_SEC = 3.0
MAX_RETRIES = 3
RETRY_BACKOFF_BASE_SEC = 2.0
REQUEST_TIMEOUT_SEC = 25.0

# 本地快取 TTL（秒）
CACHE_TTL = {
    "standard_times": 30 * 24 * 3600,  # 30 天
    "horse_profile": 24 * 3600,        # 24 小時
    "trackwork": 12 * 3600,            # 12 小時
    "barrier_trial": 12 * 3600,        # 12 小時
    "racecard": 2 * 3600,              # 2 小時
    "results": 120,                    # 2 分鐘
    "sectional": 30 * 24 * 3600,       # 30 天（過往賽事分段時間不變）
    "incident_full": 30 * 24 * 3600,   # 30 天（過往賽馬日競賽事件報告不變）
    "incident_ext": 6 * 3600,          # 6 小時（各駒上次競賽事件摘要）
    "vet": 7 * 24 * 3600,              # 7 天（馬匹傷患／獸醫與喘鳴紀錄靜態快取）
    "odds": 60,                        # 60 秒
}

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-HK,zh-TW;q=0.9,zh;q=0.8,en-US;q=0.7,en;q=0.6",
    "Referer": f"{BASE_URL}/zh-hk/local/information/racecard",
}

# 場地狀況分類對照（香港繁體中文賽馬術語）
FAST_GOING_LABELS = {
    "快地", "快", "好至快地", "好至快", "好地至快地", "好/快", "好地", "好",
    "F", "GF", "G", "GD", "GOOD", "GOOD TO FIRM", "FIRM",
}
SLOW_GOING_LABELS = {
    "好至黏地", "好至黏", "好地至黏地", "好/黏", "黏地", "黏",
    "黏至軟地", "黏至軟", "黏地至軟地", "黏/軟",
    "軟地", "軟", "軟至重地", "軟至重", "軟地至重地", "軟/重",
    "重地", "重", "濕慢地", "濕慢", "慢地", "慢", "爛地",
    "GY", "Y", "YS", "S", "SH", "H", "WS", "SL",
    "GOOD TO YIELDING", "YIELDING", "YIELDING TO SOFT", "SOFT", "HEAVY", "WET SLOW",
}

GOING_NORMALIZE_MAP = {
    "快": "快地",
    "快地": "快地",
    "好/快": "好至快地",
    "好至快": "好至快地",
    "好地至快地": "好至快地",
    "好至快地": "好至快地",
    "好": "好地",
    "好地": "好地",
    "好/黏": "好至黏地",
    "好至黏": "好至黏地",
    "好地至黏地": "好至黏地",
    "好至黏地": "好至黏地",
    "黏": "黏地",
    "黏地": "黏地",
    "黏/軟": "黏至軟地",
    "黏至軟": "黏至軟地",
    "黏地至軟地": "黏至軟地",
    "黏至軟地": "黏至軟地",
    "軟": "軟地",
    "軟地": "軟地",
    "軟/重": "軟至重地",
    "軟至重": "軟至重地",
    "軟地至重地": "軟至重地",
    "軟至重地": "軟至重地",
    "重": "重地",
    "重地": "重地",
    "濕慢": "濕慢地",
    "濕慢地": "濕慢地",
    "慢": "慢地",
    "慢地": "慢地",
}

GOING_CODE_TO_ZH = {
    "F": "快地",
    "GF": "好至快地",
    "G": "好地",
    "GD": "好地",
    "GY": "好至黏地",
    "Y": "黏地",
    "YS": "黏至軟地",
    "S": "軟地",
    "SH": "軟至重地",
    "H": "重地",
    "WS": "濕慢地",
    "FT": "快地",
    "SL": "慢地",
}

VENUE_CODE_TO_ZH = {
    "ST": "沙田",
    "HV": "跑馬地",
    "CH": "從化",
}

VENUE_ZH_TO_CODE = {
    "沙田": "ST",
    "跑馬地": "HV",
    "從化": "CH",
}

# 官方基準標準時間表（備援預設值：沙田草地、跑馬地草地、沙田全天候；單位：秒）
# 若官方頁面成功抓取則自動覆寫更新
DEFAULT_STANDARD_TIMES = {
    # (venue_code, surface, distance_m, class_key): seconds
    ("ST", "草地", 1000, "第一班"): 55.85,
    ("ST", "草地", 1000, "第二班"): 56.10,
    ("ST", "草地", 1000, "第三班"): 56.45,
    ("ST", "草地", 1000, "第四班"): 56.75,
    ("ST", "草地", 1000, "第五班"): 57.10,
    ("ST", "草地", 1200, "第一班"): 68.55,
    ("ST", "草地", 1200, "第二班"): 68.85,
    ("ST", "草地", 1200, "第三班"): 69.15,
    ("ST", "草地", 1200, "第四班"): 69.45,
    ("ST", "草地", 1200, "第五班"): 69.85,
    ("ST", "草地", 1400, "第一班"): 81.10,
    ("ST", "草地", 1400, "第二班"): 81.45,
    ("ST", "草地", 1400, "第三班"): 81.80,
    ("ST", "草地", 1400, "第四班"): 82.15,
    ("ST", "草地", 1400, "第五班"): 82.60,
    ("ST", "草地", 1600, "第一班"): 94.00,
    ("ST", "草地", 1600, "第二班"): 94.45,
    ("ST", "草地", 1600, "第三班"): 94.80,
    ("ST", "草地", 1600, "第四班"): 95.15,
    ("ST", "草地", 1600, "第五班"): 95.65,
    ("ST", "草地", 1800, "第一班"): 107.00,
    ("ST", "草地", 1800, "第二班"): 107.45,
    ("ST", "草地", 1800, "第三班"): 107.85,
    ("ST", "草地", 1800, "第四班"): 108.35,
    ("ST", "草地", 1800, "第五班"): 108.85,
    ("ST", "草地", 2000, "第一班"): 120.75,
    ("ST", "草地", 2000, "第二班"): 121.35,
    ("ST", "草地", 2000, "第三班"): 121.85,
    ("ST", "草地", 2000, "第四班"): 122.35,
    ("ST", "草地", 2000, "第五班"): 122.95,
    ("ST", "全天候", 1200, "第二班"): 68.35,
    ("ST", "全天候", 1200, "第三班"): 68.70,
    ("ST", "全天候", 1200, "第四班"): 69.10,
    ("ST", "全天候", 1200, "第五班"): 69.50,
    ("ST", "全天候", 1650, "第二班"): 98.20,
    ("ST", "全天候", 1650, "第三班"): 98.60,
    ("ST", "全天候", 1650, "第四班"): 99.10,
    ("ST", "全天候", 1650, "第五班"): 99.65,
    ("ST", "全天候", 1800, "第三班"): 108.30,
    ("ST", "全天候", 1800, "第四班"): 108.90,
    ("HV", "草地", 1000, "第一班"): 56.55,
    ("HV", "草地", 1000, "第二班"): 56.85,
    ("HV", "草地", 1000, "第三班"): 57.10,
    ("HV", "草地", 1000, "第四班"): 57.35,
    ("HV", "草地", 1000, "第五班"): 57.65,
    ("HV", "草地", 1200, "第一班"): 69.30,
    ("HV", "草地", 1200, "第二班"): 69.55,
    ("HV", "草地", 1200, "第三班"): 69.85,
    ("HV", "草地", 1200, "第四班"): 70.15,
    ("HV", "草地", 1200, "第五班"): 70.50,
    ("HV", "草地", 1650, "第一班"): 99.30,
    ("HV", "草地", 1650, "第二班"): 99.65,
    ("HV", "草地", 1650, "第三班"): 100.05,
    ("HV", "草地", 1650, "第四班"): 100.40,
    ("HV", "草地", 1650, "第五班"): 100.85,
    ("HV", "草地", 1800, "第一班"): 108.85,
    ("HV", "草地", 1800, "第二班"): 109.25,
    ("HV", "草地", 1800, "第三班"): 109.60,
    ("HV", "草地", 1800, "第四班"): 110.05,
    ("HV", "草地", 1800, "第五班"): 110.50,
    ("HV", "草地", 2200, "第三班"): 136.35,
    ("HV", "草地", 2200, "第四班"): 136.85,
    ("HV", "草地", 2200, "第五班"): 137.45,
}
