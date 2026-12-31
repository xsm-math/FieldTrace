# FieldTrace

[![独立部署与故障恢复 CI](https://github.com/xsm-math/FieldTrace/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/xsm-math/FieldTrace/actions/workflows/verify.yml)　[Apache-2.0](LICENSE)　·　[一键复现](#一键复现)　·　[架构](#架构)　·　[故障演练](#故障演练)　·　[实测结果](#实测结果)

**从 Go 业务源码查字段、找连接路径，逐跳给出可以核对的文件和行号。** FieldTrace 把字段检索做成可恢复的 Agent 任务。开发者可以在写 SQL 前核对连接条件，也可以在 Worker 中断后，凭同一个任务 ID 查看接管结果。

> **从一条用户令牌出发，怎样查到用户所属的组？**
>
> 在 Nightingale 中，第一跳按 `username` 找用户，第二跳改用 `id` 找成员记录，第三跳才按 `group_id` 找组。漏掉中间表，或把第一跳也写成按 ID 连接，都会查错。

![Nightingale 查询实拍。左侧显示四个实体、三组连接列和九处源码证据，右侧显示两个在线 Worker、十个检查点和一次结果写入。](docs/assets/workbench.png)

上图为 Cloud40 本地工作台实拍。默认 Mock 负责规则规划，检索、MCP 工具、源码校验和任务持久化均实际执行。截图隐藏了临时任务、线程和容器标识。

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
git clone https://github.com/xsm-math/FieldTrace.git
cd FieldTrace
python3 -B ft.py reproduce
```

看到 `PASS … tasks 4` 即完成验收。脚本构建镜像、迁移数据库、启动两个 Worker，检查关联、字段、消歧、缺失、重复请求和故障接口隔离，随后自动停服。验收记录保存在 `.data/default/check-*.json`。

**自己操作工作台**　运行 `python3 -B ft.py up`，打开 [127.0.0.1:18541](http://127.0.0.1:18541/)，选择 Nightingale，粘贴下方问题。展开「源码证据」和「节点执行轨迹」，结束后执行 `python3 -B ft.py stop`。

```text
从用户令牌 UserToken 通过用户 User、用户组成员 UserGroupMember 到用户组 UserGroup，如何连表？
```

[本地 Qwen、HTTP 示例、离线构建与清理](docs/operations.md) · [kind 双副本部署](docs/operations.md#本地-kubernetes) · [远程 CI 记录](https://github.com/xsm-math/FieldTrace/actions/runs/52958720186)

## 架构

```mermaid
flowchart TB
    UI["工作台 / HTTP"] --> API["Go API<br/>幂等 · 背压 · 取消"]
    API -->|任务与 Outbox 同事务| PG[("PostgreSQL")]
    PG -->|待发事件| PUB["Outbox 发布器"]
    PUB -->|发布确认| MQ["RabbitMQ"]
    MQ -->|任务 ID| W["Go Worker × 2"]
    W -->|租约与结果提交| PG
    W --> G["LangGraph<br/>消歧 → 召回 → 计划 → 校验"]
    G -->|检查点与回执| PG
    G --> P["规则规划 / 本地 Qwen"]
    G --> M["只读 MCP"]
    M --> S["Schema 图与源码行"]
    classDef data fill:#eff6ff,stroke:#4971b8,color:#172554
    classDef run fill:#f1efff,stroke:#7061c9,color:#312e81
    class PG,S data
    class W,G run
```

| 要解决的问题 | 设计与源码 |
| --- | --- |
| 同名列很多，模型上下文有限 | [混合召回](app/flow15/recall.py)结合业务别名、字段与关系图。[首轮证据预算](app/agent16/gate.py)限制为 8 张候选表、512 Token，证据不足才按预算补检索。 |
| 模型选出的路径能否落到源码 | [校验器](app/agent16/proof.py)根据计划独立重建只读工具请求，复核连接列、方向和来源。模型给出的行号不能直接成为证据。 |
| 重发消息、旧 Worker 迟到 | [Go 任务事务](runtime/store.go)用 `task_id` 管业务幂等和租约代次。[消费端](runtime/broker.go)在持久化结果、重试安排或确认无需再处理后才 ACK。 |
| 推理已完成，任务还没提交 | [LangGraph 执行图](app/cloud35/graph.py)用 `thread_id` 找检查点，凭调用 ID 复用已落库回执。写入前核验 Worker 与代次，防止旧执行者覆盖新结果。 |

Schema 图描述表之间如何连接，LangGraph 执行图决定下一步查什么、从哪里恢复。前者用于检索，后者保存执行进度。

## 故障演练

```sh
python3 -B ft.py reproduce --lab
```

在独立演练实例中，脚本等待 **规划回执已提交、业务结果仍为 0**，再强制终止正在处理该任务的 Worker。另一名 Worker 必须完成接管。正式构建不注册演练接口。请串行运行两种配置。

| 阶段 | 实际观察 |
| --- | --- |
| Worker A 领取 | 租约代次 1，规划返回一次，回执落库，然后中断 |
| 租约过期 | 任务重新入队，Worker B 获取代次 2，读取节点检查点 |
| Worker B 完成 | 复用已有回执，业务结果只写入一次。此次从发起终止到观察到完成为 **6.33 秒** |

<details>
<summary>展开查看这次接管的 15 条工作台事件，最新事件在上方</summary>

<img src="docs/assets/recovery.png" alt="接管事件实拍，先回执提交、演练暂停与租约过期，再由新 Worker 领取、读取检查点、复用回执、提交结果" width="400">

</details>

这是单次 Mock 演练。[验收脚本](check.py)会核对接管者、代次、回执和写入次数。RabbitMQ 允许重复投递。若模型已返回而回执尚未落库，外部推理仍可能重跑，业务结果去重不保证模型只被调用一次。

## 实测结果

**Cloud40 发布验收。** [GitHub Actions](https://github.com/xsm-math/FieldTrace/actions/runs/52958720186/job/163966033932) 在 Ubuntu 24.04 跑通 4 个正式场景和 1 个故障场景。另用本机 Qwen3-4B 复验上面的三跳样例，完成 1 次真实模型调用，消耗 192 Token，返回 9 处源码坐标，结果与规则规划一致。这个样例只验证链路。

**缓存能省多少推理？** 以下为 Cloud37 引入[跨任务缓存](app/cloud37/graph.py)时的历史对照。Qwen3-4B、CPU 4 线程、双 Worker、单推理槽。每组 27 个输入 × 4 轮，每轮含 24 道计分题和 3 个澄清探针。

| 同机对照 | 任务/分钟 ↑ | 端到端 P95 ↓ | 模型调用 | Token | 主集正确 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cloud36 同期复跑 | 9.84 | 22.60 s | 84 | 27,520 | 72/96 |
| Cloud37 空缓存 | 9.98 | 21.44 s | 84 | 27,520 | 72/96 |
| Cloud37 混合重放 | 17.36 | 18.61 s | 47 | 15,821 | 72/96 |

混合重放复用了 37 次规划选择，Token 较同期复跑减少 **42.51%**。首次查询没有稳定提速。重复的 24 题每轮答对 18 题，缓存也会复用错误选择。这组结果只适用于已见仓库和指定负载，不能推算陌生仓库准确率。

[实验方法、错例与计算方法](docs/evaluation.md) · [逐轮汇总 CSV](docs/rounds.csv) · [发布前的早期扫描器](https://github.com/xsm-math/FieldTrace/tree/legacy/pre-cloud40)

## 适用范围

Cloud40 随包提供 Nightingale、Coze Studio 和 Apache DevLake 三个固定快照的检索数据，覆盖 607 个实体、7,974 个登记源码位置。当前入口不支持直接上传任意仓库。仅适用于受信单用户的本地环境，工作台没有多租户认证。请勿对公网开放端口或上传 `.data`、运行镜像和跟踪日志。

[部署与安全边界](docs/operations.md) · [数据来源](DATA_PROVENANCE.md) · [许可与署名](NOTICE.md) · [第三方清单](third_party/README.md) · [SBOM](third_party/components.cdx.json)
