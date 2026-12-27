# FieldTrace

**Source-grounded Schema Agent for Go repositories**  
面向 Go 业务源码的结构化字段检索、关联路径推理和证据驱动 Agent。

FieldTrace helps answer questions such as “which database column stores this field?” and “how is an order connected to its customer?” It extracts a graph from source code rather than relying only on unstructured text similarity. Answers and candidate paths carry source locations; inferred relations are distinguished from explicit ORM declarations.

![Go](https://img.shields.io/badge/Go-1.22%2B-00ADD8?style=flat-square) ![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square) ![MCP](https://img.shields.io/badge/MCP-read--only-4B5563?style=flat-square)

## Architecture

```mermaid
flowchart LR
  A["Go source"] --> B["AST + ORM extraction"]
  B --> C["Entity / field / relation graph"]
  C --> D["lookup / describe / path"]
  D --> E["Read-only MCP adapter"]
  E --> F["Agent planner"]
  F <--> G["Go bounded job runtime"]
  F --> H["Evidence-based answer / clarification / refusal"]
```

Three layers:

- **Indexing:** Go AST parsing, GORM/XORM tags, source locations, field lookup, candidate graph paths, composite relations and alternative keys.
- **Tools:** a small Python MCP stdio adapter with argument validation and three read-only queries. No database credentials, SQL execution or execution of scanned source are required.
- **Runtime:** a bounded Go job executor with a separate planner/adapter contract, idempotent request ID checking, cancellation and deadlines, selective retry, token budget and file checkpoints. It binds to loopback by default. Unit tests use a local mock planner rather than a hosted model.

## Try the public demo

Requirements: Go 1.22+ and Python 3.10+. The selected public core uses only standard libraries.

Linux/macOS:

```sh
go test ./...
go vet ./...
go build -o fieldtrace .
printf '%s\n' '{"tool":"lookup","query":"display_name"}' '{"tool":"path","entity":"Order","target":"Customer"}' | ./fieldtrace ./examples/shop
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python3 agent_tools.py ./examples/shop
```

Windows PowerShell:

```powershell
go test ./...
go vet ./...
go build -o fieldtrace.exe .
'{"tool":"lookup","query":"display_name"}','{"tool":"path","entity":"Order","target":"Customer"}' | .\fieldtrace.exe .\examples\shop
'{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python agent_tools.py .\examples\shop
```

The included synthetic shop fixture has two entities and four fields. Lookup returns `Customer.Name → display_name` at `models.go:5`. The path query returns the declared relation `Order.customer_id = Customer.id` and ORM evidence at line 11.

## Evaluation highlights

The following refer to the **larger research workspace**, not only the public core snapshot. See [evaluation notes](docs/evaluation.md) for scope and limitations.

| Experiment | Result | Evaluation scope |
|---|---|---|
| Flow8 / P0 — Schema question answering | 147/150, matched BiSchemaLink; 89.37% fewer input + output tokens | Same model and graph, previously seen KubeOperator questions |
| Flow14 → Flow15 — first-pass relation evidence | 141/210 → 183/210 (67.14% → 87.14%) | Previously seen Nightingale, Coze Studio and Apache DevLake relation questions |
| Flow15 — field retrieval and negative controls | 102/114 target fields; 85/90 ambiguous target candidates; 36/36 negative cases with empty retrieval | Candidate recall only, not answer accuracy |

No claim of unseen-repository generalization or production deployment. Evidence coverage does not establish correct generated SQL.

## Repository layout

| Path | Responsibility |
|---|---|
| `main.go`, `scan.go`, `facts.go`, `graph.go`, `alternate.go` | Runnable baseline static analyzer and JSONL queries |
| `agent_tools.py` | MCP stdio adapter |
| `runtime5/` | Go local job runtime and mock-backed tests |
| `examples/shop/` | Synthetic runnable two-entity example |
| `docs/evaluation.md` | Aggregated results and research limitations |
| `docs/benchmark-summary.csv` | Selected aggregate metrics |

**Verification of the public extract:** 15 Go tests (10 analyzer + 5 runtime), `go vet ./...`, CLI lookup and relation path, and MCP tools/list + lookup passed in an isolated Windows workspace with Go 1.27.5.

This is a selected, runnable **public core and project showcase**, not the entire evolving experimental workspace or a full reproduction bundle of Flow15. The later research modules and original records are not included. Third-party source archives, model weights, test data and local logs are excluded.

## Methods and references

- [Go AST](https://pkg.go.dev/go/ast), [GORM associations](https://gorm.io/docs/associations.html), [Model Context Protocol](https://modelcontextprotocol.io/)
- [GoClub](https://goclub.space/docs/project-study/) and [Learn Claude Code](https://learn.shareai.run/zh/) informed early tool workflow exploration.
- [BiSchemaLink](https://github.com/mahadi-nahid/BiSchemaLink), [Graph-Link](https://proceedings.mlr.press/v306/zhong26s.html) and [AutoLink](https://github.com/wzy416/AutoLink) informed later research comparisons and retrieval design.

Project portfolio: [xsm-math](https://github.com/xsm-math) · [Earlier projects](https://github.com/xsm-math/project-archive)
