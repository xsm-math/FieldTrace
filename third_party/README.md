# FieldTrace 依赖与数据来源

[CycloneDX 1.6 清单](components.cdx.json) · [依赖哈希及原始文件索引](inventory.json)

本清单覆盖发布版 Linux amd64 运行依赖和静态数据来源。按实际锁定版本检查归档，不安装或执行第三方包。原文按字节保留，相同文本共用文件，文件名即 SHA-256。下面的标识参考 [SPDX](https://spdx.org/licenses/)。同一条目包含的作者、专利、NOTICE 或内嵌组件文本请一并查阅。

## 范围与待核项

- Python 依赖共 76 个，逐个比对 wheel 的 SHA-256、包名与版本。75 个有随附文本。优先采用 License-Expression，旧格式参考 License 和分类器。sqlite-vec 的 wheel 未附许可证，主页与作者使用占位信息。已另外保存 [v0.1.9 对应提交](https://github.com/asg017/sqlite-vec/tree/e9f598abfa0c06b328d8fe5da9c3760cce74be10) 的两份原文。元数据没有明确两种许可的连接关系，清单保留原声明，未推断 AND 或 OR，也未证明二进制与上游源码可重现构建。
- Go 直接依赖 5 个，间接依赖 13 个。按 [Go 模块校验算法](https://pkg.go.dev/golang.org/x/mod/sumdb/dirhash#Hash1)重算每个源码 ZIP 的 h1 并匹配 go.sum，归档 SHA-256 另存。清单按 go.mod 声明范围统计，未分析最终可执行文件实际链接了哪些包。
- 数据输入来自下列三个固定提交的 Go 项目与 Qwen 分词器四个文件。核对归档 SHA-256、提交标记和根许可证。DevLake 的 NOTICE 也已保留。原项目的两个历史恢复包仅记录摘要。构建时获取的源码和分词器与随本发布版提供的字段图、证据坐标、业务词表需分开看待。构建时还原受限证据集，完整 ZIP 不进入运行镜像。生成模型、原始项目范围、筛选边界和衍生变更见 [来源说明](../DATA_PROVENANCE.md)。
- psycopg、psycopg-binary 和 psycopg-pool 的元数据标为 LGPL-3.0-only。补充 [GPLv3 参考文本](sources/GPL-3.0.txt)，依据 [SPDX 版本库](https://github.com/spdx/license-list-data/blob/v3.26.0/text/GPL-3.0-only.txt)。certifi、meteorjson 涉及 MPL-2.0。上述声明和上游许可文本均应结合实际交付形式复核。
- wheel 内共发现 34 个 .so 或带版本后缀的共享对象，其中 14 个位于 psycopg-binary 的 .libs 目录。[官方安装说明](https://www.psycopg.org/psycopg3/docs/basic/install.html)亦说明其附带客户端库。清单保留共享对象文件名和哈希，未将顶层包的许可自动套用到内嵌库、静态链接内容。分发镜像、预编译程序或离线依赖包前，需单独完成相应组件、系统包、工具链、源码提供方式及通知要求的复核。
- 该清单不含基础镜像、数据库及消息代理的系统级依赖、集群插件，也不含推理模型权重或推理服务。这里只登记分词器文件，未对整套模型作授权判断。本项目自有贡献采用 [Apache-2.0](../LICENSE)，第三方许可和署名继续保留，详见 [NOTICE](../NOTICE)。

## 逐项清单

链接指向完整上游条目。详细原始归档成员路径见 inventory.json。以同一许可证文本开头的多个条目仍各自保留项目来源。

### 输入仓库

|组件|固定版本|许可标识或原声明|证据原文|
|---|---|---|---|
|[coze-dev/coze-studio](https://github.com/coze-dev/coze-studio/tree/72cecff858a5a18662c5d9d1a4764c53ebc98317)|v0.5.1|Apache-2.0|[AUTHORS](texts/c7753ba152a5a30242a6b80bd1761a96b517323e75cea9c1d57e30984883a8c4.txt) · [LICENSE-APACHE](texts/69849221bfb90053de2134ef5e6d540287b4b98062326492f1f96f5da685524b.txt)|
|[apache/incubator-devlake](https://github.com/apache/incubator-devlake/tree/6282a4229b045c53584e19c2ab3489c778f0bcfa)|v1.0.3|Apache-2.0|[LICENSE](texts/46b9d747c147eb72a69548353749b84a699ca8744d822068fc9fbec7bbcea0ad.txt) · [NOTICE](texts/f330981afea891a3bbfd1e82beca6466e78f2a255b1de9c987e5efcd3e70f0cf.txt)|
|[ccfos/nightingale](https://github.com/ccfos/nightingale/tree/d62bd97e68eaf0b1d9fcb4a7f6534d6340d79d4c)|v9.4.1|Apache-2.0|[LICENSE](texts/c8fa34b0ac604b7adecb8c1907d60a57d8e4365c08fe6cf5b5e9b226d62ec15b.txt)|

### 分词器

|组件|固定版本|许可标识或原声明|证据原文|
|---|---|---|---|
|[Qwen/Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B/tree/c93e56b88723044caa5fb44d752795e41f7a0cc8)|c93e56b88723044caa5fb44d752795e41f7a0cc8|Apache-2.0|[LICENSE](texts/bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a.txt)|

### Go 模块

|组件|固定版本|许可标识或原声明|证据原文|
|---|---|---|---|
|[github.com/cespare/xxhash/v2](https://pkg.go.dev/github.com/cespare/xxhash/v2@v2.3.0)|v2.3.0|MIT|[LICENSE.txt](texts/f566a9f97bacdaf00d9f21dd991e81dc11201c4e016c86b470799429a1c9a79c.txt)|
|[github.com/go-logr/logr](https://pkg.go.dev/github.com/go-logr/logr@v1.4.3)|v1.4.3|Apache-2.0|[LICENSE](texts/b40930bbcf80744c86c46a12bc9da056641d722716c378f5659b9e555ef833e1.txt)|
|[github.com/go-logr/stdr](https://pkg.go.dev/github.com/go-logr/stdr@v1.2.2)|v1.2.2|Apache-2.0|[LICENSE](texts/c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4.txt)|
|[github.com/google/uuid](https://pkg.go.dev/github.com/google/uuid@v1.6.0)|v1.6.0|BSD-3-Clause|[LICENSE](texts/0a8d61ed3cbfd5312326e8126c31ce9c627a283adc99131b56896d29ada04b2d.txt)|
|[github.com/jackc/pgpassfile](https://pkg.go.dev/github.com/jackc/pgpassfile@v1.0.0)|v1.0.0|MIT|[LICENSE](texts/adb1663fda031df8f4344aa68f299fd87d80353e31339406742ded21dae65702.txt)|
|[github.com/jackc/pgservicefile](https://pkg.go.dev/github.com/jackc/pgservicefile@v0.0.0-20240606120523-5a60cdf6a761)|v0.0.0-20240606120523-5a60cdf6a761|MIT|[LICENSE](texts/fc505773403fe869ed64cc2235cdd13988a427bb7e3a7e7004a3f4b27420f8fc.txt)|
|[github.com/jackc/pgx/v5](https://pkg.go.dev/github.com/jackc/pgx/v5@v5.7.6)|v5.7.6|MIT|[LICENSE](texts/467f95e074fe23079a5623ed652619682692041b8551da27e3c2ddb9659a1507.txt)|
|[github.com/jackc/puddle/v2](https://pkg.go.dev/github.com/jackc/puddle/v2@v2.2.2)|v2.2.2|MIT|[LICENSE](texts/2d50e98a4900b4d6457a38d39c1432fdc156fc2f7b365f2e33ec9344acbb0057.txt)|
|[github.com/rabbitmq/amqp091-go](https://pkg.go.dev/github.com/rabbitmq/amqp091-go@v1.10.0)|v1.10.0|BSD-2-Clause|[LICENSE](texts/2fa3f380607b1591fa0e0962f70a1bd8b648427832abb647be85b141574be3c2.txt)|
|[go.opentelemetry.io/auto/sdk](https://pkg.go.dev/go.opentelemetry.io/auto/sdk@v1.2.1)|v1.2.1|Apache-2.0|[LICENSE](texts/c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4.txt)|
|[go.opentelemetry.io/otel](https://pkg.go.dev/go.opentelemetry.io/otel@v1.39.0)|v1.39.0|Apache-2.0|[LICENSE](texts/1ae07514be1d7bb33f0698f8d91fb51b8b9fe1463157ec1c72081a49b9bc6f40.txt)|
|[go.opentelemetry.io/otel/metric](https://pkg.go.dev/go.opentelemetry.io/otel/metric@v1.39.0)|v1.39.0|Apache-2.0|[LICENSE](texts/1ae07514be1d7bb33f0698f8d91fb51b8b9fe1463157ec1c72081a49b9bc6f40.txt)|
|[go.opentelemetry.io/otel/sdk](https://pkg.go.dev/go.opentelemetry.io/otel/sdk@v1.39.0)|v1.39.0|Apache-2.0|[LICENSE](texts/1ae07514be1d7bb33f0698f8d91fb51b8b9fe1463157ec1c72081a49b9bc6f40.txt)|
|[go.opentelemetry.io/otel/trace](https://pkg.go.dev/go.opentelemetry.io/otel/trace@v1.39.0)|v1.39.0|Apache-2.0|[LICENSE](texts/1ae07514be1d7bb33f0698f8d91fb51b8b9fe1463157ec1c72081a49b9bc6f40.txt)|
|[golang.org/x/crypto](https://pkg.go.dev/golang.org/x/crypto@v0.37.0)|v0.37.0|BSD-3-Clause|[LICENSE](texts/911f8f5782931320f5b8d1160a76365b83aea6447ee6c04fa6d5591467db9dad.txt) · [PATENTS](texts/96f408bfae65bf137fc2525d3ecb030271c50c1e90799f87abf8846d8dd505cc.txt)|
|[golang.org/x/sync](https://pkg.go.dev/golang.org/x/sync@v0.13.0)|v0.13.0|BSD-3-Clause|[LICENSE](texts/911f8f5782931320f5b8d1160a76365b83aea6447ee6c04fa6d5591467db9dad.txt) · [PATENTS](texts/96f408bfae65bf137fc2525d3ecb030271c50c1e90799f87abf8846d8dd505cc.txt)|
|[golang.org/x/sys](https://pkg.go.dev/golang.org/x/sys@v0.39.0)|v0.39.0|BSD-3-Clause|[LICENSE](texts/911f8f5782931320f5b8d1160a76365b83aea6447ee6c04fa6d5591467db9dad.txt) · [PATENTS](texts/96f408bfae65bf137fc2525d3ecb030271c50c1e90799f87abf8846d8dd505cc.txt)|
|[golang.org/x/text](https://pkg.go.dev/golang.org/x/text@v0.24.0)|v0.24.0|BSD-3-Clause|[LICENSE](texts/911f8f5782931320f5b8d1160a76365b83aea6447ee6c04fa6d5591467db9dad.txt) · [PATENTS](texts/96f408bfae65bf137fc2525d3ecb030271c50c1e90799f87abf8846d8dd505cc.txt)|

### Python wheel

|组件|固定版本|许可标识或原声明|证据原文|
|---|---|---|---|
|[aiosqlite](https://pypi.org/project/aiosqlite/0.22.1/)|0.22.1|MIT|[LICENSE](texts/ab0c171dc3ef8bf325a84bb77d855421f2611335ddf6e08816b2922c4edc0f76.txt)|
|[annotated-types](https://pypi.org/project/annotated-types/0.8.0/)|0.8.0|MIT|[LICENSE](texts/fe1049884b1a0d9342901e88e07f32925d24b3121d9972b6a6805fb9824b095d.txt)|
|[anyio](https://pypi.org/project/anyio/4.16.0/)|4.16.0|MIT|[LICENSE](texts/5361ac9dc58f2ef5fd2e9b09c68297c17f04950909bbc8023bdb82eacf22c2b0.txt)|
|[attrs](https://pypi.org/project/attrs/26.1.0/)|26.1.0|MIT|[LICENSE](texts/882115c95dfc2af1eeb6714f8ec6d5cbcabf667caff8729f42420da63f714e9f.txt)|
|[certifi](https://pypi.org/project/certifi/2026.11.20/)|2026.11.20|MPL-2.0|[LICENSE](texts/e93716da6b9c0d5a4a1df60fe695b370f0695603d21f6f83f053e42cfc10caf7.txt)|
|[cffi](https://pypi.org/project/cffi/2.1.1/)|2.1.1|MIT-0|[LICENSE](texts/5ba24ddc57067f9249add644c3afc41a5d6dc37e23433ef759d95df370b0af63.txt)|
|[charset-normalizer](https://pypi.org/project/charset-normalizer/3.5.3/)|3.5.3|MIT|[LICENSE](texts/6d0d41bfe170ac6c7dc248c9a63e254d0fb45a60d50a8257d0af92c6e249b887.txt)|
|[click](https://pypi.org/project/click/8.5.1/)|8.5.1|BSD-3-Clause|[LICENSE.txt](texts/9a8ad106a394e853bfe21f42f4e72d592819a22805d991b5f3275029292b658d.txt)|
|[cryptography](https://pypi.org/project/cryptography/51.0.1/)|51.0.1|Apache-2.0 OR BSD-3-Clause|[LICENSE](texts/3e0c7c091a948b82533ba98fd7cbb40432d6f1a9acbf85f5922d2f99a93ae6bb.txt) · [LICENSE.APACHE](texts/aac73b3148f6d1d7111dbca32099f68d26c644c6813ae1e4f05f6579aa2663fe.txt) · [LICENSE.BSD](texts/602c4c7482de6479dd2e9793cda275e5e63d773dacd1eca689232ab7008fb4fb.txt)|
|[distro](https://pypi.org/project/distro/1.9.0/)|1.9.0|Apache-2.0|[LICENSE](texts/cb5e8e7e5f4a3988e1063c142c60dc2df75605f4c46515e776e3aca6df976e14.txt)|
|[h11](https://pypi.org/project/h11/0.16.0/)|0.16.0|MIT|[LICENSE.txt](texts/37db5bb85926db28a427a25867f10b1232003aea1be69ccb851138adb8e6f361.txt)|
|[httpcore](https://pypi.org/project/httpcore/1.0.9/)|1.0.9|BSD-3-Clause|[LICENSE.md](texts/fdcb59154c74cbaba16a11242f7740bea9f23d6feb5547917d8c5f94a80392a5.txt)|
|[httpcore2](https://pypi.org/project/httpcore2/2.18.2/)|2.18.2|BSD-3-Clause|[LICENSE.md](texts/c4df125c807b0613501e943a5c92496dd11d2c16604ce396097a8dde396304d9.txt)|
|[httpx](https://pypi.org/project/httpx/0.29.0/)|0.29.0|BSD-3-Clause|[LICENSE.md](texts/4ec59d544f12b5f539a3a716fd321ac58ccd8030b465221f2c880200cdf28d8d.txt)|
|[httpx-sse](https://pypi.org/project/httpx-sse/0.4.3/)|0.4.3|MIT|[LICENSE](texts/beec67e4ee83a7af26f242bed9987aa863d6d2dfb776106aa2360c4187f31901.txt)|
|[httpx2](https://pypi.org/project/httpx2/2.18.2/)|2.18.2|BSD-3-Clause|[LICENSE.md](texts/7e7d6dbaf7fe160d39fd6e84fd02c33cab96bcbea34d36998d545bceb4a19c30.txt)|
|[idna](https://pypi.org/project/idna/3.22/)|3.22|BSD-3-Clause|[LICENSE.md](texts/1a9a4f0e3d479a27240ddd59a9137a66ab4a0f9dfdc8ca6188cc0bfd85187f04.txt)|
|[importlib-metadata](https://pypi.org/project/importlib-metadata/8.7.1/)|8.7.1|Apache-2.0|[LICENSE](texts/458502e12d97bbf64438606a20044aa85eb05fb0a8a807bb35dbec253fd1fc04.txt)|
|[jiter](https://pypi.org/project/jiter/0.21.0/)|0.21.0|MIT|[LICENSE](texts/7c7134b9f7b978c03fca875517cf398db91f19bbb8109b6685e742aa3f57468e.txt)|
|[jsonpatch](https://pypi.org/project/jsonpatch/1.49/)|1.49|BSD-3-Clause|[LICENSE](texts/4393eb6733fa1e367f41769b382f4f1be7bf0daeb1e243ed92b3f5d8bafd236f.txt)|
|[jsonpointer](https://pypi.org/project/jsonpointer/3.13/)|3.13|BSD-3-Clause|[AUTHORS](texts/4d58319d0f59c87bef5b07b3fe4db0f19c2d7d5545b034c6bf7b57c89bbef57f.txt) · [LICENSE.txt](texts/d8b24f15d472885f788a2d6e985850f264627b86012a17bb242c83f310d907e5.txt)|
|[jsonschema](https://pypi.org/project/jsonschema/4.26.0/)|4.26.0|MIT|[COPYING](texts/4f92a015a13c4d1a040bef018aa13430b4f1bc73b41b16bb846c346766de7439.txt)|
|[jsonschema-specifications](https://pypi.org/project/jsonschema-specifications/2025.9.1/)|2025.9.1|MIT|[COPYING](texts/42dcd63495f87b4eb7c7757afa379bb55a53f94afd7a5f657d9adf57236e515c.txt)|
|[langchain](https://pypi.org/project/langchain/1.7.1/)|1.7.1|MIT|[LICENSE](texts/4ec67e4ca6e6721dba849b2ca82261597c86a61ee214bbf21416006b7b2d0478.txt)|
|[langchain-core](https://pypi.org/project/langchain-core/1.9.7/)|1.9.7|MIT|[LICENSE](texts/4ec67e4ca6e6721dba849b2ca82261597c86a61ee214bbf21416006b7b2d0478.txt)|
|[langchain-mcp-adapters](https://pypi.org/project/langchain-mcp-adapters/0.3.2/)|0.3.2|MIT|[LICENSE](texts/31499b144b24d8e898681069d3cdb32aa509f4117f39d9b593f56b5a94e2af40.txt)|
|[langchain-openai](https://pypi.org/project/langchain-openai/1.8.11/)|1.8.11|MIT|[LICENSE](texts/0e9a6675825549cd637746a2a3aa6d9cc527e6d207add021435d927251017c18.txt)|
|[langchain-protocol](https://pypi.org/project/langchain-protocol/0.0.22/)|0.0.22|MIT|[LICENSE](texts/893e6e30275896912c21c77f9f7c112aba85fd985d05b26a29424cf7e511d177.txt)|
|[langgraph](https://pypi.org/project/langgraph/1.3.6/)|1.3.6|MIT|[LICENSE](texts/d9bb52f2e3540d60ff50d8f0f5b6ba649b7fd346948c4c3d086c8afb120763c7.txt)|
|[langgraph-checkpoint](https://pypi.org/project/langgraph-checkpoint/4.4.2/)|4.4.2|MIT|[LICENSE](texts/d9bb52f2e3540d60ff50d8f0f5b6ba649b7fd346948c4c3d086c8afb120763c7.txt)|
|[langgraph-checkpoint-postgres](https://pypi.org/project/langgraph-checkpoint-postgres/3.3.1/)|3.3.1|MIT|[LICENSE](texts/d9bb52f2e3540d60ff50d8f0f5b6ba649b7fd346948c4c3d086c8afb120763c7.txt)|
|[langgraph-checkpoint-sqlite](https://pypi.org/project/langgraph-checkpoint-sqlite/3.2.0/)|3.2.0|MIT|[LICENSE](texts/d9bb52f2e3540d60ff50d8f0f5b6ba649b7fd346948c4c3d086c8afb120763c7.txt)|
|[langgraph-prebuilt](https://pypi.org/project/langgraph-prebuilt/1.2.0/)|1.2.0|MIT|[LICENSE](texts/d9bb52f2e3540d60ff50d8f0f5b6ba649b7fd346948c4c3d086c8afb120763c7.txt)|
|[langgraph-sdk](https://pypi.org/project/langgraph-sdk/0.4.17/)|0.4.17|MIT|[LICENSE](texts/d9bb52f2e3540d60ff50d8f0f5b6ba649b7fd346948c4c3d086c8afb120763c7.txt)|
|[langsmith](https://pypi.org/project/langsmith/0.18.3/)|0.18.3|MIT|[LICENSE](texts/b309deba813e5bef2c128236a105d0eb74197aaf4ede3861730bdc0e5c5edfbb.txt)|
|[mcp](https://pypi.org/project/mcp/1.30.0/)|1.30.0|MIT|[LICENSE](texts/5e13dbbc1d120fc2a03cecde7c91424ae2d7de11b63d58ded2f4431e261ee50d.txt)|
|[meteorjson](https://pypi.org/project/meteorjson/3.13.0/)|3.13.0|MPL-2.0 AND (Apache-2.0 OR MIT)|[LICENSE-APACHE](texts/a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2.txt) · [LICENSE-MIT](texts/23f18e03dc49df91622fe2a76176497404e46ced8a715d9d2b67a7446571cca3.txt) · [LICENSE-MPL-2.0](texts/66a3107d5ad6a058aab753eaac2047ccb2ed0e39465dd0fe5844da3e300d5172.txt)|
|[openai](https://pypi.org/project/openai/3.76.1/)|3.76.1|Apache-2.0|[LICENSE](texts/636eb7d79da9bb6d515a4b3fd417aa26679eb3cf16396ddab4bc55fa74e616e4.txt) · [LICENSE](texts/154759c1e9eb58e42643ee43ec59d556def4d1d702d911a484c469e02f85dd5d.txt)|
|[opentelemetry-api](https://pypi.org/project/opentelemetry-api/1.39.1/)|1.39.1|Apache-2.0|[LICENSE](texts/c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4.txt)|
|[opentelemetry-sdk](https://pypi.org/project/opentelemetry-sdk/1.39.1/)|1.39.1|Apache-2.0|[LICENSE](texts/c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4.txt)|
|[opentelemetry-semantic-conventions](https://pypi.org/project/opentelemetry-semantic-conventions/0.60b1/)|0.60b1|Apache-2.0|[LICENSE](texts/c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4.txt)|
|[ormsgpack](https://pypi.org/project/ormsgpack/1.13.1/)|1.13.1|Apache-2.0 OR MIT|[LICENSE-APACHE](texts/a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2.txt) · [LICENSE-MIT](texts/23f18e03dc49df91622fe2a76176497404e46ced8a715d9d2b67a7446571cca3.txt)|
|[packaging](https://pypi.org/project/packaging/26.4/)|26.4|Apache-2.0 OR BSD-2-Clause|[LICENSE](texts/cad1ef5bd340d73e074ba614d26f7deaca5c7940c3d8c34852e65c4909686c48.txt) · [LICENSE.APACHE](texts/0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594.txt) · [LICENSE.BSD](texts/b70e7e9b742f1cc6f948b34c16aa39ffece94196364bc88ff0d2180f0028fac5.txt)|
|[psycopg](https://pypi.org/project/psycopg/3.3.11/)|3.3.11|LGPL-3.0-only|[LICENSE.txt](texts/e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118.txt)|
|[psycopg-binary](https://pypi.org/project/psycopg-binary/3.3.11/)|3.3.11|LGPL-3.0-only|[LICENSE.txt](texts/e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118.txt)|
|[psycopg-pool](https://pypi.org/project/psycopg-pool/3.3.4/)|3.3.4|LGPL-3.0-only|[LICENSE.txt](texts/e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118.txt)|
|[pycparser](https://pypi.org/project/pycparser/3.12/)|3.12|BSD-3-Clause|[LICENSE](texts/0a9e78156ae8b96caf1b4f11ac2df424b83de29736f9e757630548a6272fdf90.txt)|
|[pydantic](https://pypi.org/project/pydantic/2.14.4/)|2.14.4|MIT|[LICENSE](texts/a9e186f3ca16b5eef84318e7a701721351a00cb7b8ae3a4394b67b49e3529ef3.txt)|
|[pydantic-core](https://pypi.org/project/pydantic-core/2.50.5/)|2.50.5|MIT|[LICENSE](texts/2afdd30d54b4d62b6f488a6bcc1546e84ec5061f13f4209c03d012348783795a.txt)|
|[pydantic-settings](https://pypi.org/project/pydantic-settings/2.16.4/)|2.16.4|MIT|[LICENSE](texts/eb355a753e020346d33d83bf9769135b89fc610568ac531a01c295bcee7fd998.txt)|
|[pyjwt](https://pypi.org/project/pyjwt/2.15.1/)|2.15.1|MIT|[AUTHORS.rst](texts/925ce43461029eedbf558ec0b7cf7fc4b045def5120ebb97937c70814071cf07.txt) · [LICENSE](texts/797a7a20231d4c433e9f1911db1731d06b5828b98f499819a034f7c0f56f5ce5.txt)|
|[python-dotenv](https://pypi.org/project/python-dotenv/1.2.5/)|1.2.5|BSD-3-Clause|[LICENSE](texts/80619b7049f08c81683ad0e01f08f257a840652dd71ee83146d36658c7d2c2b9.txt)|
|[python-multipart](https://pypi.org/project/python-multipart/0.0.37/)|0.0.37|Apache-2.0|[LICENSE.txt](texts/cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30.txt)|
|[pyyaml](https://pypi.org/project/pyyaml/6.0.5/)|6.0.5|MIT|[LICENSE](texts/8d3928f9dc4490fd635707cb88eb26bd764102a7282954307d3e5167a577e8a4.txt)|
|[referencing](https://pypi.org/project/referencing/0.37.0/)|0.37.0|MIT|[COPYING](texts/42dcd63495f87b4eb7c7757afa379bb55a53f94afd7a5f657d9adf57236e515c.txt)|
|[regex](https://pypi.org/project/regex/2026.12.28/)|2026.12.28|Apache-2.0 AND CNRI-Python|[LICENSE.txt](texts/bff55ef4cdcc8c14ce259f8e8ab60e264418440d6335f4dc138273fbd506144d.txt)|
|[requests](https://pypi.org/project/requests/2.34.2/)|2.34.2|Apache-2.0|[LICENSE](texts/09e8a9bcec8067104652c168685ab0931e7868f9c8284b66f5ae6edae5f1130b.txt) · [NOTICE](texts/f5110972dedad2b4e9d314518daf3b7d72d6e02e499acd802181de6f74571dcc.txt)|
|[requests-toolbelt](https://pypi.org/project/requests-toolbelt/1.0.0/)|1.0.0|Apache-2.0|[AUTHORS.rst](texts/57df198f62c9098aac95c9b8ec1f0b8efc024080f61d5a0ed89ef4c5da3cf031.txt) · [LICENSE](texts/1f8cf8bdacd98ed6d36d0fec0c07f7765acebd6e81205962ab5146023b3c858d.txt)|
|[rpds-py](https://pypi.org/project/rpds-py/2026.12.2/)|2026.12.2|MIT|[LICENSE](texts/314e4e91be3baa93c0fb4bccc9e4e97cd643eb839b065af921782c2175fe9909.txt)|
|[sniffio](https://pypi.org/project/sniffio/1.3.1/)|1.3.1|MIT OR Apache-2.0|[LICENSE](texts/652c878488d1456361e08c3f8607fd7ba59892a14103d15cce4ff93c85b5cc8b.txt) · [LICENSE.APACHE2](texts/cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30.txt) · [LICENSE.MIT](texts/3e6dae555eb92787fc82d1d48355677f454c7f65aeb38d3f9e72bf9a3daf034b.txt)|
|[sqlite-vec](https://pypi.org/project/sqlite-vec/0.1.9/)|0.1.9|MIT License, Apache License, Version 2.0|[LICENSE-MIT.txt](sources/sqlite-vec-v0.1.9/LICENSE-MIT.txt) · [LICENSE-APACHE.txt](sources/sqlite-vec-v0.1.9/LICENSE-APACHE.txt)|
|[sse-starlette](https://pypi.org/project/sse-starlette/4.0.3/)|4.0.3|BSD-3-Clause|[AUTHORS](texts/c2ff63d2ecf128bbda8ab1b2016830a5da124202fbb97168685bb9946aed3f1a.txt) · [LICENSE](texts/80af6bfccbebd2c14d4aab96695cab9950e177190cc80f5ef819e99996883e8e.txt)|
|[starlette](https://pypi.org/project/starlette/1.11.2/)|1.11.2|BSD-3-Clause|[LICENSE.md](texts/dcb95677a02240243187e964f941847d19b17821cf99e5afae684fab328c19bf.txt)|
|[tenacity](https://pypi.org/project/tenacity/9.2.1/)|9.2.1|Apache-2.0|[LICENSE](texts/58d1e17ffe5109a7ae296caafcadfdbe6a7d176f0bc4ab01e12a689b0499d8bd.txt)|
|[tiktoken](https://pypi.org/project/tiktoken/0.14.0/)|0.14.0|MIT|[LICENSE](texts/418cb499b436128d653d79941333a5437b7be2ea9213dcc2f04d15d5d2c51d86.txt)|
|[truststore](https://pypi.org/project/truststore/0.10.5/)|0.10.5|MIT|[LICENSE](texts/33be7b7e8fa4fd19b1760e1a8ed8a668bdab852c91b692dd41424bcb725a9fca.txt)|
|[typing-extensions](https://pypi.org/project/typing-extensions/4.16.0/)|4.16.0|PSF-2.0|[LICENSE](texts/3b2f81fe21d181c499c59a256c8e1968455d6689d269aa85373bfb6af41da3bf.txt)|
|[typing-inspection](https://pypi.org/project/typing-inspection/0.4.5/)|0.4.5|MIT|[LICENSE](texts/804b59b25f2c31bd278f9202a19ae49a3945aa2664387e2d0a128c7cacc61ec3.txt)|
|[tzdata](https://pypi.org/project/tzdata/2026.6/)|2026.6|Apache-2.0|[LICENSE](texts/df58f69ea88683035d720b5375bcef0cf5aeaa98a1d098d572e0992c378deb46.txt) · [LICENSE_APACHE](texts/c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4.txt)|
|[urllib3](https://pypi.org/project/urllib3/2.8.1/)|2.8.1|MIT|[LICENSE.txt](texts/130e3a64d5fdd5d096a752694634a7d9df284469de86e5732100268041e3d686.txt)|
|[uuid-utils](https://pypi.org/project/uuid-utils/1.3.0/)|1.3.0|BSD-3-Clause|[LICENSE.md](texts/0c47f52b4c484bd04c78e7c969542eea31afe644f587f3b8a8ccce86352c6046.txt)|
|[uvicorn](https://pypi.org/project/uvicorn/0.58.0/)|0.58.0|BSD-3-Clause|[LICENSE.md](texts/efe1acf3e62fb99c288b0ec73e5a773b7268ef4320fe757ea994214e4b63c371.txt)|
|[websockets](https://pypi.org/project/websockets/17.4/)|17.4|BSD-3-Clause|[LICENSE](texts/3d6a0c050d8bec52fabad502e45fb25bd02bcadbd70dea34d447b6a0ff4e6da8.txt)|
|[xxhash](https://pypi.org/project/xxhash/4.1.0/)|4.1.0|BSD-2-Clause|[LICENSE](texts/b76e99529f3e47372029e11914a8f4b95d6313463ed5a1a5c9afe96c3e015114.txt)|
|[zipp](https://pypi.org/project/zipp/4.1.2/)|4.1.2|MIT|[LICENSE](texts/9755a18519666e5f0f4cae3daad3d7012bcae48a600b31237d75e9fe134e6683.txt)|
|[zstandard](https://pypi.org/project/zstandard/0.26.0/)|0.26.0|BSD-3-Clause|[LICENSE](texts/788fe85e53724a40b299051c4abc9cf74d42b27e7968325b80891c25f79adb4b.txt)|
