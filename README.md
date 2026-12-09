# Qlib 每日推演 — GitHub Actions 部署指南

## 你的免费额度
- 2000 分钟/月（免费）
- macOS runner 计费 = 实际分钟 ÷ 10
- 每天跑 3-5 分钟 = 每月 ~50 分钟，用都用不完

---

## Step 1: 本地打包数据

```bash
# 打包 cn_work_v3 (481MB) 到桌面
cd /private/tmp
tar czf ~/Desktop/cn_work_v3.tar.gz cn_work_v3/

# 确认大小 ~100MB (gzip 后)
ls -lh ~/Desktop/cn_work_v3.tar.gz
```

## Step 2: 新建 GitHub Repo + 上传数据 Release

```bash
# 创建 repo
cd ~/Desktop
gh repo create qlib-daily --private --source=. 2>/dev/null || gh repo create qlib-daily --private --confirm

# 或者手动: github.com/new → Repository name: qlib-daily → Private → Create

# 上传 cn_work_v3.tar.gz 到 Release (也可以网页上传)
gh release create v1.0 ~/Desktop/cn_work_v3.tar.gz \
  --title "Initial Data" \
  --notes "cn_work_v3 with data up to 2026-12-07"
```

记下 Release 的下载地址，类似：
```
https://github.com/你的用户名/qlib-daily/releases/download/v1.0/cn_work_v3.tar.gz
```

## Step 3: 部署代码

```bash
# 把 cloud_deploy 目录传到 repo
cd /Users/hexiaokai/qlib_verify/cloud_deploy
git init
git add .
git commit -m "init: qlib daily pipeline"
git branch -M main
git remote add origin git@github.com:你的用户名/qlib-daily.git  # 或者 https://
git push -u origin main
```

## Step 4: 设置 GitHub Secrets

repo 页面 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**：

| Secret | 值 |
|---|---|
| `SMTP_AUTH_CODE` | 你的 QQ 邮箱 SMTP 授权码（QQ邮箱 → 设置 → 账户 → 开启 SMTP 后获取，**只填在 GitHub Secrets，不要写进仓库**） |
| `SEND_TO` | `2486125878@qq.com`（收件邮箱） |
| `QLIB_DATA_URL` | Step 2 记下的 Release 下载地址 |

## Step 5: 触发一次手动运行

repo 页面 → **Actions** → **Daily Qlib Pipeline** → **Run workflow** (蓝色按钮)

看日志 + 产物：
- Artifacts 标签页会有 `qlib-outputs` 和 `qlib-logs`
- 等 3-5 分钟后查收邮件

## Step 6: 自动调度

配置文件里已经写了：
```yaml
schedule:
  - cron: '30 8 * * 1-5'  # UTC 08:30 = 北京时间 16:30
```
所以**周一~周五每天下午 16:30 自动跑**。

---

## 目录结构

```
qlib-daily/
├── .github/workflows/daily.yml   ← 调度 + cache + 执行
├── scripts/
│   ├── cloud_run.py              ← 主入口 (Actions 调这个)
│   ├── workflow_alpha158.yaml     ← qlib 配置
│   ├── daily_increment.py        ← Sina 增量取数
│   ├── enrich_report.py           ← 行业热度 + 名字/价格
│   ├── send_report.py             ← 邮件推送
│   └── cleanup_mlruns.py         ← 清理旧 run
└── README.md
```

## 首次运行会做什么

1. macOS runner (免费) 创建 venv + pip install
2. cache venv → 下次 restore (几十秒)
3. 从 Release 下载 cn_work_v3.tar.gz → 解压 → cache → 下次 restore
4. 全量跑 Alpha158 → LightGBM → TopkDropout Backtest (~3 分钟)
5. 增量取 Sina 当日数据
6. 行业热度计算 + 邮件推送
7. 上传 artifacts + 清旧 run

## 以后每天自动

- venv + 数据从 cache restore（几秒钟）
- 增量取数（25 秒）
- LightGBM 重训 + 回测（~3 分钟）
- 行业热度 + 邮件推送（30 秒）
- **总计 ~4.5 分钟 = macOS 计费 0.45 分钟**
- 每月 ~50 分钟，2000 分钟用都用不完

## 常见问题

| 问题 | 解决 |
|---|---|
| 没跑起来 | Actions → Run workflow 按钮手动触发看日志 |
| cache 失效 | 手动触发 + 改 workflow cache key 加 `-v3` |
| 邮件没收到 | Secrets 里 `SMTP_AUTH_CODE` 有没有错 |
| 想强制重训 | Run workflow 里 force_retrain 填 `1` |
| cn_work_v3 更新了 | 重新打 tar.gz → 更新 Release → 改 cache key |
