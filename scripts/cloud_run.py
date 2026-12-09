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
    env = os.environ.copy(); env["QLIB_DATA_DIR"] = str(DATA_DIR); run(f"{PY} {SCRIPTS}/daily_increment.py", env=env)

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
    # mlflow async_log 会延迟刷盘, 等够久
    log("等待 mlflow async_log 刷盘 (15s)...")
    import time; time.sleep(15)
    # 强制关掉 mlflow client 让它 flush
    try:
        import mlflow
        mlflow.end_run(status="FINISHED")
        mlflow.flush_async_logging()
    except Exception as e:
        log(f"mlflow flush: {e}")
    time.sleep(2)
    return rc

def run_enrich():
    """增强报告 (行业热度)"""
    log("=== Step 3: 增强报告 ===")
    # 调试: 看看 mlruns 里有什么
    log(f"DEBUG MLFLOW_TRACKING_URI={os.environ.get('MLFLOW_TRACKING_URI','(unset)')}")
    # 也找 mlartifacts
    for d in [MLFLOW_DIR, MLFLOW_DIR.parent / "mlartifacts", OUTPUT_DIR]:
        if d.exists():
            run(f"echo \"=== find {d} ===\" && find {d} -name '*.pkl' 2>/dev/null | head -20 && echo \"---\"")
    # Python glob 找 pred.pkl
    import glob
    found = glob.glob(str(MLFLOW_DIR) + "/**/pred.pkl", recursive=True) +             glob.glob(str(MLFLOW_DIR.parent) + "/mlartifacts/**/pred.pkl", recursive=True)
    if found:
        pred_pkl = found[0]
        log(f"✅ 找到 pred.pkl: {pred_pkl}")
    else:
        log("❌ glob 也没找到 pred.pkl")
    pred_pkl = sorted(glob.glob(f"{MLFLOW_DIR}/**/pred.pkl", recursive=True),
                      key=lambda f: os.path.getmtime(f), reverse=True)
    if not pred_pkl:
        log("没找到 pred.pkl!")
        return None
    pred_pkl = pred_pkl[0]
    env = os.environ.copy(); env["QLIB_CACHE"] = str(CACHE_DIR); run(f"{PY} {SCRIPTS}/enrich_report.py {pred_pkl} {OUTPUT_DIR} 2>&1 | tail -20", env=env)
    return pred_pkl

def run_cleanup():
    """清理 mlruns 旧 run"""
    log("=== Step 4: 清理旧 run ===")
    run(f"{PY} {SCRIPTS}/cleanup_mlruns.py {MLFLOW_DIR} 30 2>&1 | tail -5")

def send_email():
    """发邮件"""
    log("=== Step 5: 邮件推送 ===")
    # 收集 metrics (从 latest mlflow run)
    pred_pkl = sorted(glob.glob(f"{MLFLOW_DIR}/**/pred.pkl", recursive=True),
                      key=lambda f: os.path.getmtime(f), reverse=True)
    metrics = {}
    if pred_pkl:
        art_dir = pred_pkl[0].replace("/artifacts/pred.pkl", "/artifacts")
        import pickle, pandas as pd
        ana_path = os.path.join(art_dir, "sig_analysis.pkl")
        if os.path.exists(ana_path):
            ana = pd.read_pickle(ana_path)
            try:
                metrics["IC"] = round(float(ana.loc["IC", "mean"]), 4)
                metrics["RankIC"] = round(float(ana.loc["Rank IC", "mean"]), 4)
            except Exception: pass
        pa_path = os.path.join(art_dir, "portfolio_analysis", "report_normal_1day.pkl")
        if os.path.exists(pa_path):
            rpt = pd.read_pickle(pa_path)
            acc = rpt["account"] / rpt["account"].iloc[0]
            ret = (acc.iloc[-1] - 1) * 100
            ann = (ret / len(acc) * 252)
            dd = ((acc / acc.cummax()) - 1).min() * 100
            metrics["cum_ret"] = f"{ret:.1f}%"
            metrics["ann_ret"] = f"{ann:.1f}%"
            metrics["max_dd"] = f"{dd:.1f}%"
    
    smtp_config = {
        "smtp_server": "smtp.qq.com",
        "smtp_port": 465,
        "use_ssl": True,
        "username": "2486125878@qq.com",
        "auth_code": os.environ.get("SMTP_AUTH_CODE", ""),
        "send_to": os.environ.get("SEND_TO", "2486125878@qq.com"),
    }
    cfg_path = OUTPUT_DIR / "smtp_config.json"
    cfg_path.write_text(json.dumps(smtp_config))
    
    env = os.environ.copy(); env["QLIB_CONFIG_PATH"] = str(cfg_path); run(f"{PY} {SCRIPTS}/send_report.py {OUTPUT_DIR} '{json.dumps(metrics)}' 2>&1 | tail -10", env=env)

def main():
    log(f"========== 每日推演启动 ({platform.system()}) ==========")
    ensure_env()
    if not ensure_data():
        log("退出: 数据没准备好")
        return 1
    
    if not is_trading_day():
        log("今天不是交易日, 跳过")
        return 0
    
    run_increment()
    run_qrun()
    run_enrich()
    run_cleanup()
    send_email()
    
    log("========== ✅ 完成 ==========")
    log(f"产物: {OUTPUT_DIR}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
