# FieldTrace

[![独立部署与故障恢复 CI](https://github.com/xsm-math/FieldTrace/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/xsm-math/FieldTrace/actions/workflows/verify.yml)　[Apache-2.0](LICENSE)　·　[一键复现](#一键复现)　·　[架构](#架构)　·　[故障演练](#故障演练)　·　[实测结果](#实测结果)

**从 Go 业务源码查字段、找连接路径，逐跳给出可以核对的文件和行号。** FieldTrace 把字段检索做成可恢复的 Agent 任务。开发者可以在写 SQL 前核对连接条件，也可以在 Worker 中断后，凭同一个任务 ID 查看接管结果。

**只知道用户的 `UserToken`，怎么查出他所属的 `UserGroup`？**

下图是本地 **Qwen3-4B** 的一次真实故障演练。问题只给起点和终点。系统找到两张中间表，先按 `username` 找用户，再按用户 ID 找成员记录，最后按组 ID 找到所属组。规划完成后，脚本强制终止正在执行的 Worker。另一名 Worker 读取检查点和规划回执，继续查证并提交结果。

![Nightingale 三跳查询与故障接管。左侧展示连接列、9 处源码证据及工具轨迹，右侧记录 Worker A 中断、B 接管、复用规划回执和单次写入。](docs/assets/recovery.png)

本次有 **1 次模型返回、230 Token、4 次只读 MCP 调用、9 处证据**。从发起终止到观察到完成用时 **5.63 秒**。界面用 A、B 区分两名 Worker。[复现这次演练](docs/operations.md#真实模型接管) · [查看验收范围与失败例](docs/validation.md)

<details>
<summary>查看无故障时的同一问题、源码片段与执行步骤</summary>

![本地模型从两端实体找出三跳路径，展示逐跳源码证据和节点执行轨迹。](docs/assets/workbench.png)

</details>

## 如何核对这条路径

| 连接条件 | 从哪里判断 |
| --- | --- |
| `UserToken.username = User.username` | [令牌字段](https://github.com/ccfos/nightingale/blob/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c/models/user_token.go#L11) 和 [用户清理令牌时的过滤条件](https://github.com/ccfos/nightingale/blob/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c/models/user.go#L471) |
| `User.id = UserGroupMember.user_id` | [用户主键](https://github.com/ccfos/nightingale/blob/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c/models/user.go#L94) 和 [按用户 ID 查找成员记录的条件](https://github.com/ccfos/nightingale/blob/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c/models/user.go#L463) |
| `UserGroupMember.group_id = UserGroup.id` | [成员表的组标识](https://github.com/ccfos/nightingale/blob/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c/models/user_group_member.go#L11) 和 [组对成员表的过滤条件](https://github.com/ccfos/nightingale/blob/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c/models/user_group.go#L78) |

这里的三条边来自字段声明和业务操作的**推断**。源码可以支持这些等式，但无法证明线上数据库建了外键。FieldTrace 不连接业务库，也不执行生成的 SQL。

<details>
<summary><b>只有字段名时，会直接猜一张表吗？</b>　查看同名消歧实拍</summary>

问「字段 username 在哪张表？」会同时命中 `User` 和 `UserToken`。选择 `User` 再提交，工作台返回 `User.username` 和 [models/user.go 第 95 行](https://github.com/ccfos/nightingale/blob/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c/models/user.go#L95)。缺少证据时单独返回未找到或证据不足。

<img src="docs/assets/clarify.png" alt="工作台给出 User 和 UserToken 两个候选，等待补充信息" width="590">

</details>

## 一键复现

需要 Linux x86-64 或 WSL2、Python 3.11+、Docker Engine 和 Compose v2，建议 4 核、4 GiB 容器内存。首次联网获取锁定依赖，默认无需显卡、模型或 API 密钥。

```sh
# 在解压或检出本版本后进入含 ft.py 的目录
python3 -B ft.py reproduce
```

看到 `PASS … tasks 4` 即完成验收。脚本构建镜像、迁移数据库、启动两个 Worker，检查关联、字段、消歧、缺失、重复请求和故障接口隔离，随后自动停服。验收记录保存在 `.data/default/check-*.json`。

**操作工作台**　运行 `python3 -B ft.py up`，打开 [127.0.0.1:18541](http://127.0.0.1:18541/)。无模型时使用明确列出中间表的规则示例，或者输入「字段 username 在哪张表？」再选择实体。启用[本地模型桥接](docs/operations.md#本地模型可选验收)后默认选择 Qwen，只需给出两端实体。工作台直接展示证据和只读工具参数，真实模型返回后显示耗时和用量。结束后执行 `python3 -B ft.py stop`。

[本地 Go 源码导入与回滚](docs/indexes.md) · [SSE 与历史分页](docs/operations.md#进度流和分页) · [追踪和指标](docs/observability.md) · [kind 部署](docs/operations.md#本地-kubernetes)

## 架构

```mermaid
flowchart TB
    UI["查询工作台"] -->|提交或回查| API["Go API"]
    API -->|SSE 事件流与游标续读| UI
    IDX["Go AST 导入"] -->|发布不可变快照| PG
    API -->|写任务与发件箱| PG[("PostgreSQL")]
    PUB["Outbox 发布器"] -->|短事务认领与确认| PG
    PUB -->|发布任务 ID| MQ["RabbitMQ"]
    W["Go Worker × 2"] -->|消费与确认| MQ
    W -->|续租与提交| PG
    W -->|执行或恢复| G["LangGraph"]
    G -->|检查点与回执| PG
    G -->|规划| P["规则 / Qwen"]
    G -->|取证| M["只读 MCP"]
    M --> S["任务固定版本的字段图与源码"]
    classDef data fill:#eff6ff,stroke:#4971b8,color:#172554
    classDef run fill:#f1efff,stroke:#7061c9,color:#312e81
    class PG,S data
    class API,W,G run
```

| 要解决的问题 | 设计与源码 |
| --- | --- |
| 同名列很多，模型上下文有限 | [混合召回](app/retrieval/hybrid/recall.py)结合业务别名、字段与关系图。[首轮证据预算](app/agent16/gate.py)限制为 8 张候选表、512 Token，证据不足才按预算补检索。 |
| 模型选出的路径能否落到源码 | [校验器](app/agent16/proof.py)根据计划独立重建只读工具请求，复核连接列、方向和来源。模型给出的行号不能直接成为证据。 |
| 发布确认变慢 | [发布器](runtime/outbox.go)先认领并释放数据库连接，收到 MQ 确认后凭发布代次更新。准入用受唯一约束保护的活跃槽位控制上限。[对照结果](docs/outbox.md) |
| 索引变更时仍有任务执行 | [版本管理](runtime/repositories.go)在接入时保存快照，准入时固定版本，检查点恢复继续使用原来的证据。 |
| 重发消息、旧 Worker 迟到 | [Go 任务事务](runtime/store.go)用 `task_id` 管业务幂等和租约代次。[消费端](runtime/broker.go)在持久化结果、重试安排或确认无需再处理后才 ACK。 |
| 推理已完成，任务还没提交 | [LangGraph 执行图](app/durable/graph.py)用 `thread_id` 找检查点，凭调用 ID 复用已落库回执。写入前核验 Worker 与代次，防止旧执行者覆盖新结果。 |

Schema 图描述表之间如何连接，LangGraph 执行图决定下一步查什么、从哪里恢复。前者用于检索，后者保存执行进度。

## 故障演练

```sh
python3 -B ft.py reproduce --lab
```

上述命令使用 Mock 规划，单独启动两个 Worker、PostgreSQL 和 RabbitMQ。要重现封面实测，请按[真实模型接管步骤](docs/operations.md#真实模型接管)接入已在本机运行的 Qwen。两种配置均在**规划回执已提交、业务结果仍为 0** 时终止任务持有者。正式构建不注册演练接口。请串行运行两种配置。

| 封面演练阶段 | 观察到的持久事件 |
| --- | --- |
| A 领取，代次 1 | `model_return` → `receipt_committed` → `paused`，随后容器被终止 |
| B 接管，代次 2 | `lease_expired` → 重新领取 → `worker_takeover` → `graph_resume` |
| B 完成 | `receipt_reused` → 校验 → `succeeded`。合计 10 个检查点、1 条规划回执、1 条业务结果 |

[验收脚本](check.py)核对接管者、代次、回执和写入次数。RabbitMQ 允许重复投递。如果模型已经返回而回执尚未持久化，外部推理仍可能重跑。业务结果去重不保证模型只被调用一次。

## 实测结果

**Cloud41 本机回归。** 正式版和演练版分别通过 PostgreSQL 竞态测试、HTTP 验收与模型检查。另在任务暂停期间发布新版索引，接管者仍返回原版本行号，新任务读取新行号，回滚后恢复旧行号。[验证详情](docs/validation.md)

**慢确认如何影响新请求？** 固定 64 并发、6 个数据库连接，模拟每次 MQ 确认等待 300 ms。对照旧提交 `cdf05e2`，三轮提交 P95 的中位数由 **220.79 ms 降到 49.33 ms**。准入和 Outbox 同时变更。串行探针仍约 3.21 次/秒，零延迟组还有额外开销。[脚本与 24 轮数据](docs/outbox.md)

**Cloud40 发布验收。** [GitHub Actions](https://github.com/xsm-math/FieldTrace/actions/runs/52958720186/job/163966033932) 在 Ubuntu 24.04 跑通 4 个正式场景和 1 个故障场景。另用本机 Qwen3-4B 复验上面的三跳样例，完成 1 次真实模型调用，消耗 192 Token，返回 9 处源码坐标，结果与规则规划一致。这个样例只验证链路。

**缓存能省多少推理？** 以下为 Cloud37 引入[跨任务缓存](app/durable/shared.py)时的历史对照。Qwen3-4B、CPU 4 线程、双 Worker、单推理槽。每组 27 个输入 × 4 轮，每轮含 24 道计分题和 3 个澄清探针。

| 同机对照 | 任务/分钟 ↑ | 端到端 P95 ↓ | 模型调用 | Token | 主集正确 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cloud36 同期复跑 | 9.84 | 22.60 s | 84 | 27,520 | 72/96 |
| Cloud37 空缓存 | 9.98 | 21.44 s | 84 | 27,520 | 72/96 |
| Cloud37 混合重放 | 17.36 | 18.61 s | 47 | 15,821 | 72/96 |

混合重放复用了 37 次规划选择，Token 较同期复跑减少 **42.51%**。首次查询没有稳定提速。重复的 24 题每轮答对 18 题，缓存也会复用错误选择。这组结果只适用于已见仓库和指定负载，不能推算陌生仓库准确率。

[实验方法、错例与计算方法](docs/evaluation.md) · [逐轮汇总 CSV](docs/rounds.csv) · [发布前的早期扫描器](https://github.com/xsm-math/FieldTrace/tree/legacy/pre-cloud40)

## 适用范围

随包提供 Nightingale、Coze Studio 和 Apache DevLake 三个固定快照的检索数据，覆盖 607 个实体、7,974 个登记源码位置。另可通过 CLI 发布受信本地 Go 源树，支持整版切换和回滚。尚未支持网页上传、远程克隆和增量索引。仅适用于受信单用户的本地环境，工作台没有多租户认证。请勿对公网开放端口或上传 `.data`、运行镜像和跟踪日志。

[部署与安全边界](docs/operations.md) · [数据来源](DATA_PROVENANCE.md) · [许可与署名](NOTICE.md) · [第三方清单](third_party/README.md) · [SBOM](third_party/components.cdx.json)
