# Strategy Display v1

展示契约：`strategy-display-v1`。独立于信号、角色资格、评分与排序；
不修改历史 run，不在 GET 或浏览器重算业务指标。

端点38可选 `data.display`：

```json
{
  "version": "strategy-display-v1",
  "radar": {
    "status": "available",
    "axes": [
      {"factor": "rsi14", "unit": "points", "min": "0", "max": "100"},
      {"factor": "position", "unit": "fraction", "min": "0", "max": "1"},
      {"factor": "breadth", "unit": "fraction", "min": "0", "max": "1"}
    ]
  },
  "trend": {
    "status": "available",
    "run_id": "run_01",
    "publication_id": "snapshot_01",
    "security_id": "SZSE.300502",
    "cutoff": "2026-11-25T07:00:00Z",
    "price_basis": "forward_adjusted",
    "currency": "CNY",
    "candles": [
      {"end_at": "2026-11-24T07:00:00Z", "close": "10.25"},
      {"end_at": "2026-11-25T07:00:00Z", "close": "10.50"}
    ]
  }
}
```

## 雷达轴

仅投影后端明确声明合法线性尺度的因子轴。轴名唯一，3–12项，
每轴必须精确匹配同响应唯一 available factor 及 unit。
min/max/value 为有限十进制字符串，min < max 且 min <= value <= max。
用 Decimal 计算 `(value-min)/(max-min)`，仅最终图形坐标转 number。
不截断越界值、不补零、不按当前证券样本生成范围、不为无界因子猜尺度。
尺度声明是展示元数据，不是策略分数；示例不是引擎新增因子要求。
后端仅可为有正式领域边界的因子声明范围，其余保留原值表。
所有原始值、单位、状态和缺失原因始终保留，可键盘阅读。

## 趋势

repo 从当前 run 的 archive_id 取冻结 candles，按证券身份及截止时间投影。
run/publication/security 必须与请求一致，cutoff 必须为带时区时间，
不晚于请求交易日；所有 end_at 带时区、严格递增且 <= cutoff。
2–1000 个完整点，close 是正的有限十进制字符串；币种和复权基准必须声明。
v1 只画收盘价折线，按 end_at 时间间隔定位，不假装完整 OHLC 蜡烛。
单点、缺值、重复时间、混合身份或未知版本不绘图，不连接缺失点。
原始时间/价格表、币种和价格基准随图提供；不调用最新行情端点。

## 降级与质量

radar/trend 可独立返回 `{"status":"input_unavailable","reason":"..."}`。
未提供 display、未知版本或无效图表输入时对应图表明确降级，原始表不受影响。
组件无动画，天然满足 reduced motion；折叠按钮支持 Enter/Space，
aria-expanded 与真实展开行同步，图表提供可访问名称和等价数据。

列表/结果/因子 envelope 的 quality_flags 与 as_of 原样承载并显示；
stale 明确显示“数据已过期”，缺少 as_of 显示“归档时间不可用”，不借全局时间冒充。

## 显式发布

owner 单运行/批量命令 `publish_builtin` 默认 false。只能显式选择后 true；
自定义和 AI 策略不允许发布，公开批量只包含启用 builtin revisions。
服务端仍必须执行权限、许可、审计和发布门禁，UI 不构成授权边界。
