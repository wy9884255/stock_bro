# 龙头辨识度交叉验证数据源

更新时间：2026-06-05

目标：不要只用连板高度判断龙头，而是用多源数据交叉验证“市场最高辨识度”。

## 核心验证维度

### 1. 30 日涨幅高度

用途：识别趋势龙头、20cm 龙头、科创板龙头、阶段总高度。

优先级最高。原因是龙头的本质是市场定价出来的辨识度，30 日涨幅高度能直接反映资金在一段周期里的共识。

可用来源：

- AkShare `stock_zh_a_daily`：可抓个股历史日线，本地计算 30 日涨幅。
- AkShare `stock_zh_a_hist`：东方财富历史行情接口，当前环境容易被代理拒绝，作为备用。
- 交易所行情、券商导出、通达信/同花顺导出 CSV：适合作为本地兜底。

当前本地状态：

- `stock_zh_a_daily` 可用。
- 已用于生成 `leader_recognition_last5_20260605.csv`。

## 2. 同花顺辨识度

用途：验证市场是否正在围绕某些标的形成技术/人气共振。

可用来源：

- 同花顺创新高：https://data.10jqka.com.cn/rank/cxg/
- 同花顺数据中心：https://www.10jqka.com.cn/data/
- AkShare `stock_rank_lxsz_ths`：同花顺连续上涨。
- AkShare `stock_rank_cxg_ths`：同花顺创新高。
- AkShare `stock_rank_ljqs_ths`：同花顺量价齐升。
- AkShare `stock_rank_xxtp_ths`：同花顺向上突破。

当前本地状态：

- `stock_rank_lxsz_ths` 可用。
- `stock_rank_cxg_ths` 可用。
- `stock_rank_ljqs_ths` 可用。
- `stock_rank_xxtp_ths` 可用。

注意：这些接口更多是当前榜，不是完整历史人气榜。可用于验证当前市场辨识度，但历史回放能力有限。

## 3. 东方财富人气/热度

用途：验证散户关注度、股吧热度、App 人气排名。

可用来源：

- 东方财富人气榜接口：`https://emappdata.eastmoney.com/stockrank/getAllCurrentList`
- AkShare `stock_hot_rank_em`：东方财富个股人气榜。
- AkShare `stock_hot_up_em`：东方财富人气飙升榜。
- AkShare `stock_hot_keyword_em`：东方财富热门关键词。

当前本地状态：

- `stock_hot_rank_em` 当前被代理拒绝。
- `stock_hot_up_em` 当前被代理拒绝。

接入建议：

- 保留为可选数据源。
- 网络可用时把人气排名加入辨识度评分。
- 如果接口不稳定，可用手工导出的东方财富人气榜 CSV 补录。

## 4. 雪球/百度热度

用途：验证讨论热度和搜索关注度。

可用来源：

- AkShare `stock_hot_follow_xq`：雪球关注热度。
- AkShare `stock_hot_tweet_xq`：雪球讨论热度。
- AkShare `stock_hot_deal_xq`：雪球交易热度。
- AkShare `stock_hot_search_baidu`：百度股市通热搜。

当前本地状态：

- 需要进一步确认接口参数。
- 可作为第二阶段接入，不应优先于 30 日涨幅和同花顺强势榜。

## 5. 涨停池和强势池

用途：验证短线情绪、连板高度、20cm 弹性、强势股扩散。

可用来源：

- AkShare `stock_zt_pool_em`：东方财富涨停池。
- AkShare `stock_zt_pool_strong_em`：东方财富强势股池。
- AkShare `stock_zt_pool_previous_em`：昨日涨停表现。
- AkShare `stock_zt_pool_zbgc_em`：炸板股池。

当前本地状态：

- 涨停池可用，但历史回放窗口有限。
- 强势股池可用。
- 已用于候选池生成。

## 6. 成交额和资金关注度

用途：验证容量辨识度，避免只看小票弹性。

可用来源：

- AkShare `stock_zh_a_daily`：成交额。
- AkShare 东方财富资金流向接口。
- 同花顺量价齐升榜。
- 券商/通达信导出成交额排名。

建议指标：

- 30 日涨幅排名。
- 当日成交额排名。
- 近 5 日成交额均值。
- 是否在同花顺量价齐升榜。
- 是否在涨停池/强势池。

## 建议评分框架

龙头辨识度分数：

```text
辨识度分数 =
  30 日涨幅分位权重 50%
  + 同花顺强势/创新高/连续上涨共振 20%
  + 人气热榜/讨论热度 15%
  + 连板高度/涨停池 10%
  + 成交额/容量 5%
```

短线情绪很强时，可以提高连板高度权重；趋势行情很强时，提高 30 日涨幅和成交额权重。

## 当前结论的交叉验证建议

对 `688146 中船特气`、`920725 惠丰钻石`、`603045 福达合金`、`600367 红星发展`、`301188 力诺药包` 这类 30 日涨幅高度标的，后续应该逐一验证：

- 是否进入同花顺连续上涨、创新高、量价齐升、向上突破榜。
- 是否进入东方财富人气榜或人气飙升榜。
- 是否保持 30 日涨幅前排。
- 是否保持成交额放大。
- 次日是否有开盘溢价和收盘正反馈。

