#!/usr/bin/env python3
"""
GitHub Actions 入口 — 每日推演流水线

用法: python3 cloud_run.py
环境变量 (GitHub Secrets):
  QLIB_DATA_URL   — cn_work_v3.tar.gz 下载地址 (放在 GitHub Release)
  SMTP_AUTH_CODE  — QQ 邮箱 SMTP 授权码
  SEND_TO         — 收件邮箱
  FORCE_RETRAIN   — 设为 1 强制全量训练 (默认每周一自动全量)
"""
import os, sys, json, subprocess, time, shutil, glob, re, platform
from pathlib import Path
from datetime import datetime

# ============ 路径 ============
HOME = Path.home()
BASE = HOME / "qlib_work"
DATA_DIR = BASE / "cn_work_v3"
MLFLOW_DIR = BASE / "mlruns"
OUTPUT_DIR = BASE / "output"
CACHE_DIR = BASE / "cache"
SCRIPTS = Path(__file__).parent
PY_DEPS = BASE / "pydeps"

VENV = BASE / "venv"
PY = VENV / "bin" / "python3"

# ============ 辅助 ============
def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)

def run(cmd, **kw):
    log(f"$ {cmd}")
    r = subprocess.run(cmd, shell=True, check=False, **kw)
    if r.returncode != 0:
        log(f"  ✗ exit={r.returncode}")
    return r.returncode == 0

def ensure_qlib_init():
    """初始化 qlib"""
    os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
    os.environ["MLFLOW_TRACKING_URI"] = f"file://{MLFLOW_DIR}"
    sys.path.insert(0, str(CACHE_DIR))
    import qlib
    qlib.init(provider_uri=str(DATA_DIR), region="cn")

# ============ 安装 ============
def ensure_env():
    """创建 venv + 装依赖 (cache 命中就跳过)"""
    if not VENV.exists():
        log("创建 venv ...")
        run(f"python3 -m venv {VENV}")
    
    if platform.system() == "Darwin":
        run("brew list libomp >/dev/null 2>&1 || brew install libomp -q 2>&1 | tail -3")

    marker = VENV / ".deps_ok"
    if not marker.exists():
        log("安装依赖 (pyqlib, lightgbm, pandas, mlflow, chinese_calendar, akshare) ...")
        run(f"{PY} -m pip install --upgrade pip -q")
        run(f"{PY} -m pip install pyqlib lightgbm pandas mlflow chinese_calendar akshare matplotlib -q 2>&1 | tail -5")
        marker.write_text("ok")
    
    MLFLOW_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    log(f"环境 OK: {PY}")

# ============ 数据 ============
def ensure_data():
    """确保 cn_work_v3 存在 (cache 命中就有)"""
    if (DATA_DIR / "instruments" / "all.txt").exists():
        log(f"数据 OK: {DATA_DIR}")
        return True
    
    url = os.environ.get("QLIB_DATA_URL", "")
    if not url:
        log("⚠️ 没有设置 QLIB_DATA_URL, 跳过取数")
        return False
    
    log(f"下载 cn_work_v3 ...")
    os.chdir(BASE)
    run(f"curl -sL {url} -o data.tar.gz")
    run(f"tar xzf data.tar.gz")
    # 解压后的顶层目录名可能不同, 重命名成 cn_work_v3
    import glob as _g
    dirs = [d for d in _g.glob(f"{BASE}/*") if os.path.isdir(d) and d != str(MLFLOW_DIR) and d != str(OUTPUT_DIR) and d != str(VENV) and d != str(CACHE_DIR)]
    if dirs and not DATA_DIR.exists():
        os.rename(dirs[0], DATA_DIR)
    run(f"ls -la {DATA_DIR}/ | head -5")
    return True

# ============ 交易日判断 ============
def is_trading_day():
    try:
        sys.path.insert(0, str(PY_DEPS))
        import chinese_calendar as cc
        return cc.is_trade_day(datetime.now())
    except Exception:
        wd = datetime.now().weekday()
        return wd < 5

# ============ 主流程 ============
def run_increment():
    """增量取数"""
    log("=== Step 1: 增量取数 ===")
    env = os.environ.copy(); env["QLIB_DATA_DIR"] = str(DATA_DIR)
    ok = run(f"{PY} {SCRIPTS}/daily_increment.py", env=env)
    if not ok:
        log("❌ 增量取数子进程非零退出")
    return ok

def run_qrun(force_retrain=False):
    """全量/增量训练 + 回测"""
    log("=== Step 2: qrun Alpha158 → LightGBM → Backtest ===")
    
    # 动态生成 YAML (sed 替换 end_time)
    yaml_src = SCRIPTS / "workflow_alpha158.yaml"
    with open(yaml_src) as f:
        yaml_text = f.read()
    
    # 找到最新日期 (用 calendar)
    cal = DATA_DIR / "calendars" / "day.txt"
    with open(cal) as f:
        dates = [l.strip() for l in f.readlines() if l.strip()]
    latest = dates[-1]
    from datetime import date, timedelta
    backtest_end = (datetime.strptime(latest, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    
    yaml_text = yaml_text.replace("2026-12-07", latest).replace("2026-12-04", backtest_end)
    yaml_text = yaml_text.replace("/private/tmp/cn_work_v3", str(DATA_DIR))
    
    yaml_path = BASE / f"workflow_{latest}.yaml"
    with open(yaml_path, "w") as f:
        f.write(yaml_text)
    
    os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
    os.environ["MLFLOW_TRACKING_URI"] = f"file://{MLFLOW_DIR}"
    log(f"MLFLOW_TRACKING_URI = {os.environ.get('MLFLOW_TRACKING_URI')}")
    log(f"MLFLOW_DIR exists: {MLFLOW_DIR.exists()}")
    
    # 每次都全量跑 —— 不管道! 管道会让 qrun 提前退出
    env = os.environ.copy()
    run(f"echo \"MLFLOW_TRACKING_URI=$MLFLOW_TRACKING_URI\" && ls -la {MLFLOW_DIR} 2>&1 | head -5", env=env)
    # 直接跑 qrun, 等进程完全退出
    rc = run(f"{VENV}/bin/qrun {yaml_path}", env=env)
    # mlflow async_log 会延迟刷盘: 必须用 venv 里的 python 来 flush (系统 python3 没装 mlflow)
    log("用 venv python 强制 flush mlflow ...")
    flush_code = (
        "import mlflow; "
        "mlflow.end_run(status='FINISHED'); "
        "mlflow.flush_async_logging(); "
        "print('flush done')"
    )
    run(f'{PY} -c "{flush_code}"', env=env)
    return rc

# 全局缓存: Step 3 找到的 pred.pkl 路径, 供 Step 5 复用 (避免重复全盘搜索)
_PRED_PKL_PATH = None
def _find_pred_pkl():
    """多路 glob 找 pred.pkl: mlruns / mlartifacts / 仓库目录 / HOME, 取最新"""
    candidates = []
    candidates += glob.glob(f"{MLFLOW_DIR}/**/pred.pkl", recursive=True)
    candidates += glob.glob(f"{MLFLOW_DIR.parent}/mlartifacts/**/pred.pkl", recursive=True)
    # qlib 也可能把 mlruns 建在仓库目录下
    candidates += glob.glob(f"{SCRIPTS.parent}/**/pred.pkl", recursive=True)
    candidates += glob.glob(f"{HOME}/**/pred.pkl", recursive=True)
    candidates = sorted(set(candidates), key=lambda f: os.path.getmtime(f), reverse=True)
    return candidates


def run_enrich():
    """增强报告 (行业热度)"""
    global _PRED_PKL_PATH
    log("=== Step 3: 增强报告 ===")
    # mlflow 异步刷盘有延迟: 轮询等待 pred.pkl 落盘, 最多等 180s
    import time
    pred_pkl = None
    for attempt in range(1, 21):
        candidates = _find_pred_pkl()
        if candidates:
            pred_pkl = candidates[0]
            _PRED_PKL_PATH = pred_pkl
            log(f"✅ 找到 pred.pkl (第 {attempt} 次尝试): {pred_pkl}")
            break
        if attempt == 1 or attempt % 5 == 0:
            log(f"  ⏳ 第 {attempt} 次未找到 pred.pkl, 等待落盘...")
        time.sleep(3)
    if not pred_pkl:
        log("❌ 等待 60s 仍未找到 pred.pkl, 打印目录内容便于排查:")
        for d in [MLFLOW_DIR, MLFLOW_DIR.parent / "mlartifacts"]:
            if d.exists():
                run(f"find {d} -maxdepth 4 -type f 2>/dev/null | head -30")
            else:
                log(f"  目录不存在: {d}")
        return False
    env = os.environ.copy(); env["QLIB_CACHE"] = str(CACHE_DIR)
    ok = run(f"{PY} {SCRIPTS}/enrich_report.py {pred_pkl} {OUTPUT_DIR}", env=env)
    if not ok:
        log("❌ 增强报告失败")
    return ok

def run_cleanup():
    """清理 mlruns 旧 run"""
    log("=== Step 4: 清理旧 run ===")
    run(f"{PY} {SCRIPTS}/cleanup_mlruns.py {MLFLOW_DIR} 30 2>&1 | tail -5")

def _extract_metrics(pred_pkl_path):
    """用 venv python 提取 IC/收益指标 (系统 python 没装 pandas)
    自动扫描 artifacts 目录, 兼容 qlib 不同版本的产物文件名"""
    art_dir = pred_pkl_path.replace("/pred.pkl", "")
    code = f"""
import json, os, glob, pandas as pd
art_dir = r"{art_dir}"
m = {{}}
# --- IC / RankIC: 兼容 sig_analysis.pkl / indicator_analysis*.pkl ---
for cand in ["sig_analysis.pkl"] + glob.glob(os.path.join(art_dir, "indicator_analysis*.pkl")):
    ap = os.path.join(art_dir, cand)
    if not os.path.exists(ap): continue
    try:
        ana = pd.read_pickle(ap)
        # SigAnaRecord 产出是 Series(index=IC/ICIR/Rank IC...); IndicatorAnalysis 是 DataFrame
        def getv(name):
            if isinstance(ana, pd.Series):
                return float(ana[name]) if name in ana.index else None
            for col in ("mean","value"):
                if col in ana.columns and name in ana.index:
                    return float(ana.loc[name, col])
            if name in ana.index:
                v = ana.loc[name]
                return float(v.iloc[0]) if hasattr(v,'iloc') else float(v)
            return None
        ic = getv("IC"); ric = getv("Rank IC")
        if ic is not None: m["IC"] = round(ic, 4)
        if ric is not None: m["RankIC"] = round(ric, 4)
        if m.get("IC") is not None: break
    except Exception: pass
# --- 净值/年化/回撤: 兼容 portfolio_analysis/report_normal_1day.pkl / port_analysis_1day.pkl ---
pa_cands = glob.glob(os.path.join(art_dir, "portfolio_analysis", "report_normal_1day.pkl"))
pa_cands += glob.glob(os.path.join(art_dir, "port_analysis_1day.pkl"))
pa_cands += glob.glob(os.path.join(art_dir, "**", "*analysis*1day.pkl"), recursive=True)
for pp in pa_cands:
    if not os.path.exists(pp): continue
    try:
        rpt = pd.read_pickle(pp)
        if isinstance(rpt, dict) and "account" in rpt:
            acc = rpt["account"]
        elif isinstance(rpt, pd.DataFrame) and "account" in rpt.columns:
            acc = rpt["account"]
        elif isinstance(rpt, pd.Series):
            acc = rpt
        else: continue
        acc = acc.dropna()
        if len(acc) < 2: continue
        acc = acc / acc.iloc[0]
        ret = (acc.iloc[-1] - 1) * 100
        ann = (ret / len(acc) * 252)
        dd = ((acc / acc.cummax()) - 1).min() * 100
        m["cum_ret"] = f"{{ret:.1f}}%"
        m["ann_ret"] = f"{{ann:.1f}}%"
        m["max_dd"] = f"{{dd:.1f}}%"
        break
    except Exception: pass
print(json.dumps(m))
"""
    env = os.environ.copy()
    try:
        r = subprocess.run(f'{PY} -c "{code}"', shell=True, capture_output=True, text=True, env=env, timeout=120)
        out = r.stdout.strip().splitlines()
        if out:
            return json.loads(out[-1])
        if r.stderr.strip():
            log(f"  metrics stderr: {r.stderr.strip()[:200]}")
    except Exception as e:
        log(f"  提取 metrics 失败: {e}")
    return {}
def send_email():
    """发邮件"""
    log("=== Step 5: 邮件推送 ===")
    # 收集 metrics: 复用 Step 3 找到的路径, 避免重复全盘搜索卡死
    global _PRED_PKL_PATH
    pred_pkl_path = _PRED_PKL_PATH
    if not pred_pkl_path:
        log("  Step 3 未记录路径, 重新查找 (仅 glob) ...")
        c = _find_pred_pkl()
        pred_pkl_path = c[0] if c else None
    metrics = {}
    if pred_pkl_path:
        log(f"  使用 pred.pkl: {pred_pkl_path}")
        metrics = _extract_metrics(pred_pkl_path)
        log(f"  metrics: {metrics}")
    else:
        log("  ⚠️ 没找到 pred.pkl, metrics 为空")
    smtp_config = {
        "smtp_host": "smtp.qq.com",
        "smtp_port": 465,
        "use_ssl": True,
        "sender": "2486125878@qq.com",
        "auth_code": os.environ.get("SMTP_AUTH_CODE", ""),
        "receivers": [os.environ.get("SEND_TO", "2486125878@qq.com")],
    }
    cfg_path = OUTPUT_DIR / "smtp_config.json"
    cfg_path.write_text(json.dumps(smtp_config, ensure_ascii=False))
    
    env = os.environ.copy(); env["QLIB_CONFIG_PATH"] = str(cfg_path)
    ok = run(f"{PY} {SCRIPTS}/send_report.py {OUTPUT_DIR} '{json.dumps(metrics)}'", env=env)
    if not ok:
        log("❌ 邮件发送失败")
    return ok

def main():
    log(f"========== 每日推演启动 ({platform.system()}) ==========")
    ensure_env()
    if not ensure_data():
        log("退出: 数据没准备好")
        return 1
    
    if not is_trading_day():
        log("今天不是交易日, 跳过")
        return 0
    
    if not run_increment():
        log("❌ 增量取数失败, 中止")
        return 1
    if not run_qrun():
        log("❌ 训练/回测失败, 中止")
        return 1
    if not run_enrich():
        log("❌ 增强报告失败, 中止")
        return 1
    run_cleanup()
    if not send_email():
        log("❌ 邮件推送失败, 中止")
        return 1
    
    log("========== ✅ 完成 ==========")
    log(f"产物: {OUTPUT_DIR}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
