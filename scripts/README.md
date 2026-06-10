# 候选龙头采集脚本

脚本：

- `collect_candidate_leaders.py`
- `daily_prediction.py`

用途：

- 回看过去 N 个交易日每天的候选龙头。
- 候选来源包括连板高度、强势股池、近 30 交易日涨幅榜。
- 输出 CSV、JSON、Markdown，默认写入 `stock/cognitive-framework/data/candidate-leaders/`。

`daily_prediction.py` 用于把每日候选池转化为次日观察预测，并在第二个交易日回填真实反馈，持续校准预测性能。

## 快速运行

```powershell
python .\stock\cognitive-framework\scripts\collect_candidate_leaders.py --end-date 20260604 --trade-days 30
```

如果只想快速获取连板和强势股池，不计算全 A 近 30 交易日涨幅：

```powershell
python .\stock\cognitive-framework\scripts\collect_candidate_leaders.py --end-date 20260604 --trade-days 30 --skip-rolling-gain
```

生成当天语料锚定模板：

```powershell
python .\scripts\daily_prediction.py narrative-template --date 20260610
```

生成每日预测：

```powershell
python .\scripts\daily_prediction.py predict --date 20260610
```

第二个交易日收盘后回填反馈：

```powershell
python .\scripts\daily_prediction.py feedback --date 20260610 --end-date 20260611
```

## 输出文件

- `candidate_leaders_YYYYMMDD.csv`
- `candidate_leaders_YYYYMMDD.json`
- `candidate_leaders_YYYYMMDD.md`
- `daily_prediction_YYYYMMDD.csv`
- `daily_prediction_YYYYMMDD.md`
- `daily_prediction_feedback_YYYYMMDD.csv`
- `daily_prediction_feedback_YYYYMMDD.md`
- `prediction_performance_YYYYMMDD.csv`

## 数据源口径

- 连板高度：AkShare `stock_zt_pool_em(date=YYYYMMDD)`，来自东方财富涨停池。
- 强势股池：AkShare `stock_zt_pool_strong_em(date=YYYYMMDD)`，用于补充趋势、20cm、60 日新高等强势标的。
- 近 30 交易日涨幅榜：AkShare `stock_zh_a_hist` 抓取个股历史行情后本地计算。

同花顺热股、财联社热股目前没有在脚本中启用历史回放，因为它们公开网页/接口更多偏实时榜或需要反爬处理。脚本先保留稳定、可复跑、可追溯的数据源；如果你后面能提供固定 URL、导出的 CSV，或允许接入浏览器自动化，再把这两类热股补进同一张候选表。

## 每日预测与反馈优化口径

`daily_prediction.py` 先按以下维度给候选标的打分：

- 连板高度
- 候选来源共振
- 封板质量
- 成交额容量
- 交易制度弹性，如 20cm、科创板、北交所
- 当日涨幅强度
- 语料锚定分数

可选语料锚定文件位于：

- `data/narrative-anchors/narrative_anchors_YYYYMMDD.csv`

推荐字段：

| 字段 | 含义 |
| --- | --- |
| `code` | 股票代码 |
| `name` | 股票名称 |
| `keyword` | 锚定关键词 |
| `anchor_level` | S / A / B / C |
| `heat_score` | 热度分 0-100 |
| `strength_score` | 强度分 0-100 |
| `source_note` | 来源说明 |

第二天反馈主要看：

- 次日开盘溢价
- 次日收盘反馈
- 次日日内承接
- 高分低反馈
- 低分高反馈
- 语料热但盘面不认

## 覆盖限制

东方财富涨停池接口可能只回放最近一段时间。脚本会为每个目标交易日保留 Markdown 章节；如果接口返回空，会显示“接口无数据或无候选”，避免把数据缺口误判成当天没有龙头。

近 30 交易日涨幅榜默认需要全 A 代码表。如果当前网络或代理无法访问全 A 代码表，脚本会退回到已抓到的涨停池/强势股池候选宇宙，只计算这些候选标的的滚动涨幅。

## 速度说明

全 A 近 30 交易日涨幅计算需要抓取全部 A 股历史数据，第一次运行会比较慢。抓过的数据会缓存在：

- `stock/cognitive-framework/data/cache/`

后续同一日期区间会复用缓存。
