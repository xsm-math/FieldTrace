# 从一次任务定位慢查询与接管

[部署入口](operations.md) · [Go 追踪](../runtime/trace.go) · [Python 节点](../app/durable/otel_graph.py) · [指标 SQL](../runtime/metrics.go) · [验收代码](../runtime/observability_test.go)

## 沿 trace_id 排查

启动 Compose 后在工作台提交查询，复制任务 ID。下列命令在仓库根目录运行，仅输出本任务的耗时、节点、代次和状态。演练实例把 `Compose(False)` 改为 `Compose(True)`，在停栈前运行。

```sh
python3 -B - demo-01 <<'PY'
import json, re, sys, urllib.request
from ft import Compose
c = Compose(False)
task = sys.argv[1]
assert re.fullmatch("[a-z0-9][a-z0-9_-]{0,79}", task)
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with http.open(f"http://127.0.0.1:{c.port}/tasks/{task}", timeout=5) as response:
    trace = json.load(response)["trace_id"]
assert re.fullmatch("[0-9a-f]{32}", trace)
print("trace_id", trace)
c.call("exec", "-T", "api", "python", "-B", "-c", """
import json, pathlib, sys
rows = []
for p in pathlib.Path('/traces').glob('*/*.jsonl'):
    with p.open('rb') as stream:
        for line in stream:
            try: row = json.loads(line)
            except ValueError: continue
            if row['trace_id'] == sys.argv[1]:
                a = row['attributes']
                ms = round((row['end_ns']-row['start_ns'])/1e6, 2)
                rows.append((row['start_ns'], row['name'], ms, a.get('fence',0), row['status']))
for _, name, ms, fence, status in sorted(rows):
    print(f'{name:26s} {ms:10.2f} ms   fence={fence}   {status}')
""", trace)
PY
```

- 首次准入将 W3C `traceparent` 写到任务。重复提交有独立请求 span，查询任务返回首次保存的 trace ID。Go 用 `slog` 输出 JSON，`worker.claimed` 在图运行前记录 Worker、代次与 trace ID。错误只记录类别或 SQLSTATE。任务 ID 参与日志和追踪，勿使用真实姓名、邮箱或凭据。
- `api.admit` 慢时检查连接等待和准入竞争。`outbox.publish` 从发送跟踪到 MQ 返回，排队与数据库确认另计。`worker.attempt` 下钻到 `graph.execute`、`node.*`、`mcp.tool`、`model.predict` 和 `checkpoint.*`。父子区间有重叠，不能相加作为端到端耗时。
- Worker 被强杀时可能没有结束 span。对照事件中的 `lease_expired`、两次不同 Worker 的 `claimed` 和更高的 fence 判断接管。再核对 `receipt_reused`、实际 `model_return` 次数及任务 `effect_count`。单凭代次增长无法区分普通重试与崩溃恢复。

## Prometheus

```sh
curl --noproxy '*' -fsS http://127.0.0.1:18541/metrics
```

[文本格式 0.0.4](https://prometheus.io/docs/instrumenting/exposition_formats/)，每个 API 进程限一个抓取，查询限 900 ms。建议本机每 15 秒抓取一次，演练端口为 18542。所有名称带 `fieldtrace_` 前缀，标签只有固定操作或状态。

| 观察范围 | 指标与口径 |
|---|---|
| 当前 API 进程 | `admission_wait_seconds` 直方图含连接获取、SQL、重试，`span_duration_seconds` 按准入和发送分组。另有 `span_errors_total`、`pg_wait_seconds_total`（空池等待成功获取的累计时间）、`pg_cancelled_total`、`otlp_batch_errors_total` |
| 当前共享状态 | `workers_ready`、`tasks`、`outbox_pending`、`outbox_oldest_seconds`。积压按 PostgreSQL 未确认行计，含发布中与待重试，年龄从可发送时刻计算。RabbitMQ ready/unacked 需另看 Broker |
| 最近 512 条终态任务 | `recent_terminal_tasks`、`recent_succeeded`、`task_p95_seconds`。包含失败、超时与取消，按创建至结束计算连续分位数。空窗口为零，执行成功不代表答案正确 |
| 最近 4096 条全局事件 | `recent_events`、`lease_expirations`、`repeat_claims`、`receipt_reuses`、`duplicate_deliveries`、`model_returns`、`model_tokens`。模型统计只聚合已记录的 Qwen 返回，可能遗漏进程被杀时未写入的消耗 |

共享状态与两个历史窗口都是 gauge，不能跨 API 副本累加或直接做 `rate()`。进程直方图可用 `histogram_quantile(0.95, sum by (operation, le) (rate(fieldtrace_span_duration_seconds_bucket[5m])))`。

## 可选本地 OTLP

Compose 默认只写本地 JSONL。已有可信 Collector 接入该实例的私有数据网络、服务名为 `otel-collector` 且启用了 [OTLP/HTTP JSON](https://opentelemetry.io/docs/specs/otlp/) 接收时，可运行以下命令。此配置不安装 Collector。回环地址仅指当前进程所在网络命名空间，适用于同 Pod 的接收端。

```sh
FT_OTLP_TRACES_ENDPOINT=http://otel-collector:4318/v1/traces python3 -B ft.py up
```

只允许上述地址或 `http://127.0.0.1:4318/v1/traces`、`http://[::1]:4318/v1/traces`（回环端口可指定 1–65535）。关闭系统代理和重定向。Go / Python 使用已锁定的 OTel SDK 和受限字段的 HTTP JSON 适配器，单进程队列上限 256，批量上限分别为 64 / 32。导出失败不重试，可能丢失未发送的 span。完整业务状态仍以 PostgreSQL 为准。仅连接受信的本地接收端，勿将追踪、日志或实例数据卷公开。

```sh
(cd runtime && go test -count=1 -run '^Test(Trace.*|HistogramConsistency)$' .)
# 已按 Outbox 文档配置隔离测试数据库后
(cd runtime && FT_TEST_POSTGRES=1 go test -count=1 -v -run '^TestMetricsSQL$' .)
```

HTTP 测试使用本地接收器校验关联 ID、字段过滤、重定向和部分拒收。该测试不验证第三方存储、仪表盘及告警系统。
