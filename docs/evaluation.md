# 评测方法与结果边界

[首页](../README.md) · [逐轮数据](rounds.csv) · [本地复现](operations.md) · [部署回归工作流](../.github/workflows/verify.yml)

## Cloud41 工程回归

[任务准入及 Outbox 对照](outbox.md) · [实时事件与追踪](observability.md) · [索引版本切换](indexes.md) · [当前验证与失败例](validation.md)

## Cloud40 能否从零启动并恢复任务

固定[发布提交](https://github.com/xsm-math/FieldTrace/commit/796b0a30f9cfb1a4b1ca99cb8a50e24d2498257c)。以下验收覆盖不同的失败模式，不能合并成问答准确率。

| 验收 | 通过条件及观察 |
| --- | --- |
| [GitHub Actions 首次运行](https://github.com/xsm-math/FieldTrace/actions/runs/52958720186) | Ubuntu 24.04，检出后从 Git 归档构建。正式 4 项、隔离演练 1 项。作业日志可查 `PASS`，未上传本地回执和模型。 |
| 匿名 HTTPS 回拉 | 247 个文件与当时审核 ZIP 逐字节一致。新目录、新数据卷、离线锁定依赖、关闭应用构建层缓存。双 Worker 返回 4 个预期状态，答案摘要和源码坐标均与发布前一致。 |
| 重复请求与隔离 | 5 个并发 HTTP 请求包含一次同键同参重发，得到 4 个 202 和 1 个 200，业务结果共 4 条。同键异参 409。正式版拒绝 6 种故障参数，两条故障路由返回 404。 |
| 规划回执落库后终止 Worker | 回拉演练单次 6.53 秒，制作首页截图的独立演练单次 6.33 秒。计时从发起终止到轮询观察到任务完成，含等待租约过期。两次均由另一 Worker 接管、复用一次回执、写一条结果。 |
| 本地 Qwen 接入 | `Qwen3-4B-Instruct-2507-Q4_K_M`，CPU 4 线程、单槽。给同一条显式三跳题附加列名要求和批次标识，两次执行各有 1 次实际返回、192 Token 和 9 个相同来源。第一次宿主机读取 WSL 结果超时，后续取回原记录，另一次完整复验通过。只有 1 道不同题。 |

上述旧版工作台截图均来自独立本地实例。查询页和消歧面板经浏览器实际提交，演练页按已完成的任务 ID 回查。截图隐藏标识并展开事件列表。可用 [check.py](../check.py) 重新生成带任务 ID、逐跳证据位置、状态、回执及事件的本地记录。应用 UI 含临时标识，请先检查再分享。

## Cloud37 缓存实验

要验证的问题是，多个任务反复询问同一业务关系时，复用规划选择能节约多少推理。Cloud40 沿用了 [Cloud37 的规划与缓存逻辑](../app/durable/shared.py)，并使用[容器适配层](../app/durable/entry.py)。以下是历史运行记录的脱敏汇总，未在新发布包上重新测量吞吐。

- **固定条件**　Nightingale、Coze Studio、Apache DevLake 三个已见仓库。每轮相同的 24 道计分题和 3 道初始澄清探针，4 轮题序不同。两名 Worker、双客户端闭环，40 ms 轮询。Qwen3-4B-Instruct-2507 Q4_K_M，llama.cpp 仅 CPU 4 线程，单槽、上下文 4,096，温度 0，种子 42。每批重启推理进程并用 8 条题外输入预热。计时排除启动和预热。
- **对照条件**　`baseline` 为同机 Cloud36 复跑。`cold` 在每轮开始前清空跨任务选择。`mixed` 在同轮重放前按预定位置去掉奇数位记录，保留 13 个位置的可用选择。未按答案或难度选择命中。条件运行顺序未随机交叉，小幅差异可能来自机器波动。
- **什么能复用**　只有相同作用域、版本、输入及候选等约束通过，且来源任务已成功的签名选择才可复用。新任务仍独立执行工具与校验。每组 108 次任务中 84 次需要规划选择，另 24 次由确定性路径处理。混合组命中 37 次，余下 47 次实际调用。并发合并在该正式批次中没有命中。
- **准确性**　每轮 18/24。6 道错误分别出现在字段、单跳和多跳题中，每类 2 道。举例说，从智能体的草稿库绑定定位数据库草稿，这道题在三种条件的四轮中均未答对。混合组 37 次命中里有 11 次复用了错误选择。与基线的答复及来源一致，仍可能答错。三道初始澄清探针独立检查，不计入主集分母。
- **成本边界**　与同期复跑相比，混合重放的总 Token 从 27,520 降到 15,821。若把首次填充及混合重放两批一起计费，合计 43,341 Token，相对两批基线的 55,040 Token，节省约 21.26%。这项折算不包含构造实验状态的开销，也不代表线上命中率。

### 如何复核数字

[rounds.csv](rounds.csv) 仅含每轮统计和最慢 6 个延迟，不包含原始问题、用户输入、主机路径、任务标识或原始跟踪。下列命令在仓库根目录运行，使用标准库重算首页的三行数值。历史题库和内部实验脚本不在发布包内，不能通过 `ft.py reproduce` 重跑这组性能对照。

```sh
python3 - <<'PY'
import csv
from pathlib import Path

with Path("docs/rounds.csv").open(encoding="ascii") as f:
    rows = list(csv.DictReader(f))
for arm in ("baseline", "cold", "mixed"):
    runs = [r for r in rows if r["arm"] == arm]
    assert len(runs) == 4 and all(int(r["tasks"]) == 27 for r in runs)
    def total(k):
        return sum(int(r[k]) for r in runs)
    rate = 60 * total("tasks") / sum(float(r["wall_s"]) for r in runs)
    tail = [float(r[f"slowest_{n}_ms"]) for r in runs for n in range(1, 7)]
    p95 = sorted(tail, reverse=True)[5] / 1000
    print(arm, round(rate, 2), round(p95, 2), total("calls"), total("tokens"),
          f'{total("correct")}/{total("graded")}')
PY
```

`wall_s` 是每轮从首次提交到最后一次观察到终态的时间。108 次全部成功，吞吐按总成功任务数除以总墙钟时间计算。端到端 P95 取 108 条延迟升序第 103 条，即第 6 慢。每轮保留最慢 6 条就足以复算三组 P95。各轮 P95 不可直接求平均。Token 只累计已观察到的模型实际返回。
