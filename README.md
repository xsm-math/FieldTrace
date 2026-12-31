# FieldTrace · 从 Go 字段到有源码依据的连接路径

输入一个字段名或业务问题，工作台显示命中的实体、逐跳连接列、源码文件与行号。多个实体符合时要求澄清，证据缺失时返回缺失状态。本发行候选覆盖 Nightingale、Coze Studio 和 Apache DevLake 的三个固定快照。默认用规则规划做可重复演示，工具检索、队列、持久化和恢复均实际执行。

[Apache-2.0](LICENSE) · [署名与许可边界](NOTICE.md) · [语义词表和关系图来源](DATA_PROVENANCE.md)

本版本只发布独立运行所需的源码、投影、别名及声明。运行 `python3 -B rights.py` 可离线核对许可证、第三方文本、上游固定版本和数据清单。构建以只读挂载读取完整上游 ZIP，最终镜像仅保留检索图和 MCP 登记的证据行。模型权重不在交付范围内。

## 一条命令验收

在**独立、可信的本地环境**中解压后进入含本文件的目录。使用 Linux x86-64 或 WSL2 的 Linux 终端，Python 3.11+ 标准库、Docker Engine、Docker Compose v2（支持 `--wait`）、本机 Docker 驱动的 BuildKit。确保当前用户有 Docker 权限，端口 18541 空闲。建议 4 核、4 GiB 可用容器内存，串行运行演示。默认不需要 GPU、模型权重、外部数据库、API 密钥或另一工程。

```sh
python3 -B ft.py reproduce
```

首次联网获取锁定文件及缺少的基础镜像。依次校验源码、准备依赖、离线构建、运行 Go 测试、启动 PostgreSQL 和 RabbitMQ、执行迁移、启动 API 与两个 Worker、走工作台 HTTP 入口验收、停止容器。成功会打印 `PASS` 和任务前缀。结果在 `.data/default/check-*.json`，包括任务 ID、Worker、事件、证据坐标、哈希、回执与业务结果计数。使用 `--out` 指定一个不存在的新文件。失败时检查最后一个出错步骤，服务已启动后尽量自动停栈。

验收覆盖三跳连接、列定位、同名澄清、无证据、并发重复提交、同键异参冲突、故障参数拒绝与两条演练路由不可访问。检查每个答复引用的源码行和固定仓库是否一致。仅是接口与回归样例，不能据此计算陌生仓准确率。

## 交互体验

```sh
python3 -B ft.py up
python3 -B ft.py status
python3 -B ft.py check
python3 -B ft.py stop
```

启动后打开 [工作台](http://127.0.0.1:18541/)，选 Nightingale，试问「从用户令牌 UserToken 通过用户 User、用户组成员 UserGroupMember 到用户组 UserGroup，如何连表？」或「字段 username 在哪张表？」。复制任务 ID 可重新查看事件。也可以直接调用 API，每次新业务请求使用新 ID。

```sh
curl -sS http://127.0.0.1:18541/tasks -H 'Content-Type: application/json' \
  -d '{"task_id":"demo-01","repo":"night","mode":"mock","question":"User.last_active_time 是哪一列？","followup":"","timeout_ms":180000}'
curl -sS http://127.0.0.1:18541/tasks/demo-01
```

`stop` 保留数据卷。确认不再需要当前目录所对应的实例数据后才运行 `python3 -B ft.py purge --confirm`。演练实例须另加 `--lab`。先停止实例再移动目录。避免复制已初始化的 `.data`，其中包含本实例身份及凭据。保留本地文件权限，勿上传该目录、容器环境、数据库卷或跟踪日志。

## 可恢复执行与故障隔离

```mermaid
flowchart LR
    UI[浏览器或 HTTP 客户端] --> API[Go API]
    API -->|任务和 Outbox 同事务| DB[(PostgreSQL)]
    DB --> PUB[Outbox 发布器]
    PUB -->|确认后记账| MQ[RabbitMQ]
    MQ --> W[Go Worker × 2]
    W -->|租约和 fence| DB
    W --> G[Python LangGraph]
    G -->|节点 checkpoint 与调用回执| DB
    G --> M[只读 MCP]
    M --> S[字段图和固定源码]
    G --> P[规则或本地 Qwen]
```

Go 管理任务幂等、背压、租约与最终提交。LangGraph 使用线程恢复节点进度，写入受任务所有权和 fence 约束。Schema 图表达数据关系，执行图决定下一步操作。任务分发允许重复，旧所有者不能覆盖新结果。模型返回到回执提交之间发生故障可能重复推理。业务结果去重不保证外部调用只执行一次。

```sh
python3 -B ft.py reproduce --lab
```

演练使用单独的 `fieldtrace_lab` 构建标签、运行开关、随机项目 ID、网络、凭据、卷和端口 18542。默认 Go 二进制不注册演练路由，误设运行开关也无法开启。演练仅用 Mock，确认回执已提交、业务结果尚未提交，才强制终止本项目中对应的 Worker 容器。等待另一 Worker 以更高 fence 接管，检查复用回执、物理返回一次、业务结果一条，并恢复两个 Worker。演练期间不要提交其他请求。

## 本地模型可选验收

先停止默认实例。另行准备受信的本机 OpenAI 兼容服务，监听 `127.0.0.1:18376`，别名 `fieldtrace-qwen`，支持结构化输出。使用同一源码目录和同一用户。此包不启动或下载模型。

```sh
python3 -B ft.py up --model
# 在单独终端运行并保持前台
python3 -B ft.py model-bridge
# 另一个终端
python3 -B ft.py check --model
```

桥接进程只访问本机 18378 与 18376，模型无需绑定局域网。每次启动模型实例更新跨任务投票缓存的签名密钥。更换模型须停栈并重新启动。`check --model` 对含补充语境的三跳问题要求模型返回事件和正 Token 数，不接受门控或缓存代替本次物理调用。模型身份由服务提供方保证，客户端不验证权重。完成后中断桥接进程，执行 `python3 -B ft.py stop`。未开启模型时工作台禁用模型选项，API 也拒绝该模式。

## 可选的独立 Kubernetes 演示

使用本机 [kind](https://kind.sigs.k8s.io/docs/user/quick-start/) 和 kubectl。先停 Compose，确认没有同名集群和同名配置文件。以下命令只用于新建的可丢弃单节点集群。

```sh
python3 -B ft.py build
export KUBECONFIG="$PWD/.data/ft40.kubeconfig"
kind create cluster --name ft40 --image kindest/node:v1.35.0 --wait 150s
python3 -B kube.py up
python3 -B kube.py status
python3 -B check.py --port 18540 --out .data/kind-check.json
python3 -B kube.py stop
# 仅在确认不再保留这个临时集群及其卷后执行
kind delete cluster --name ft40
```

控制器核对本机端口、节点、上下文和命名空间所有权。`up` 载入本机构建的正式镜像，创建随机 Secret、持久卷与迁移 Job，确认两名消费者就绪后转发至 [本机 18540](http://127.0.0.1:18540/)。`stop` 对空闲实例停转发并缩至零，保留 PVC。已另行安装 KEDA 时可选 `python3 -B kube.py keda`，使用 RabbitMQ 队列在 1–2 副本间调节。先完成固定双副本检查。此演示默认 Mock，不要求安装集群插件。

## 构建、审计和边界

- `python3 -B ft.py prepare` 单独准备输入。首次需要访问 Docker Hub、GitHub codeload、Hugging Face、PyPI 文件源与 Go 模块代理。版本见 [镜像锁](images.json)、[输入摘要](deploy/runtime.sha256) 和 [依赖锁](deps.lock.json)。按[镜像摘要](https://docs.docker.com/build/building/best-practices/#pin-base-image-versions)与 Linux amd64 配置 ID 核对。RabbitMQ 使用 [4.4.2](https://www.rabbitmq.com/release-information)。镜像本地别名由脚本按摘要建立，勿跳过准备直接运行 Compose。
- 预热后可执行 `python3 -B ft.py reproduce --offline --fresh`。`--fresh` 禁用构建层缓存。换目录时可用 `--cache DIR` 指向只含 `blind12`、`c9-tok`、`wheels`、`goproxy` 的缓存根目录，本地 Docker 也必须已有锁定镜像。哈希不匹配时停止，不能跳过验证。源码在构建时按坐标恢复注释，校验三个完整关系图的摘要。上游重新打包同一提交也可能需要重新核验。
- 入口见 [Go API](runtime/api.go)、[执行图](app/cloud38/graph.py)、[投票缓存](app/cloud37/policy.py)、[只读工具](app/agent16/mcpserver.py)、[验收断言](check.py)。源码目录保留模块原有版本名。发行范围为这条可运行链路，历史训练、基准数据和内部实验入口不随包交付。
- 在未运行过的纯源码目录执行 `python3 -B scan.py .`。在 Git 工作树中先用 `git archive HEAD` 导出到空目录再扫描。扫描器拒绝运行态目录、凭据特征、机器路径、危险链接及无法检查的归档。SHA256SUMS 用于识别文件变更，不能替代可信签名。手动 CI 只读取仓库并执行两种配置，不上传运行数据。
- 仅适用于受信单用户本地演示。工作台没有多租户认证，内部数据库和队列未配置 TLS。拥有本机 Docker 或集群管理权限的人可以读取实例秘密。不要开放服务端口或公开构建镜像。详见 [第三方声明](NOTICE.md) 和 [SBOM](third_party/components.cdx.json)。
