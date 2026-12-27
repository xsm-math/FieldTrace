# Evaluation notes

Selected aggregates from FieldTrace's December 2026 research reports. The public core has its own independently rerunnable synthetic tests. The following historical experiments were run in a larger local research workspace; the full implementation, raw prompts, model receipts, source graph dumps, and third-party code are not released here.

## P0: same-model comparative evaluation

- Repository: KubeOperator v3.16.4.
- 150 previously seen questions; same graph and Qwen4-35B-A3B GGUF Q8 model on A100 80 GB via llama.cpp.
- FieldTrace Flow8: 147/150; 158,197 total input/output tokens (retrieval and answer).
- BiSchemaLink reference adapter, corrected parser: 147/150; 1,488,615 tokens.
- Token reduction: 89.37%. Answer quality was tied, not improved. The comparison uses a shared graph/model and includes BiSchemaLink's model-based retrieval stages. The benefit is conditional on this architecture and dataset; it is not an equal-candidate-count retrieval superiority claim.

## Flow14 / Flow15: retrieval evidence in three Go repositories

The repositories were [Nightingale](https://github.com/ccfos/nightingale), [Coze Studio](https://github.com/coze-dev/coze-studio) and [Apache DevLake](https://github.com/apache/incubator-devlake). 150 questions each, of which 70 per repository required relational evidence. The 210 relation questions are the denominator for the main coverage metric.

| Configuration | Target tables all included | First-pass relation evidence complete |
|---|---:|---:|
| Historical Flow14 D | 151/210 | 141/210 |
| A: original identifiers | 4/210 | 4/210 |
| B: add source comments | 5/210 | 5/210 |
| C: add cached Chinese term cards | 159/210 | 152/210 |
| D: graph ranking and optional second retrieval | 192/210 | 183/210 |

Maximum 8 candidate tables and 512 first-pass input tokens. Flow15 D retrieves complete required relation equalities in 183/210 (87.14%) versus 141/210 (67.14%) for the historical Flow14 D. Each repository reached 61/70. The graph itself contained 205/210 complete target relations, so further ranking improvements cannot fix every missing graph edge.

The new selection and ranking process accounts for the increase: optional second retrieval produced **zero** additional complete hits on these questions. There were 46 gains and 4 regressions relative to Flow14 D. Multi-hop evidence remained harder (91/114) than single-hop (92/96). Extra inferred relations can be noisy.

The 450-question set was previously seen. There were no new model calls in this Flow15 experiment; cached Qwen term cards and the existing graph were reused. This evaluates candidate evidence coverage, not final answer correctness, SQL execution, generalization or production latency. There is no claim of stable 95% coverage on new repositories.

## Public core acceptance

A separate isolated copy of the released source was tested with Go 1.27.5 on Windows. Ten analyzer tests and five runtime tests passed, as did static checks. The synthetic shop lookup and declared relationship query were exercised through JSONL CLI; MCP tools/list and lookup returned expected results. These tests do not reproduce either research benchmark above.
