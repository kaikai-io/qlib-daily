#!/usr/bin/env python3
"""
邮件推送脚本: 读取 smtp_config.json, 把 pipeline 产物 (pred top-50 + equity 图 + 回测指标) 发到邮箱.

用法: python3 send_report.py <output_dir> <metrics_dict_json>

output_dir: /private/tmp/qlib_work/output/  (含 pred_top50_*.csv + equity_*.png)
metrics:    从 pipeline 传入的 JSON 字符串, 含 IC/RankIC/净值/年化/回撤等
"""
import sys, os, json, smtplib, glob, mimetypes
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
from email.header import Header
from datetime import datetime, date

CONFIG_PATH = os.environ.get("QLIB_CONFIG_PATH", "smtp_config.json")


def load_config():
    if not os.path.exists(CONFIG_PATH):
        print(f"[send_report] ❌ 找不到配置 {CONFIG_PATH}")
        return None
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    if "在此处填入" in cfg.get("auth_code", ""):
        print(f"[send_report] ⚠️  SMTP 授权码未配置, 跳过发送")
        print(f"[send_report]   请到 QQ邮箱 设置 → 账户 → 开启 SMTP → 获取授权码, 填入 {CONFIG_PATH}")
        return None
    return cfg


def find_latest(output_dir, pattern):
    files = sorted(glob.glob(os.path.join(output_dir, pattern)), key=os.path.getmtime, reverse=True)
    return files[0] if files else None


def attach_file(msg, filepath):
    with open(filepath, "rb") as f:
        ctype, encoding = mimetypes.guess_type(filepath)
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        part = MIMEBase(maintype, subtype)
        part.set_payload(f.read())
        encoders.encode_base64(part)
        filename = os.path.basename(filepath)
        part.add_header("Content-Disposition", f'attachment; filename="{filename}"')
        msg.attach(part)


def build_sector_html(output_dir):
    """读 enrich_report 生成的 industry CSV, 展示日/周/月热度 Top-10"""
    import pandas as pd
    import glob

    html_parts = []
    periods = [("日", "今日预测 (1天)"), ("周", "近5日预测 (周)"), ("月", "近20日预测 (月)")]

    for key, label in periods:
        files = sorted(glob.glob(os.path.join(output_dir, f"industry_{key}_*.csv")), key=os.path.getmtime, reverse=True)
        if not files:
            continue
        df = pd.read_csv(files[0], nrows=10)

        rows = ""
        ind_col = "行业" if "行业" in df.columns else "板块"
        for _, r in df.iterrows():
            z = r["热度"]
            if z >= 58:
                bg = "#fdecea"; fg = "#c0392b"
            elif z >= 53:
                bg = "#fef9e7"; fg = "#b7950b"
            elif z >= 48:
                bg = "#f4f6f7"; fg = "#566573"
            else:
                bg = "#eafaf1"; fg = "#239b56"
            rows += f"""
            <tr>
                <td style="padding:6px 10px; border-bottom:1px solid #ecf0f1; font-weight:bold;">{r[ind_col]}</td>
                <td style="padding:6px 10px; border-bottom:1px solid #ecf0f1; text-align:center; color:#7f8c8d;">{r['成分数']}</td>
                <td style="padding:6px 10px; border-bottom:1px solid #ecf0f1; text-align:center;">{r['预测均分']}</td>
                <td style="padding:6px 10px; border-bottom:1px solid #ecf0f1; text-align:center; background:{bg}; color:{fg}; font-weight:bold;">{r['热度']} ({r['等级']})</td>
            </tr>"""

        html_parts.append(f"""
        <div style="margin-bottom: 18px;">
            <h4 style="color:#2c3e50; margin:0 0 8px 0;">📊 {label}</h4>
            <table style="width:100%; border-collapse:collapse; font-size:13px;">
                <tr style="background:#f8f9fa;">
                    <th style="padding:6px 10px; text-align:left; border-bottom:2px solid #34495e;">行业</th>
                    <th style="padding:6px 10px; text-align:center; border-bottom:2px solid #34495e;">成分数</th>
                    <th style="padding:6px 10px; text-align:center; border-bottom:2px solid #34495e;">预测均分</th>
                    <th style="padding:6px 10px; text-align:center; border-bottom:2px solid #34495e;">热度 (越高越看好)</th>
                </tr>
                {rows}
            </table>
        </div>
        """)

    return "\n".join(html_parts)


def build_html_body(metrics, pred_csv, sector_html=""):
    """构建漂亮的 HTML 邮件正文"""
    # Top-50 表格
    table_rows = ""
    if pred_csv and os.path.exists(pred_csv):
        import pandas as pd
        df = pd.read_csv(pred_csv, nrows=50)
        # 如果是 enriched 版 (含名字和预测参考)
        if "名称" in df.columns:
            table_rows = df.to_html(index=False, float_format=lambda x: f"{x:.4f}")
        else:
            table_rows = df.to_html(index=False, float_format=lambda x: f"{x:.4f}")

    # 指标卡片
    m = metrics or {}
    ic = m.get("IC", "N/A")
    ric = m.get("Rank IC", "N/A")
    ic_val = f"{float(ic):.4f}" if ic != "N/A" else ic
    ric_val = f"{float(ric):.4f}" if ric != "N/A" else ric

    date_str = date.today().isoformat()
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; max-width: 820px; margin: 0 auto; padding: 20px;">
        <h2 style="color: #e74c3c; border-bottom: 3px solid #e74c3c; padding-bottom: 8px;">📈 Qlib 每日推演报告 · {date_str}</h2>

        <div style="display: flex; gap: 12px; margin: 18px 0;">
            <div style="flex: 1; background: linear-gradient(135deg,#e74c3c,#c0392b); color:white; padding:14px; border-radius:10px;">
                <div style="font-size:12px; opacity:0.8;">IC</div>
                <div style="font-size:22px; font-weight:bold;">{ic_val}</div>
            </div>
            <div style="flex: 1; background: linear-gradient(135deg,#2980b9,#2471a3); color:white; padding:14px; border-radius:10px;">
                <div style="font-size:12px; opacity:0.8;">Rank IC</div>
                <div style="font-size:22px; font-weight:bold;">{ric_val}</div>
            </div>
            <div style="flex: 1; background: linear-gradient(135deg,#27ae60,#1e8449); color:white; padding:14px; border-radius:10px;">
                <div style="font-size:12px; opacity:0.8;">策略净值</div>
                <div style="font-size:22px; font-weight:bold;">{m.get('cum_return', 'N/A')}</div>
            </div>
        </div>

        <table style="width:100%; border-collapse:collapse; margin:16px 0;">
            <tr><td style="padding:6px 12px; border:1px solid #ddd; background:#f8f9fa; width:35%;">年化收益率</td><td style="padding:6px 12px; border:1px solid #ddd;">{m.get('ann_ret', 'N/A')}</td></tr>
            <tr><td style="padding:6px 12px; border:1px solid #ddd; background:#f8f9fa;">最大回撤</td><td style="padding:6px 12px; border:1px solid #ddd;">{m.get('max_dd', 'N/A')}</td></tr>
            <tr><td style="padding:6px 12px; border:1px solid #ddd; background:#f8f9fa;">回测区间</td><td style="padding:6px 12px; border:1px solid #ddd;">{m.get('backtest_range', 'N/A')}</td></tr>
            <tr><td style="padding:6px 12px; border:1px solid #ddd; background:#f8f9fa;">测试天数</td><td style="padding:6px 12px; border:1px solid #ddd;">{m.get('test_days', 'N/A')} 个交易日</td></tr>
            <tr><td style="padding:6px 12px; border:1px solid #ddd; background:#f8f9fa;">超额收益 (vs CSI300)</td><td style="padding:6px 12px; border:1px solid #ddd;">{m.get('excess_ret', 'N/A')}</td></tr>
        </table>

        <h3 style="color:#2c3e50; margin-top:28px;">🔥 行业预测热度 (东方财富 90 行业分类)</h3>
        {sector_html or '<p style="color:#95a5a6;">暂无行业数据 (需要先跑 enrich_report.py)</p>'}

        <h3 style="color:#2c3e50; margin-top:28px;">🎯 今日 Top-50 选股 (带名字+现价+预测参考)</h3>
        <div style="max-height: 480px; overflow-y: auto; border: 1px solid #ecf0f1; border-radius: 8px;">
            {table_rows or '<p style="color:#95a5a6;">暂无选股数据</p>'}
        </div>

        <div style="margin-top:24px; padding:12px; background:#f8f9fa; border-radius:8px; font-size:12px; color:#7f8c8d;">
            <p>📎 净值曲线图和完整 CSV 请查看邮件附件。</p>
            <p>🔧 模型: LightGBM (Alpha158) | 策略: TopkDropout (top50, n_drop=5) | 数据源: Sina 免费接口</p>
            <p>⚠️ 预测参考 = score × 10-15% 的估算范围, 非真实价格预测; 板块热度 50 为中性, >53 看好, >58 强看好</p>
        </div>
    </div>
    """
    return html


def send_email(cfg, subject, html_body, attachments):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = cfg["sender"]
    msg["To"] = ", ".join(cfg["receivers"])

    msg.attach(MIMEText(html_body, "html", "utf-8"))

    for f in attachments:
        if f and os.path.exists(f):
            attach_file(msg, f)

    if cfg.get("use_ssl", True):
        server = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"], timeout=30)
    else:
        server = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=30)
        server.starttls()

    server.login(cfg["sender"], cfg["auth_code"])
    server.sendmail(cfg["sender"], cfg["receivers"], msg.as_string())
    server.quit()
    return True


def main():
    if len(sys.argv) < 3:
        print("Usage: send_report.py <output_dir> <metrics_json>")
        sys.exit(1)

    output_dir = sys.argv[1]
    try:
        metrics = json.loads(sys.argv[2])
    except Exception:
        metrics = {}

    cfg = load_config()
    if cfg is None:
        sys.exit(0)

    # 找产物
    pred_csv = find_latest(output_dir, "pred_top50_*.csv")
    equity_png = find_latest(output_dir, "equity_*.png")

    if not pred_csv and not equity_png:
        print("[send_report] ⚠️  output 目录为空, 跳过邮件")
        sys.exit(0)

    # 构建邮件
    today = date.today().isoformat()
    subject = f"{cfg.get('subject_prefix','')} {today} | IC={metrics.get('IC','?')} | Top50={pred_csv.split('_')[-1].replace('.csv','') if pred_csv else '?'}"

    sector_html = build_sector_html(output_dir)
    html = build_html_body(metrics, pred_csv, sector_html)
    atts = [f for f in [pred_csv, equity_png] if f]

    try:
        send_email(cfg, subject, html, atts)
        print(f"[send_report] ✅ 邮件已发送 → {cfg['receivers']}")
        print(f"[send_report]   subject: {subject}")
        print(f"[send_report]   attachments: {[os.path.basename(a) for a in atts]}")
    except smtplib.SMTPAuthenticationError as e:
        print(f"[send_report] ❌ SMTP 认证失败 (可能是授权码不对): {e}")
        sys.exit(1)
    except Exception as e:
        print(f"[send_report] ❌ 发送失败: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
