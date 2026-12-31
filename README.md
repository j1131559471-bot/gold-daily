# 每日黄金资讯

独立黄金资讯小站：上海金 Au99.99 / 伦敦金 / 纽约期金实时价、AI 每日行情分析、
月内区间与近 7 日走势、今日核心数据、品牌金价 / 银行金条 / 回收测算参考。
零依赖 Python 标准库，数据来自 goldauprice.com 公开行情接口
（备用 Yahoo Finance / 新浪财经），品牌/金条/回收为联动测算参考价。

推送不在本应用里发：Altare 简报站每天 09:10 北京时间抓本应用的
`/api/gold` 发一条 Bark（分组「每日黄金」），点开进本页面。

## cloady 建应用步骤（King 操作）

1. cloady 控制台 → 当前工作区 → 新建应用 → 从 GitHub 仓库导入
   `j1131559471-bot/gold-daily`（Dockerfile 部署）。
2. 环境变量填两个：
   - `PORT=3000`（cloady 转发 3000 端口，必须填）
   - `AI_KEY=` 你 AI 网关的 `GATEWAY_TOKEN` 值（AI 分析走网关 DeepSeek；
     不填也能跑，AI 分析降级为数据摘要文字）
3. 部署后打开应用域名确认页面有真实价格，记下域名。
4. 去 Altare 简报站应用的环境变量里加：
   - `GOLD_SITE_URL=https://<黄金站域名>`（不要带末尾斜杠）
   保存后 Altare 应用重启，第二天 09:10 起每天自动推黄金 Bark；
   不填这个变量则不推独立黄金条（09:00 简报里的黄金模块照常）。

可选环境变量：`AI_BASE_URL`（默认你的 cloady AI 网关 /v1）、
`AI_MODEL`（默认 DeepSeek-V4.1-Flash）、`DATA_DIR`（默认 ./data）。

## 接口

- `GET /` 黄金资讯页面
- `GET /api/gold` JSON 摘要（大价格、涨跌、AI 分析要点、数据时间等，供 Altare 推送抓取）
- `GET /health` 健康检查

## 成本

cloady 免费档/试用内小应用，与 AI 网关合计不超工作区限额；
AI 分析每天 1 次调用走网关 DeepSeek 免费额度；行情接口免费低频抓取（60 秒缓存）。
