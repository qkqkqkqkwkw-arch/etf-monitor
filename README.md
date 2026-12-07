# ETF 监控台（GitHub Pages）

将 ETF 投资监控台（`index.html`）与 ETF 总结页（`summary.html`）部署到 GitHub Pages，并通过 GitHub Actions 定时同步底层指标表与黄金 COT 数据表，彻底规避浏览器跨域（CORS）限制。

## 在线地址

- 监控台：`https://qkqkqkqkwkw-arch.github.io/etf-monitor/`
- 总结页：`https://qkqkqkqkwkw-arch.github.io/etf-monitor/summary.html`

## 架构说明

- **页面文件**：`index.html`（监控台实时版）、`summary.html`（ETF 总结页 / 评分榜），均保留原有前端渲染与实时行情抓取逻辑（腾讯行情 / K 线 / 东财国债收益率均支持直连）。
- **数据适配层**：`db-shim.js` 替代原平台注入脚本，实现 `window.__SMART_PAGE__.database.query` 接口，直接从同源静态 JSON（`data/daily-30.json`、`data/daily.json`、`data/cot.json`）读取数据。
- **自动更新**：`.github/workflows/deploy.yml` 每天于北京时间 `00:25`、`00:50`、`06:15` 自动拉取最新数据并重新部署；也可在仓库 **Actions → Deploy ETF Monitor to GitHub Pages → Run workflow** 手动触发立即刷新。
