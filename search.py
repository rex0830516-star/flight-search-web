"""
直航來回機票搜尋引擎（給網頁即時查詢用）
- Aviasales 快取（Travelpayouts Data API）：平行查詢，幾秒到幾十秒
- Google Flights（fast-flights）：即時但慢，限制查詢次數
"""
import datetime as dt
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

TP_TOKEN = os.environ.get("TP_TOKEN", "")
GF_MAX_QUERIES = int(os.environ.get("GF_MAX_QUERIES", "300"))
TP_WORKERS = int(os.environ.get("TP_WORKERS", "6"))
GF_WORKERS = int(os.environ.get("GF_WORKERS", "3"))

TP_API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
FX_URL = "https://open.er-api.com/v6/latest/TWD"

ORIGINS = {"KHH": "高雄", "TPE": "桃園", "TSA": "台北松山", "RMQ": "台中", "TNN": "台南", "KNH": "金門", "MZG": "澎湖"}
AIRPORTS = {
    "JP": ("日本", {"NRT": "東京成田", "HND": "東京羽田", "KIX": "大阪關西", "NGO": "名古屋", "FUK": "福岡",
                    "OKA": "沖繩那霸", "CTS": "札幌", "KMJ": "熊本", "KOJ": "鹿兒島", "SDJ": "仙台", "HIJ": "廣島",
                    "OKJ": "岡山", "TAK": "高松", "MYJ": "松山", "KMQ": "小松", "IBR": "茨城", "ISG": "石垣",
                    "AOJ": "青森", "HKD": "函館", "AXT": "秋田", "FSZ": "靜岡", "UBJ": "山口宇部", "KIJ": "新潟",
                    "MMY": "宮古"}),
    "KR": ("韓國", {"ICN": "首爾仁川", "GMP": "首爾金浦", "PUS": "釜山", "TAE": "大邱", "CJU": "濟州",
                    "CJJ": "清州", "MWX": "務安"}),
    "CN": ("中國", {"PVG": "上海浦東", "SHA": "上海虹橋", "PEK": "北京首都", "PKX": "北京大興", "CAN": "廣州",
                    "SZX": "深圳", "XMN": "廈門", "HGH": "杭州", "NKG": "南京", "FOC": "福州", "CTU": "成都天府",
                    "CKG": "重慶", "WUH": "武漢", "TSN": "天津", "TAO": "青島", "NGB": "寧波", "CSX": "長沙",
                    "KMG": "昆明", "XIY": "西安", "WNZ": "溫州", "CGO": "鄭州", "HFE": "合肥", "SYX": "三亞",
                    "HAK": "海口", "DLC": "大連", "SHE": "瀋陽", "JJN": "泉州"}),
    "TH": ("泰國", {"BKK": "曼谷蘇凡納布", "DMK": "曼谷廊曼", "CNX": "清邁", "HKT": "普吉",
                    "USM": "蘇美島", "KBV": "喀比", "UTP": "芭達雅", "CEI": "清萊"}),
}
AIRPORT_NAME = {k: v for _, (_, m) in AIRPORTS.items() for k, v in m.items()}
AIRPORT_COUNTRY = {k: c for c, (_, m) in AIRPORTS.items() for k in m}
WD = "一二三四五六日"


# ---------- 參數 ----------
class Query:
    def __init__(self, origin, dests, dep_wd, ret_wd, price_limit, start, end, use_tp=True, use_gf=False, ret_weeks=0):
        self.origin = origin
        self.dests = dests
        self.dep_wd = dep_wd
        self.ret_wd = ret_wd
        self.ret_weeks = ret_weeks   # 回程再往後延幾週（0 = 同一趟最近的那天）
        self.price_limit = price_limit
        self.start = start
        self.end = end
        self.use_tp = use_tp
        self.use_gf = use_gf

    @classmethod
    def from_form(cls, f):
        """驗證表單，失敗會丟 ValueError（訊息直接顯示給使用者）。"""
        origin = (f.get("origin") or "").upper()
        if origin not in ORIGINS:
            raise ValueError("請選擇出發機場")
        dests = [d.upper() for d in f.getlist("dest") if d.upper() in AIRPORT_NAME] if hasattr(f, "getlist") \
            else [d.upper() for d in f.get("dest", []) if d.upper() in AIRPORT_NAME]
        dests = list(dict.fromkeys(dests))
        if not dests:
            raise ValueError("請至少選一個目的地")
        try:
            dep_wd, ret_wd = int(f.get("dep_wd")), int(f.get("ret_wd"))
            ret_weeks = int(f.get("ret_weeks") or 0)
            assert 0 <= ret_weeks <= 3
            assert 0 <= dep_wd <= 6 and 0 <= ret_wd <= 6
        except (TypeError, ValueError, AssertionError):
            raise ValueError("請選擇去程與回程星期")
        try:
            price = int(float(f.get("price")))
            assert 500 <= price <= 200000
        except (TypeError, ValueError, AssertionError):
            raise ValueError("價格上限請輸入 500 ~ 200,000")
        today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
        try:
            start = max(dt.date.fromisoformat(f.get("start") or today.isoformat()), today)
            end = dt.date.fromisoformat(f.get("end"))
        except (TypeError, ValueError):
            raise ValueError("請輸入正確的日期")
        if end < start:
            raise ValueError("結束日期要晚於開始日期")
        if (end - start).days > 400:
            raise ValueError("查詢期間最長 400 天")
        use_tp = bool(f.get("src_tp"))
        use_gf = bool(f.get("src_gf"))
        if not (use_tp or use_gf):
            raise ValueError("請至少選一個資料來源")
        q = cls(origin, dests, dep_wd, ret_wd, price, start, end, use_tp, use_gf, ret_weeks)
        if not q.trips():
            raise ValueError("這段期間內沒有符合星期條件的日期")
        return q

    def gap(self):
        return ((self.ret_wd - self.dep_wd) % 7 or 7) + 7 * self.ret_weeks

    def trips(self):
        d = self.start + dt.timedelta(days=(self.dep_wd - self.start.weekday()) % 7)
        out = []
        while d <= self.end:
            out.append((d, d + dt.timedelta(days=self.gap())))
            d += dt.timedelta(days=7)
        return out

    def summary(self):
        return {
            "origin": self.origin, "origin_name": ORIGINS[self.origin],
            "dests": self.dests, "dep_wd": WD[self.dep_wd], "ret_wd": WD[self.ret_wd],
            "nights": self.gap(), "ret_weeks": self.ret_weeks, "price_limit": self.price_limit,
            "start": self.start.isoformat(), "end": self.end.isoformat(),
            "trips": len(self.trips()), "use_tp": self.use_tp, "use_gf": self.use_gf,
        }


# ---------- 工具 ----------
def http_get_json(url, params=None, timeout=25):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


_fx_cache = {"t": 0, "rates": None}
_fx_lock = threading.Lock()


def load_fx():
    with _fx_lock:
        if _fx_cache["rates"] and time.time() - _fx_cache["t"] < 6 * 3600:
            return _fx_cache["rates"]
        try:
            rates = http_get_json(FX_URL)["rates"]
            if rates.get("USD"):
                _fx_cache.update(t=time.time(), rates=rates)
                return rates
        except Exception:  # noqa: BLE001
            pass
        return _fx_cache["rates"] or {"TWD": 1, "USD": 1 / 32.0, "JPY": 4.7, "KRW": 43.0, "EUR": 1 / 35.0}


CUR_SYMBOLS = [("NT$", "TWD"), ("US$", "USD"), ("HK$", "HKD"), ("CA$", "CAD"), ("A$", "AUD"),
               ("€", "EUR"), ("£", "GBP"), ("¥", "JPY"), ("₩", "KRW"), ("$", "USD")]


def price_to_twd(text, fx):
    text = str(text or "").strip()
    if not text:
        return None
    cur = "USD"
    for sym, code in CUR_SYMBOLS:
        if sym in text:
            cur = code
            break
    m = re.search(r"\d[\d,\.]*", text)
    if not m or not fx.get(cur):
        return None
    return float(m.group(0).replace(",", "")) / fx[cur]


def parse_clock(s):
    m = re.search(r"(\d{1,2}):(\d{2})\s*([AP]M)?", s or "")
    if not m:
        return ""
    h, mi, ap = int(m.group(1)), m.group(2), m.group(3)
    if ap == "PM" and h != 12:
        h += 12
    if ap == "AM" and h == 12:
        h = 0
    return f"{h:02d}:{mi}"


# ---------- 來源 1：Aviasales 快取 ----------
def tp_fetch(origin, dep_month, ret_month, dest=None):
    params = {"origin": origin, "departure_at": dep_month, "return_at": ret_month, "one_way": "false",
              "direct": "true", "currency": "twd", "sorting": "price", "limit": 1000, "page": 1, "token": TP_TOKEN}
    if dest:
        params["destination"] = dest
    for attempt in range(3):
        try:
            res = http_get_json(TP_API, params)
            if not res.get("success", True):
                raise RuntimeError(res.get("error"))
            return res.get("data", [])
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    return []


def tp_tasks(q):
    pairs = sorted({(d.strftime("%Y-%m"), r.strftime("%Y-%m")) for d, r in q.trips()})
    return [(p, dest) for p in pairs for dest in [None] + q.dests]


def tp_normalize(t, q, trip_set):
    try:
        dep = dt.date.fromisoformat(t["departure_at"][:10])
        ret = dt.date.fromisoformat(t["return_at"][:10])
    except (KeyError, TypeError, ValueError):
        return None
    dest = t.get("destination_airport") or t.get("destination")
    if (dep, ret) not in trip_set or dest not in q.dests:
        return None
    if t.get("origin_airport") and t["origin_airport"] != q.origin:
        return None
    if t.get("transfers", 0) or t.get("return_transfers", 0):
        return None
    price = float(t.get("price") or 0)
    if not price or price >= q.price_limit:
        return None
    return {
        "source": "aviasales", "dest": dest, "price": round(price),
        "dep": dep.isoformat(), "dep_time": t["departure_at"][11:16],
        "ret": ret.isoformat(), "ret_time": t["return_at"][11:16],
        "airline": t.get("airline", ""), "flight": f'{t.get("airline", "")}{t.get("flight_number", "")}',
        "link": "https://www.aviasales.com" + t["link"] if t.get("link") else "https://www.aviasales.com",
    }


# ---------- 來源 2：Google Flights ----------
GF_CACHE_TTL = int(os.environ.get("GF_CACHE_HOURS", "6")) * 3600     # 同一組查詢結果共用多久
ROUTE_TTL = 24 * 3600                                                # 「這條航線有沒有直飛」記多久
PROBE_TRIPS = 2                                                      # 每條航線先試查幾趟
_gf_cache = {}      # (origin, dest, dep, ret) -> (時間, [raw])
_route_cache = {}   # (origin, dest, dep_wd, ret_wd) -> (時間, 有無直飛)
_cache_lock = threading.Lock()


def gf_query(origin, dep, ret, dest):
    from fast_flights import FlightData, Passengers, get_flights  # noqa: WPS433
    result = get_flights(
        flight_data=[FlightData(date=dep.isoformat(), from_airport=origin, to_airport=dest, max_stops=0),
                     FlightData(date=ret.isoformat(), from_airport=dest, to_airport=origin, max_stops=0)],
        trip="round-trip", seat="economy", passengers=Passengers(adults=1), fetch_mode="common",
    )
    return list(getattr(result, "flights", []) or [])


def is_no_result(err):
    s = str(err).lower()
    return any(h in s for h in ("no flights", "no result", "not found", "list index out of range", "nonetype"))


def gf_cached(origin, dep, ret, dest):
    with _cache_lock:
        hit = _gf_cache.get((origin, dest, dep, ret))
        if hit and time.time() - hit[0] < GF_CACHE_TTL:
            return hit[1]
    return None


def gf_fetch(origin, dep, ret, dest, query_fn, fx):
    """實際查 Google，回傳直飛航班的 raw 清單（不分價格），並存入共用快取。失敗會丟例外。"""
    raws = None
    for attempt in range(2):
        try:
            raws = []
            for f in query_fn(origin, dep, ret, dest):
                if getattr(f, "stops", 0) not in (0, "0", None):
                    continue
                twd = price_to_twd(getattr(f, "price", ""), fx)
                if twd is None:
                    continue
                raws.append({"twd": round(twd), "name": getattr(f, "name", "") or "",
                             "dep_time": parse_clock(getattr(f, "departure", ""))})
            break
        except Exception as e:  # noqa: BLE001
            if is_no_result(e):
                raws = []
                break
            raws = None
            if attempt == 0:
                time.sleep(3)
    if raws is None:
        raise RuntimeError("google failed")
    with _cache_lock:
        _gf_cache[(origin, dest, dep, ret)] = (time.time(), raws)
        if len(_gf_cache) > 50000:   # 簡單防爆：清掉過期的
            now = time.time()
            for k in [k for k, v in _gf_cache.items() if now - v[0] > GF_CACHE_TTL]:
                _gf_cache.pop(k, None)
    return raws


def gf_items(raws, q, dep, ret, dest):
    text = urllib.parse.quote(f"Flights to {dest} from {q.origin} on {dep} through {ret} nonstop")
    link = f"https://www.google.com/travel/flights?q={text}&curr=TWD&hl=zh-TW"
    return [{
        "source": "google", "dest": dest, "price": r["twd"],
        "dep": dep.isoformat(), "dep_time": r["dep_time"], "ret": ret.isoformat(), "ret_time": "",
        "airline": r["name"], "flight": r["name"], "link": link,
    } for r in raws if r["twd"] < q.price_limit]


def route_known(q, dest):
    with _cache_lock:
        hit = _route_cache.get((q.origin, dest, q.dep_wd, q.ret_wd))
    if hit and time.time() - hit[0] < ROUTE_TTL:
        return hit[1]
    return None


def route_set(q, dest, alive):
    with _cache_lock:
        _route_cache[(q.origin, dest, q.dep_wd, q.ret_wd)] = (time.time(), alive)


# ---------- 執行 ----------
def run_search(q, job, tp_fetch_fn=tp_fetch, gf_query_fn=gf_query):
    """job 是 dict，會即時更新 progress / results / notes，給網頁輪詢。"""
    trips = q.trips()
    trip_set = set(trips)
    best = {}
    lock = threading.Lock()
    tp_alive, tp_seen = set(), set()     # Aviasales 看到有直飛的目的地 / (目的地, 去程日)

    def add(item):
        if not item:
            return
        k = (item["dest"], item["dep"])
        with lock:
            if k not in best or item["price"] < best[k]["price"]:
                best[k] = item
                job["results"] = sorted(best.values(), key=lambda x: x["price"])

    def tick(n=1):
        with lock:
            job["done"] += n

    tp_list = tp_tasks(q) if q.use_tp else []
    if q.use_tp and not TP_TOKEN:
        job["notes"].append("伺服器沒有設定 Aviasales token，已略過 Aviasales。")
        tp_list = []
    gf_est = min(len(trips) * len(q.dests), GF_MAX_QUERIES) if q.use_gf else 0
    job["total"] = len(tp_list) + gf_est
    job["done"] = 0

    # ---- Aviasales ----
    if tp_list:
        job["stage"] = "查詢 Aviasales 快取"
        tp_err = 0
        with ThreadPoolExecutor(TP_WORKERS) as ex:
            futs = [ex.submit(tp_fetch_fn, q.origin, p[0], p[1], dest) for p, dest in tp_list]
            for fu in as_completed(futs):
                try:
                    for t in fu.result():
                        d = t.get("destination_airport") or t.get("destination")
                        if d in q.dests and not t.get("transfers") and not t.get("return_transfers") \
                                and (not t.get("origin_airport") or t["origin_airport"] == q.origin):
                            tp_alive.add(d)
                            tp_seen.add((d, (t.get("departure_at") or "")[:10]))
                        add(tp_normalize(t, q, trip_set))
                except Exception:  # noqa: BLE001
                    tp_err += 1
                tick()
        if tp_err:
            job["notes"].append(f"Aviasales 有 {tp_err} 次查詢失敗，結果可能不完整。")

    if not q.use_gf:
        return finish(job, best)

    # ---- Google Flights ----
    fx = load_fx()
    budget = [GF_MAX_QUERIES]
    stats = {"net": 0, "cache": 0, "err": 0}

    def run_tasks(tasks):
        """先用快取，再用剩餘額度實際查詢；回傳 {(dep, dest): raws or None}。"""
        out, todo = {}, []
        for dep, ret, dest in tasks:
            raws = gf_cached(q.origin, dep, ret, dest)
            if raws is not None:
                out[(dep, dest)] = raws
                stats["cache"] += 1
                for it in gf_items(raws, q, dep, ret, dest):
                    add(it)
            else:
                todo.append((dep, ret, dest))
        todo, skipped = todo[:budget[0]], todo[budget[0]:]
        budget[0] -= len(todo)

        def one(t):
            dep, ret, dest = t
            return t, gf_fetch(q.origin, dep, ret, dest, gf_query_fn, fx)

        with ThreadPoolExecutor(GF_WORKERS) as ex:
            futs = [ex.submit(one, t) for t in todo]
            for fu in as_completed(futs):
                try:
                    (dep, ret, dest), raws = fu.result()
                    out[(dep, dest)] = raws
                    for it in gf_items(raws, q, dep, ret, dest):
                        add(it)
                except Exception:  # noqa: BLE001
                    stats["err"] += 1
                stats["net"] += 1
                tick()
        return out, skipped

    # 1) 篩航線：Aviasales 有看到直飛、或 24 小時內確認過的，就不用試查
    job["stage"] = "確認哪些航線有直飛"
    alive, dead, unknown = [], [], []
    for dest in q.dests:
        known = route_known(q, dest)
        if dest in tp_alive or known is True:
            alive.append(dest)
        elif known is False:
            dead.append(dest)
        else:
            unknown.append(dest)
    probe_tasks = [(d, r, dest) for dest in unknown for d, r in trips[:PROBE_TRIPS]]
    probe_out, _ = run_tasks(probe_tasks)
    for dest in unknown:
        res = [probe_out.get((d, dest)) for d, _ in trips[:PROBE_TRIPS]]
        if any(res):                       # 有任何直飛航班
            alive.append(dest)
            route_set(q, dest, True)
        elif all(r == [] for r in res):    # 每趟都確定沒有直飛
            dead.append(dest)
            route_set(q, dest, False)
        else:                              # 查詢失敗，保守視為可能有
            alive.append(dest)

    # 2) 正式查詢：依日期由近到遠，同一天的目的地全部查完才換下一天（查到的範圍是連續區間）
    probed = {(d, dest) for d, _r, dest in probe_tasks}
    main = [(d, r, dest) for d, r in trips for dest in alive if (d, dest) not in probed]
    main.sort(key=lambda t: (t[0], t[2]))
    uncached = sum(1 for d, r, dest in main if gf_cached(q.origin, d, r, dest) is None)
    job["total"] = len(tp_list) + stats["net"] + min(uncached, budget[0])
    job["stage"] = "查詢 Google Flights（較慢）"
    _, skipped = run_tasks(main)

    # 本次 Google 查詢涵蓋的出發日區間
    deps = [d for d, _ in trips]
    if skipped and alive:
        nxt = min(t[0] for t in skipped)
        done_deps = [d for d in deps if d < nxt]
        job["coverage"] = {"from": deps[0].isoformat(), "to": done_deps[-1].isoformat() if done_deps else None,
                           "next": nxt.isoformat(), "end": deps[-1].isoformat(), "complete": False}
    else:
        job["coverage"] = {"from": deps[0].isoformat(), "to": deps[-1].isoformat(), "next": None,
                           "end": deps[-1].isoformat(), "complete": True}

    # 說明
    if dead:
        job["notes"].append("這些目的地在你選的星期沒有直飛，已略過："
                            + "、".join(f"{AIRPORT_NAME.get(d, d)}" for d in dead))
    if stats["cache"]:
        job["notes"].append(f"Google 有 {stats['cache']} 組直接使用 {GF_CACHE_TTL // 3600} 小時內其他人查過的結果。")
    if skipped:
        lo, hi = min(t[0] for t in skipped), max(t[0] for t in skipped)
        job["notes"].append(f"Google 已達單次上限 {GF_MAX_QUERIES} 次，還有 {len(skipped)} 組沒查（{lo} ～ {hi} 之間的部分日期，"
                            f"已優先查 Aviasales 沒有資料的日期）。再按一次查詢會接著查剩下的，查過的會直接從快取帶出。")
    if stats["err"]:
        job["notes"].append(f"Google 有 {stats['err']} 次查詢失敗（可能被暫時限速），結果可能不完整。")
    return finish(job, best)


def finish(job, best):
    job["results"] = sorted(best.values(), key=lambda x: x["price"])
    job["done"] = job["total"] = max(job["total"], job["done"])
    job["stage"] = "完成"
    job["status"] = "done"
