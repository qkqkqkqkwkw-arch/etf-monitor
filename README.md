# ETF 投资监控台（GitHub Pages 独立 17 源版）

完全脱离第三方平台的纯静态 + GitHub Actions 自动化 ETF 投资监控系统，涵盖 **ETF 监控台**（`index.html`）与 **ETF 总结页**（`summary.html`）。

## 在线地址

- **ETF 监控台**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/
- **ETF 总结页（评分榜）**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/summary.html

## 核心能力

- **17 路公开免费市场源**（`scripts/etf_ops.py` / 兼容入口 `scripts/sync_data.py`）：腾讯行情与前复权日/周K线、纳指100（`usNDX`）与标普500（`usINX`）独立指数分析、东财基金官方单位净值 `NAV`、蛋卷估值、中证官网 `000510`（中证A500）与 `931637`（港股通互联网）官方估值、东财中美债收益率、美国财政部 TIPS 实际利率、CBOE/Yahoo VIX & VXN、新浪全球宏观与黄金 AISC 成本锚（`1785` 美元/盎司）、Shiller CAPE、CFTC COMEX 黄金 COT（`088691`）。
- **单一真源与严格评分自检**（`scripts/config.py` + `scripts/score_selfcheck.py --strict`）：落盘前强制核验分组权重、缺分量标 `—`、档位线 `85/78/55/45`，任一不自洽即阻断发布。
- **免费公开财经 RSS 早报**（`scripts/news_rss.py`）：并发聚合 5 路公开财经 RSS（Google 财经专项/综合、FT 中文网、Investing 中文、CNBC Markets），自动去重分类，滚动保留近 14 天。
- **每日硬核知识点**（`scripts/knowledge_bank.py`）：完整保留历史 57 期，内置 32 个零重题研究生级金融/经济/行为学概念，交易日自动递增推出并注入当日实时盘面实证。
- **持仓配置**（`data/holdings.txt`）：直接在 GitHub 网页编辑 `data/holdings.txt` 即可调仓，下次 Actions 自动同步至页面「持仓总览 · 仓位红线」。

## 自动更新与运维

`.github/workflows/deploy.yml` 在每个交易日（周一至周五）北京时间 **16:15**（A/港股盘后）与 **06:30**（美股盘后）自动运行：拉取 17 源 + RSS + 知识点 → `--strict` 评分自检 → `node --check` 校验前端语法 → 使用 `GITHUB_TOKEN` 回写 `data/*.json`（防 60 天无提交自动停用定时任务）→ 部署至 GitHub Pages。也可在仓库 **Actions → Deploy ETF Monitor to GitHub Pages → Run workflow** 手动触发立即刷新。
