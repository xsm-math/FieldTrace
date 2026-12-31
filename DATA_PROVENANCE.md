# 数据来源、授权范围与转换

[机器可读清单](DATA.json) · [许可与署名](NOTICE.md) · [第三方原文索引](third_party/README.md)

本项目对贡献者有权许可的编排、选择与整理采用 [Apache-2.0](LICENSE)。上游代码中的标识、片段与附带声明按各自原许可保留。字段投影与短词目录是 FieldTrace 的处理结果，原作者没有发布或背书这些关系推断。请勿将图中推断边当作数据库声明。

## 固定数据源

|标识|上游与范围|实体|含别名实体|别名赋值|引用文件|
|---|---|---:|---:|---:|---:|
|night|[Nightingale v9.4.1](https://github.com/ccfos/nightingale/tree/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c) 全仓|62|62|220|133|
|coze|[Coze Studio v0.5.1](https://github.com/coze-dev/coze-studio/tree/72cecff858a5a18662c5d9d1a4764c53ebc98317) backend|53|53|165|197|
|lake|[Apache DevLake v1.0.3](https://github.com/apache/incubator-devlake/tree/6282a4229b045c53584e19c2ab3489c778f0bcfa) backend|492|483|1,588|698|

三仓使用固定归档与提交号。图内文件按根 Apache-2.0、各文件声明及适用的 NOTICE 处理。Coze 中包括代码生成器输出，Nightingale 有未单独标明许可的源文件。原始 LICENSE、Coze AUTHORS 和 DevLake NOTICE 按字节保存在 third_party。仓库中另有与图无关的第三方插件和前端素材，不能将根许可推及所有文件。

## 图、行号与源码工具

`app/reports/flow14` 源于静态分析。FieldTrace 提取声明、列名、标签位置、推断谓词及证据坐标，再做消歧和结构化连接。随源代码提供的三份图将 Text、Tag 和 Predicate 改为区间引用，程序归一化的等式以结构化列对表示。图仍含项目名、文件名、实体和列标识等元数据，适用的原始署名见 [NOTICE](NOTICE)。

构建阶段借助 BuildKit 只读挂载三份本地校验过的 ZIP，不执行上游项目。`hydrate.py` 按坐标恢复图，验证规范化内容的 SHA-256，再从登记位置生成受限行表。只读 source 工具检查行表摘要及坐标集合。完整仓库、嵌套组件和无关源码不会复制进最终镜像。恢复出的图及证据行仍有上游内容，仅供本地运行。完整 ZIP 会保留在用户本机的 `.data` 缓存中。不要对外分发该缓存或运行镜像。

## 语义目录

`app/reports/flow13/words.json` 由 FieldTrace 的历史任务生成。输入包括同一批公开提交中的结构名、表名、包路径、列、有限长度的注释。使用 [Unsloth Qwen4-35B-A3B-GGUF 固定修订](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/3260a77d6f04ad2a5b227b1915b6a1d148140fad) 的 UD-Q8_K_XL，通过 llama.cpp b13418 在自行启动的实例内推理。服务端分批生成短词，处理器拆分、限长、过滤并按实体去重。该词表没有用本次本地推理验收模型重新生成。原始提示、调用记录、模型权重及评测答案不随包交付。

核对过的[量化仓许可证](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/blob/3260a77d6f04ad2a5b227b1915b6a1d148140fad/LICENSE)和 [Qwen 官方仓许可证](https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/c93e56b88723044caa5fb44d752795e41f7a0cc8/LICENSE)均为 Apache-2.0，原文哈希一致。两个量化分片的 LFS 摘要与历史记录一致。量化卡仅声明基座项目，未固定训练来源的精确提交。清单的官方修订对应分词器和许可证核验，不作为量化训练链的证明。量化仓内另外提供的 DFlash 文件没有被选用。未发现对这组检索短词另设的输出许可要求。模型许可和生成输出的权属应分别判断。

共 607 个实体，598 个有别名，合计 1,973 次赋值、1,835 个不同短词。允许实体间重名。9 个没有可用别名，保留结构检索。部分短词与源码注释有字面重合，沿用原项目的署名和许可边界。短词只作召回提示，不能充当实体或关联证据。公开清单固定已审查的结果，支持离线校验与使用，不承诺重新推理可逐词复刻。

## 核验范围

`python3 -B rights.py` 核对根许可证、原始署名、依赖通知、三份图、词表摘要与统计。`python3 -B ft.py reproduce` 还会核对完整源码与恢复出的行表。哈希用于识别变更，不能证明唯一著作权人或第三方最终授权。修改上游版本、替换词表或增加新模型时，应重新检查来源、许可、署名、内容范围和哈希，并更新清单。
