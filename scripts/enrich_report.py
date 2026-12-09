#!/usr/bin/env python3
"""
增强报告 v3:
1) Top-50 加真实股票名 + 当前价 + 涨跌 + 预测参考区间
2) 新浪行业板块 (84 个, 类似申万行业) 日/周/月热度
"""
import sys, os, re, json, time, urllib.request, urllib.parse
import pathlib
import pandas as pd
import numpy as np


def _default_cache_dir():
    """默认缓存目录 (延迟求值, 避免 import 时就依赖环境)"""
    return os.environ.get("QLIB_CACHE") or str(pathlib.Path(__file__).resolve().parent.parent / "cache")


# 行业映射缓存
CACHE_DIR = _default_cache_dir()
os.makedirs(CACHE_DIR, exist_ok=True)
CACHE_FILE = os.path.join(CACHE_DIR, "sina_industry_map.csv")


def fetch_name_price(tickers, batch_size=40):
    """从 Sina hq.sinajs.cn 拿名字+当前价+昨收+涨跌
    tickers: List[str] e.g. ['sh600000','sz000001']
    返回 dict: ticker → {'name','price','prev_close','change_pct'}
    """
    result = {}
    n = len(tickers)
    for i in range(0, n, batch_size):
        batch = tickers[i : i + batch_size]
        url = "https://hq.sinajs.cn/list=" + ",".join(batch)
        req = urllib.request.Request(url, headers={"Referer": "https://finance.sina.com.cn"})
        try:
            raw = urllib.request.urlopen(req, timeout=10).read()
            text = raw.decode("gbk", errors="replace")
        except Exception as e:
            print(f"  [WARN] Sina hq fetch err: {e}", file=sys.stderr)
            continue
        for line in text.strip().split("\n"):
            m = re.search(r"hq_str_(\w+)=\"([^\"]*)\"", line)
            if not m:
                continue
            sina_tk = m.group(1)
            parts = m.group(2).split(",")
            if len(parts) < 5 or not parts[0]:
                continue
            name = parts[0]
            open_p = float(parts[1]) if parts[1] else 0
            prev_close = float(parts[2]) if parts[2] else 0
            price = float(parts[3]) if parts[3] else 0
            change_pct = round((price - prev_close) / prev_close * 100, 2) if prev_close else 0
            qlib_tk = sina_tk.upper()
            result[qlib_tk] = {
                "name": name, "price": price, "prev_close": prev_close,
                "change_pct": change_pct, "open": open_p,
            }
        time.sleep(0.2)
    return result


def fetch_sina_industry_map(force_refresh=False):
    """新浪行业分类映射 (84 个行业)
    返回 dict: qlib_ticker → 行业名, 同时生成 dict: 行业名 → [tickers]
    """
    # 1) 读缓存
    if not force_refresh and os.path.exists(CACHE_FILE):
        age = time.time() - os.path.getmtime(CACHE_FILE)
        if age < 30 * 86400:
            print(f"  读缓存: {CACHE_FILE} ({age/86400:.1f} 天)")
            df = pd.read_csv(CACHE_FILE, dtype={"ticker": str})
            return dict(zip(df["ticker"], df["industry"]))

    # 2) 爬新浪行业列表
    print("  拉新浪行业列表...")
    url = "https://money.finance.sina.com.cn/q/view/newFLJK.php?param=industry"
    try:
        raw = urllib.request.urlopen(
            urllib.request.Request(url, headers={"Referer": "https://finance.sina.com.cn"}),
            timeout=15,
        ).read()
        text = raw.decode("gbk", errors="replace")
    except Exception as e:
        print(f"  [WARN] 行业列表失败: {e}")
        return {}

    # 解析 node 列表
    m = re.search(r'S_Finance_bankuai_industry\s*=\s*\{(.*?)\}', text, re.DOTALL)
    industry_nodes = []
    if m:
        for pair in re.finditer(r'"(\w+)"\s*:\s*"([^"]*)"', m.group(1)):
            node = pair.group(1)
            fields = pair.group(2).split(",")
            cn_name = fields[1] if len(fields) > 1 else node
            cnt = int(fields[2]) if len(fields) > 2 and fields[2].isdigit() else 0
            industry_nodes.append((node, cn_name, cnt))

    # 过滤太小的行业 (只有名字的 node 也有一些 cnt=3)
    industry_nodes = [(n, c, cnt) for n, c, cnt in industry_nodes if cnt >= 5]
    industry_nodes.sort(key=lambda x: x[2], reverse=True)
    print(f"  有效行业: {len(industry_nodes)}")

    # 3) 并发拉成分 (原来串行 sleep 0.15s/页, 72 行业要 10+ 分钟)
    import concurrent.futures

    def _fetch_industry(node, cn_name, cnt):
        pages = min((cnt + 99) // 100, 3)
        tickers = set()
        for p in range(1, pages + 1):
            url2 = (
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                f"Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node={node}"
            )
            data = None
            for attempt in range(3):
                try:
                    raw2 = urllib.request.urlopen(
                        urllib.request.Request(url2, headers={"Referer": "https://finance.sina.com.cn"}),
                        timeout=12,
                    ).read()
                    data = json.loads(raw2.decode("utf-8"))
                    break
                except Exception:
                    if attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
            if not isinstance(data, list) or len(data) == 0:
                break
            for row in data:
                sym = row.get("symbol", "")
                if sym:
                    tickers.add(sym.upper())
            time.sleep(0.05)
        return cn_name, tickers

    ticker_to_ind = {}
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(_fetch_industry, n, c, cnt) for n, c, cnt in industry_nodes]
        for fut in concurrent.futures.as_completed(futs):
            try:
                cn_name, tickers = fut.result()
            except Exception:
                continue
            if len(tickers) >= 3:
                for tk in tickers:
                    ticker_to_ind[tk] = cn_name
            done += 1
            if done % 20 == 0:
                print(f"  进度: {done}/{len(industry_nodes)} → 已收集 {len(ticker_to_ind)} 只")

    # 4) 写缓存
    df = pd.DataFrame([
        {"ticker": t, "industry": ind} for t, ind in ticker_to_ind.items()
    ])
    df.to_csv(CACHE_FILE, index=False, encoding="utf-8")
    print(f"  缓存 → {CACHE_FILE} ({len(df)} 只股票)")
    return ticker_to_ind


def build_industry_constituents(ticker_to_ind, tickers_of_interest):
    """从股票→行业映射, 反转成 行业→成分列表
    只保留 pred 里实际有的股票
    constituents 格式: dict industry_name → [qlib_ticker, ...]
    """
    industry_to_tickers = {}
    for tk in tickers_of_interest:
        ind = ticker_to_ind.get(tk)
        if ind:
            industry_to_tickers.setdefault(ind, []).append(tk)
    # 过滤成分太少的
    return {k: v for k, v in industry_to_tickers.items() if len(v) >= 5}


def compute_top50_enriched(pred_path, out_dir):
    """生成带名字+价格+预测参考的 Top-50"""
    pred = pd.read_pickle(pred_path)
    dates = pred.index.get_level_values("datetime")
    all_dates = sorted(dates.unique())
    last_date = all_dates[-1]

    top50 = pred[dates == last_date].sort_values("score", ascending=False).head(50)
    top50 = top50.reset_index()

    all_scores = pred["score"].values
    score_range = all_scores.max() - all_scores.min()

    sina_tickers = [r["instrument"].lower() for _, r in top50.iterrows()]
    info_map = fetch_name_price(sina_tickers)

    rows = []
    for _, r in top50.iterrows():
        tk = r["instrument"]
        sc = r["score"]
        info = info_map.get(tk, {})
        name = info.get("name", "?")
        price = info.get("price", 0)
        change = info.get("change_pct", 0)

        pct = (sc - all_scores.min()) / score_range * 100 if score_range else 50
        ref_low = round(max(-3, sc * 10 - 1), 1)
        ref_high = round(min(5, sc * 15 + 0.5), 1)

        change_str = f"+{change}" if change > 0 else f"{change}"

        rows.append({
            "代码": tk,
            "名称": name,
            "现价": price,
            "今日涨跌": f"{change_str}%",
            "模型分": round(sc, 4),
            "分位数": f"{pct:.0f}%",
            "预测参考": f"{ref_low}% ~ {ref_high}%",
        })

    df = pd.DataFrame(rows)
    date_str = str(last_date.date())
    out_csv = os.path.join(out_dir, f"pred_top50_{date_str}.csv")
    df.to_csv(out_csv, index=False, encoding="utf-8-sig")
    print(f"  Saved enriched Top-50 → {out_csv} ({len(df)} rows)")
    return df, date_str, all_scores


def compute_industry_heatmap(pred, industry_to_tickers, horizon_dates_map):
    """基于 pred 和行业成分, 计算行业热度
    industry_to_tickers: dict 行业名 → [qlib_ticker]
    返回 dict: horizon → DataFrame [行业, 成分数, 预测均分, 热度, 等级]
    """
    results = {}
    pred_copy = pred.copy()

    pred_copy["zscore"] = (
        pred_copy.groupby(level="datetime")["score"]
        .transform(lambda x: (x - x.mean()) / (x.std() or 1) * 10 + 50)
    )

    for horizon_name, start_date in horizon_dates_map.items():
        dates = pred_copy.index.get_level_values("datetime")
        sub = pred_copy[dates >= start_date]
        sub_tickers = set(sub.index.get_level_values("instrument").unique())

        rows = []
        for ind_name, cons in industry_to_tickers.items():
            avail = [c for c in cons if c in sub_tickers]
            if len(avail) < 3:
                continue
            sub2 = sub[sub.index.get_level_values("instrument").isin(avail)]
            avg_score = sub2["score"].mean()
            avg_z = sub2["zscore"].mean()

            if avg_z > 58: level = "🔥🔥🔥 强看好"
            elif avg_z > 53: level = "🔥🔥 看好"
            elif avg_z > 48: level = "🔥 中性"
            elif avg_z > 43: level = "❄️ 偏弱"
            else: level = "❄️❄️ 很弱"

            rows.append({
                "行业": ind_name,
                "成分数": len(avail),
                "预测均分": round(avg_score, 4),
                "热度": round(avg_z, 1),
                "等级": level,
            })

        if rows:
            df = pd.DataFrame(rows).sort_values("热度", ascending=False).reset_index(drop=True)
            results[horizon_name] = df
    return results


def main():
    if len(sys.argv) < 3:
        print("Usage: enrich_report.py <pred.pkl> <out_dir> [--refresh]")
        sys.exit(1)
    pred_path = sys.argv[1]
    out_dir = sys.argv[2]
    force_refresh = "--refresh" in sys.argv[3:]
    os.makedirs(out_dir, exist_ok=True)

    print("=== 1) 生成带名字+价格+预测参考的 Top-50 ===")
    top50_df, date_str, all_scores = compute_top50_enriched(pred_path, out_dir)

    print("\n=== 2) 获取新浪行业分类映射 ===")
    ticker_to_ind = fetch_sina_industry_map(force_refresh=force_refresh)
    print(f"  映射表: {len(ticker_to_ind)} 只股票")

    print("\n=== 3) 计算行业日/周/月热度 ===")
    pred = pd.read_pickle(pred_path)
    all_tickers = set(pred.index.get_level_values("instrument").unique())
    industry_to_tickers = build_industry_constituents(ticker_to_ind, all_tickers)
    print(f"  有效行业: {len(industry_to_tickers)}")

    dates = sorted(pred.index.get_level_values("datetime").unique())
    horizon_map = {
        "日": dates[-1],
        "周": dates[-5] if len(dates) >= 5 else dates[0],
        "月": dates[-20] if len(dates) >= 20 else dates[0],
    }
    heat = compute_industry_heatmap(pred, industry_to_tickers, horizon_map)

    for hz, df in heat.items():
        out = os.path.join(out_dir, f"industry_{hz}_{date_str}.csv")
        df.to_csv(out, index=False, encoding="utf-8-sig")
        print(f"\n  [{hz}] 行业热度 Top-10:")
        print(df.head(10).to_string(index=False))

    summary = {
        "date": date_str,
        "top50": top50_df.to_dict(orient="records"),
        "industries": {k: v.head(20).to_dict(orient="records") for k, v in heat.items()},
    }
    with open(os.path.join(out_dir, f"report_{date_str}.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"\n=== 完成 ===")
    print(f"Top-50 CSV → pred_top50_{date_str}.csv")
    for hz in heat:
        print(f"行业 {hz} → industry_{hz}_{date_str}.csv")
    print(f"汇总 JSON → report_{date_str}.json")


if __name__ == "__main__":
    main()
