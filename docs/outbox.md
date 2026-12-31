# Outbox 与准入的可复现对照

本实验直接调用 Go 运行时的提交、发布、领取、取消和结果事务。使用真实 PostgreSQL，固定等待函数代替 RabbitMQ 的确认回调，不连接模型、HTTP 客户端或消息代理。它能定位数据库连接占用和并发写路径的问题，不能推算真实 Agent 的端到端吞吐量。

## 同机对照

基线为 `cdf05e2`，新版同时改变准入和发件箱。PostgreSQL 16、连接池 6、容量 96、Go 1.27.5、GOMAXPROCS=3，WSL2 分配上限 4 CPU / 4 GiB。停止 FieldTrace 业务栈后依次跑新版和基线。每格为同一配置三轮的中位数，从左到右都是旧版 → 新版。见[24 条逐轮记录](outbox-rounds.csv)。

| 确认延迟 | 并发 | 提交 P50，ms | 提交 P95，ms | 每秒新任务数 | 串行结果提交数/秒 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 ms | 16 | 37.89 → 6.47 | 90.43 → 24.82 | 192.93 → 901.08 | 99.56 → 82.60 |
| 0 ms | 64 | 142.98 → 26.59 | 229.07 → 45.81 | 190.10 → 984.35 | 111.08 → 99.50 |
| 300 ms | 16 | 36.61 → 5.76 | 99.97 → 26.68 | 197.99 → 947.01 | 3.21 → 3.21 |
| 300 ms | 64 | 138.52 → 27.21 | 220.79 → 49.33 | 198.58 → 922.20 | 3.21 → 3.21 |

每轮 128 次提交，64 个 ID 分别发送两次，固定种子 41，均正确去重。开始并发请求前，在发布确认回调入口测得的占用从 1 个连接降为 0 个。300 ms / 64 并发时，池累计等待中位数从 16.67 降至 3.43 连接秒，多请求等待可重叠。这个效果同时包含去除全局准入锁的贡献。

单发布器仍顺序等待确认。每轮仅三条独立的串行提交样本，在 300 ms 延迟下两版约为 3.21 次/秒，零延迟组新版更慢。额外写操作有开销，不能将准入提速折算为模型推理或应用吞吐。只有三轮，未做性能显著性检验。

## 持久化约束

- [任务准入](../runtime/store.go)在一个 SQL 语句内检查已有输入、固定索引版本、分配活跃槽位，并原子写入任务、待发消息和首条事件。并发请求使用基于任务 ID 的起始位置。部分唯一索引只约束 queued 和 running 状态。同槽竞争失败时重新读取新的数据库快照。命中已有任务时先校验输入，兼容满载下的幂等重试。
- 所有 API 副本应配置相同的容量。升级时先停止旧写入进程，再运行迁移，为历史活跃任务分配槽位。降低容量前先排空活跃任务。存在超出新容量的旧槽位或未分配的活跃任务时，准入会保守拒绝新请求。
- [发布器](../runtime/outbox.go)用一个短 SQL 语句从到期消息中认领一条，记录递增代次和 8 秒发布租约，释放连接后再等待确认。一次调度上限 6 秒，AMQP 操作上限 4 秒。确认成功后在短事务内锁住同一任务和消息，按数据库时钟检查代次与租约，再提交发送状态和事件。确认出错时按代次提前释放，崩溃后由过期重领兜底。
- 消息已送达、数据库尚未记录确认时仍可能重复发布。执行所有权由任务租约和 fence 单独控制，业务结果由任务主键约束。模型返回与回执提交之间的调用开销仍可能重复。一个发布器仍顺序等待确认，慢确认期间其他 API 请求有更多可用连接，单条消息耗时仍受代理延迟制约。

## 复现

在仓库根目录用 Bash 运行。需要可用的 Go 工具链、两个版本的源码和临时 PostgreSQL 测试库。测试用户必须有建 schema 权限。将 FT_DATABASE_URL 安全地注入当前进程，勿写入仓库或日志。测试为每轮创建随机命名的隔离 schema，结束后删除该 schema。不要指向共享业务库。

~~~bash
set -euo pipefail
: "${FT_DATABASE_URL:?set a disposable PostgreSQL test DSN first}"
export FT_TEST_POSTGRES=1 GOWORK=off GOMAXPROCS=3
scratch="$(mktemp -d)"
mkdir "$scratch/old" "$scratch/new"
git archive cdf05e2 runtime | tar -x -C "$scratch/old"
cp -R runtime "$scratch/new/"
for rev in new old; do
  dir="$scratch/$rev/runtime"
  cp tests/publish_bench_test.go.txt "$dir/publish_bench_test.go"
  (cd "$dir" && go test -mod=readonly -count=1 -timeout=90s -v -run '^TestPublisherBench$' .) \
    | tee "$scratch/$rev.log"
  sed -n 's/^FT_BENCH //p' "$scratch/$rev.log" > "$scratch/$rev.jsonl"
  test "$(wc -l < "$scratch/$rev.jsonl")" -eq 12
done
printf 'Results in %s\n' "$scratch"
~~~

单独验证本版并发约束和失效窗口。

~~~bash
(cd runtime && go test -v -count=1 -run '^Test(PublishDoesNotPinPool|OutboxGenerationFencesLateConfirms|ConcurrentAdmissionSlots|AdmissionMigration)$' .)
~~~

## 负载与口径

[共用脚本](../tests/publish_bench_test.go.txt)在两个版本上逐字相同。每轮预热 6 条连接，任务容量为 96。确认等待取 0 或 300 ms，提交并发取 16 或 64，每组重复 3 次。每条 JSON 对应一轮，建议按组报告三轮指标的中位数，并保留原始数据。

| 阶段 | 操作与统计口径 |
| --- | --- |
| 突发准入 | 预先放入 4 个探针任务。第一个确认回调在触发负载前读取 connections_in_callback。随后同时开始取消该任务和提交 128 个请求，固定随机种子 41，64 个唯一 ID 各提交两次。 |
| 延迟与连接 | request_p50_ms / request_p95_ms 为每次调用 submit 到返回的最近秩分位数，不含等待并发槽的时间。pool_wait_total_ms 为首次发布、取消及该批提交期间 pgxpool 的空池等待时间之和，多个请求可重叠。burst_publish_ms 含认领、模拟确认和数据库确认。 |
| 准入吞吐 | requests_per_s 用 128 除以从释放负载到最后一次提交完成的时间。new_tasks_per_s 只计 64 个成功新建任务。这批任务留在隔离数据库内待处理，不计为已完成。 |
| 串行处理 | 另外 3 条探针依次经过发布、领取和结果落库。serial_effects_per_s 用这 3 次完成数除以本阶段时间。serial_publish_p95_ms 在 3 个样本下等于最大值，不能用作生产环境尾延迟估计。 |
| 一致性 | 取消任务和 3 个已完成任务各模拟重复投递一次。断言 64 条待发、4 条已发、1 条已取消、3 条业务结果、4 次重复投递均未再次执行，否则测试失败。 |
