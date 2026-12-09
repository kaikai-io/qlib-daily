#!/usr/bin/env python3
"""
每日增量更新：从 Sina 拉最新数据 → 更新 calendar/instruments → 追加 bin。

用法: python3 daily_increment.py
输出: 更新后的 /private/tmp/cn_work_v3/，+ 日志到 /private/tmp/daily_update.log
"""
import os, sys, json, time, urllib.request, concurrent.futures, logging
import numpy as np
from datetime import datetime, timedelta

DATA_DIR = os.environ.get("QLIB_DATA_DIR", "/private/tmp/cn_work_v3")
FEAT_DIR = f"{DATA_DIR}/features"
CAL_PATH = f"{DATA_DIR}/calendars/day.txt"
INST_DIR = f"{DATA_DIR}/instruments"
BIN_COLS = ["open", "high", "low", "close", "volume", "change", "factor"]
LOG_PATH = os.environ.get("QLIB_LOG", f"{DATA_DIR}/update.log")

# ---- logging ----
os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(LOG_PATH, mode="a"), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger()

def fetch_sina(ticker, datalen=5):
    """从 Sina 拉最近 datalen 条 K 线"""
    url = f"http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol={ticker}&scale=240&ma=no&datalen={datalen}"
    for a in range(3):
        try:
            req = urllib.request.Request(url, headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=15).read()
            return (ticker, json.loads(raw.decode("gbk", errors="replace")))
        except Exception as e:
            time.sleep(0.5 * (a + 1))
    return (ticker, None)


def load_calendar():
    with open(CAL_PATH) as f:
        return [l.strip() for l in f if l.strip()]


def save_calendar(cal):
    cal_sorted = sorted(set(cal))
    with open(CAL_PATH, "w") as f:
        f.write("\n".join(cal_sorted) + "\n")
    return cal_sorted


def update_instruments(end_date):
    """把所有 instruments 文件的 end_date 改到最新"""
    for fname in ["all.txt", "csi300.txt", "csi500.txt", "csi100.txt"]:
        path = os.path.join(INST_DIR, fname)
        if not os.path.exists(path): continue
        lines = []
        with open(path) as f:
            for line in f:
                parts = line.strip().split("\t")
                if len(parts) >= 3:
                    parts[2] = end_date
                    lines.append("\t".join(parts))
                elif line.strip():
                    lines.append(line.strip())
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        log.info(f"  instruments/{fname}: end_date → {end_date}")


def append_ticker(ticker, smap, CAL_LEN, calendar):
    """对单个 ticker 追加新行"""
    td = f"{FEAT_DIR}/{ticker}"
    paths = {c: f"{td}/{c}.day.bin" for c in BIN_COLS}
    if not all(os.path.exists(p) for p in paths.values()):
        return ("skip_missing", None, None)

    raw = {c: np.fromfile(paths[c], dtype="<f4") for c in BIN_COLS}
    for c in BIN_COLS:
        if len(raw[c]) < 2: return ("skip_short", None, None)

    di = int(raw["close"][0])
    old = {c: raw[c][1:] for c in BIN_COLS}
    n_old = len(old["close"])
    last_idx = di + n_old - 1
    # 自检: di 必须落在 calendar 合理范围内, 否则说明 bin 头部不是日历索引
    if not (0 <= di < CAL_LEN) or not (0 <= last_idx < CAL_LEN):
        return ("bad_di", di, CAL_LEN)
    if last_idx >= CAL_LEN - 1:
        return ("skip_full", last_idx, CAL_LEN)

    last_date = calendar[last_idx]

    # 找 anchor: 双向搜索不设上限 (最坏 ~1.4ms/只)
    anchor_date = None
    anchor_idx = None
    if last_date in smap:
        anchor_date = last_date
        anchor_idx = last_idx
    else:
        # 小窗口优先 (绝大多数股票命中这里)
        for off in range(-5, 8):
            idx = last_idx + off
            if 0 <= idx < CAL_LEN and calendar[idx] in smap:
                anchor_date = calendar[idx]
                anchor_idx = idx
                break
        # 兜底: 以 last_idx 为中心向两侧逐位扩, 直到扫完整个 calendar
        if anchor_date is None:
            for span in range(1, CAL_LEN):
                hit = False
                for idx in (last_idx - span, last_idx + span):
                    if 0 <= idx < CAL_LEN and calendar[idx] in smap:
                        anchor_date = calendar[idx]
                        anchor_idx = idx
                        hit = True
                        break
                if hit:
                    break
    if anchor_date is None:
        return ("no_anchor", last_date, None)

    # 锚点只用来取 scale 参考价, 绝不动 last_idx (否则追加起点会跳到锚点, 永远补不上中间的空洞)
    anchor_c = float(smap[anchor_date]["close"])
    if anchor_c <= 0:
        return ("bad_anchor", None, None)

    # scale 只在 bin 末尾与锚点相邻时才可信; 空档过大(如停更数月)说明中间缺数据,
    # 用 6 年前的旧价算比例会产生离谱价格, 此时不缩放
    gap_positions = abs(anchor_idx - last_idx)
    if gap_positions <= 30:
        scale = float(old["close"][-1]) / anchor_c
        if not (0.01 < scale < 1000):
            scale = 1.0
    else:
        scale = 1.0
        log.info(f"  {ticker}: bin 末尾距锚点 {gap_positions} 个交易日, 跳过复权缩放(旧数据太远)")

    # 要追加的新日期
    new_start = last_idx + 1
    new_dates = calendar[new_start:CAL_LEN]
    if not new_dates:
        return ("skip_nonew", None, None)

    # 填新行
    new = {c: np.full(len(new_dates), np.nan, dtype="<f4") for c in BIN_COLS}
    filled = 0
    for i, d in enumerate(new_dates):
        sd = smap.get(d)
        if not sd: continue
        new["open"][i]   = float(sd["open"]) * scale
        new["high"][i]   = float(sd["high"]) * scale
        new["low"][i]    = float(sd["low"])  * scale
        new["close"][i]  = float(sd["close"])* scale
        new["volume"][i] = float(sd["volume"])
        new["factor"][i] = 1.0
        filled += 1

    # change: 旧值不动, 只对新行算
    prev = old["close"][-1]
    for i in range(len(new_dates)):
        cc = new["close"][i]
        if np.isfinite(cc) and np.isfinite(prev) and prev > 0:
            new["change"][i] = cc / prev - 1.0
        if np.isfinite(cc) and cc > 0: prev = cc

    # 写回 bin
    for c in BIN_COLS:
        combined = np.concatenate([old[c], new[c]])
        full = np.concatenate([[float(di)], combined]).astype("<f4")
        full.tofile(paths[c])

    return ("ok", filled, len(new_dates))


def main():
    log.info("=" * 60)
    log.info("每日增量更新启动")
    log.info(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    # ---- Step 1: 读当前 calendar ----
    old_cal = load_calendar()
    log.info(f"当前 calendar: {len(old_cal)} 天, {old_cal[0]} ~ {old_cal[-1]}")

    # ---- Step 2: 拉 Sina 新数据 (并行) ----
    tickers = sorted([t for t in os.listdir(FEAT_DIR) if os.path.isdir(f"{FEAT_DIR}/{t}")])
    log.info(f"共 {len(tickers)} ticker")

    t0 = time.time()
    cache = {}
    # datalen=10 足够覆盖 10 天增量
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        futures = {pool.submit(fetch_sina, t, 10): t for t in tickers}
        done = 0
        for fut in concurrent.futures.as_completed(futures):
            t, data = fut.result()
            cache[t] = data
            done += 1
            if done % 1000 == 0:
                log.info(f"  预取 {done}/{len(tickers)} ({done/len(tickers)*100:.0f}%)")

    ok_sina = sum(1 for v in cache.values() if v is not None)
    log.info(f"Sina 预取: {ok_sina}/{len(tickers)} 成功, 耗时 {time.time()-t0:.1f}s")

    # ---- Step 3: 收集所有新日期 ----
    new_dates_set = set()
    for t, arr in cache.items():
        if arr is None: continue
        for d in arr:
            day = d["day"]
            if day not in old_cal:
                new_dates_set.add(day)

    if not new_dates_set:
        log.info("✅ 没有新交易日, 跳过")
        return

    new_dates_sorted = sorted(new_dates_set)
    log.info(f"新交易日: {len(new_dates_sorted)} 天 → {new_dates_sorted}")

    # ---- Step 4: 更新 calendar ----
    # 只追加晚于当前 calendar 上界的日期 (过滤 Sina 返回的老数据噪声)
    old_last = old_cal[-1]
    actual_new = [d for d in new_dates_set if d > old_last]
    if actual_new:
        log.info(f"过滤后真正新增: {actual_new}")
    new_cal = save_calendar(old_cal + list(actual_new))
    log.info(f"calendar 更新: {len(old_cal)} → {len(new_cal)} 天")
    CAL_LEN = len(new_cal)
    latest_date = new_cal[-1]

    # ---- Step 5: 更新 instruments ----
    update_instruments(latest_date)

    # ---- Step 6: 串行追加 bin ----
    log.info(f"开始追加 bin (CAL_LEN={CAL_LEN})")
    t1 = time.time()
    ok_count, skip_count, err_count = 0, 0, 0
    err_reasons = {}

    for i, t in enumerate(tickers):
        arr = cache[t]
        if arr is None:
            err_count += 1; err_reasons["sina_empty"] = err_reasons.get("sina_empty", 0) + 1; continue
        smap = {d["day"]: d for d in arr}
        try:
            st, a, b = append_ticker(t, smap, CAL_LEN, new_cal)
        except Exception as e:
            st, a, b = "exception", None, str(e)[:60]
        if st == "ok":
            ok_count += 1
        elif st in ("skip_full", "skip_nonew"):
            skip_count += 1
        else:
            err_count += 1
            err_reasons[st] = err_reasons.get(st, 0) + 1
        if (i + 1) % 500 == 0:
            log.info(f"  [{i+1}/{len(tickers)}] ok={ok_count} skip={skip_count} err={err_count}")

    log.info(f"bin 追加完成: ok={ok_count}, skip={skip_count}, err={err_count} | 耗时 {time.time()-t1:.1f}s")
    if err_reasons:
        log.info(f"失败原因: {err_reasons}")
    # 诊断: 抽样打印几只失败股票的 di / last_idx / last_date, 便于定位数据格式问题
    if err_count > 0:
        log.info("--- 诊断抽样 (前 5 只异常股票) ---")
        shown = 0
        for t in tickers:
            if shown >= 5: break
            arr = cache.get(t)
            if arr is None: continue
            td = f"{FEAT_DIR}/{t}"
            cpath = f"{td}/close.day.bin"
            if not os.path.exists(cpath): continue
            try:
                raw_c = np.fromfile(cpath, dtype="<f4")
                if len(raw_c) < 2: continue
                _di = int(raw_c[0]); _n = len(raw_c) - 1; _li = _di + _n - 1
                smap_t = {d["day"]: d for d in arr}
                _ld = new_cal[_li] if 0 <= _li < CAL_LEN else "OUT_OF_RANGE"
                if _ld not in smap_t:
                    log.info(f"  {t}: di={_di}, n_old={_n}, last_idx={_li}, last_date={_ld}, sina_days={sorted(smap_t)[:2]}...{sorted(smap_t)[-2:]}")
                    shown += 1
            except Exception:
                continue

    log.info(f"✅ 数据层更新完成 → 最新日期: {latest_date}")
    log.info("=" * 60)
    return latest_date


if __name__ == "__main__":
    try:
        latest = main()
        print(f"\nLATEST_DATE={latest}")
    except Exception as e:
        log.exception("❌ 增量更新失败")
        sys.exit(1)
