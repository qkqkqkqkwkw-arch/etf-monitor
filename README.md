# ETF 投资监控台（GitHub Pages 独立 17 源 · 多页 PWA 版）

完全脱离第三方平台的纯静态 + GitHub Actions 自动化 ETF 投资监控系统，支持桌面与移动端 PWA 安装。

## 在线地址

- **汇总首页（主入口）**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/
- **10 只标的实时监控台**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/dashboard.html#quote
- **每日评分总结榜**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/summary.html
- **每日财经早报**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/dashboard.html#macro
- **硬核投资知识点库**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/dashboard.html#know
- **历史走势与每日记录**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/dashboard.html#hist
- **评分规则与持仓指南**：https://qkqkqkqkwkw-arch.github.io/etf-monitor/dashboard.html#help

## 评分权重唯一真源（`scripts/config.py`）

| 分组 | 标的 | 估值 / 位置 / 情绪 | 关键防失真细则 |
|---|---|---|---|
| A股宽基 | 沪深300、中证A500 | `55 / 30 / 15` | 中证A500 取中证官网 `000510` 官方 PE |
| 港股中概 | 中概互联、恒生科技、港股通互联网 | `55 / 30 / 15` | 港股 3 只估值分统一封顶 `80`（防价值陷阱） |
| 红利 | 红利 | `65 / 35 / 0` | 情绪权 0 返回 `None`，页面显示 `— 权0` |
| 科创50 | 科创50 | `45 / 35 / 20` | 估值闸门 PE 分位 >70% 仍独立拦停 |
| 美股 | 纳指100、标普500 | `50 / 15 / 35` | 纯实时 PE 分位 + 原生 `usNDX`/`usINX` 300 周多窗口位置分 + 纳指 VIX/VXN 均值、标普纯 VIX |
| 黄金 | 黄金 | `40 / 30 / 30` | AISC = `1785` 美元/盎司成本锚 + CFTC COMEX 黄金 COT |

## 自动同步计划

`.github/workflows/deploy.yml` 在每个交易日（周一至周五）北京时间 **06:30 / 09:45 / 11:45 / 15:20 / 16:25 / 22:30** 共 6 次自动执行：17 路公开源 + 5 路免费财经 RSS + 每日知识点 → `score_selfcheck.py check --strict` → `node --check` 语法检查 → `GITHUB_TOKEN` 自动回写 `data/*.json`（防 60 天停用）→ 部署 GitHub Pages。
