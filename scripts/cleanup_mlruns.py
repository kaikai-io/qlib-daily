#!/usr/bin/env python3
"""清理 MLflow mlruns: 保留每个 experiment 最近 K 个 run, 删除更早的.

用法: python3 cleanup_mlruns.py <mlruns_dir> [keep=30]
"""
import sys, os, json, glob, shutil

def cleanup(mlruns_dir, keep=30):
    removed = 0
    for exp_dir in sorted(glob.glob(os.path.join(mlruns_dir, "*"))):
        if not os.path.isdir(exp_dir): continue
        meta = os.path.join(exp_dir, "meta.yaml")
        if not os.path.exists(meta): continue
        # 跳过 root 0
        if os.path.basename(exp_dir) == "0": continue

        runs = []
        for run_id in os.listdir(exp_dir):
            run_path = os.path.join(exp_dir, run_id)
            if not os.path.isdir(run_path): continue
            run_meta = os.path.join(run_path, "meta.yaml")
            if not os.path.exists(run_meta): continue
            with open(run_meta) as f:
                for line in f:
                    if line.startswith("start_time:"):
                        ts = float(line.split(":",1)[1].strip())/1000
                        break
                else:
                    ts = 0
            runs.append((ts, run_id, run_path))

        runs.sort(key=lambda x: x[0], reverse=True)
        for ts, rid, rpath in runs[keep:]:
            shutil.rmtree(rpath, ignore_errors=True)
            removed += 1

    print(f"[cleanup] 清理完成: 删除 {removed} 个旧 run (每个 exp 保留最近 {keep})")
    return removed

if __name__ == "__main__":
    mlruns = sys.argv[1] if len(sys.argv) > 1 else "/private/tmp/qlib_work/mlruns"
    keep = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    cleanup(mlruns, keep)
