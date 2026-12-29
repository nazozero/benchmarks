# RESP2 性能基准

[English](README.md) · **简体中文** · [仓库首页](../README.zh-CN.md)

比较独立 RESP2 服务端的吞吐量、P50、P99 和资源占用。报告默认展示共同负载的综合帕累托前沿，选择单项负载可查看实测值。越往右吞吐量越高，越往下 P99 越低。

[实测结果](https://nazozero.github.io/benchmarks/resp/#results) · [测试方法](https://nazozero.github.io/benchmarks/resp/#methods) · [负载说明](https://nazozero.github.io/benchmarks/resp/#workloads) · [可信证据](https://nazozero.github.io/benchmarks/resp/#trust)

## 选择运行方式

| 目标 | 命令 | 执行范围 |
| --- | --- | --- |
| 预览八库计划 | `bash run-eight.sh --incremental` | 核验历史证据，预览复用项与待校准配置，不启动服务 |
| 增量补测 | `bash run-eight.sh --incremental --run ./runs/batch-01` | 使用新目录，只测待测项，不设两小时上限 |
| 限时运行基础矩阵 | `bash run-eight.sh ./runs/base-01` | 全新测量，预计完整预设超出两小时预算时停止 |

### 多核扩展性

使用 `bash run-eight.sh --incremental --scaling` 预览。正式执行时追加 `--run ./runs/scaling-01`。复现原有 L3 隔离布局时设置 `RESP_ISOLATE_L3=1`。拆分任务时每台机器都要传入 `--scaling`。

按可用配额选择 1、4、8、16 和机器上限，去重后每档测 10 项。GET 和 SET 固定 128 连接、64 B 值、8,192 个键，分别测 P1 和 P16。其余为 MIX、READ95、INCR、HSET、ZADD 和四键 MGET。每项正式测量 12 轮，每轮 3 秒，另加两次 A/A 对照。仅复用签名核验通过且条件匹配的结果。沿用原有 16 vCPU 布局时，每库 40 项中可匹配 14 项，新增 26 项。线程配置确定后，预览中的 `client_build_mismatch` 会列出仅因计时客户端构建不同而未复用的项目。每项只检查实际计时客户端，单独重建 memtier 不会使其他条件一致的 HSET、ZADD 失效。计时外的准备工具按源码摘要核对。原七库与 nazo-state 0.2.2 的客户端构建不同，统一构建时无法同时复用全部 112 项。服务端构建、配置或环境改变也可能增加待测项。本方案不测持久化、大数据集、稳定性或向量。

## 准备 Linux 环境

建议选用空闲的 Linux 服务器，减少其他任务对测量的影响。准备 Python 3.11+、OpenSSL 3、Git、可读的 procfs 和 sysfs，以及 cgroup CPU 统计。增量模式还需要 Rust 1.70+ 和允许执行程序的临时目录。使用官方发布包或项目推荐方式安装 [memtier_benchmark](https://github.com/redis/memtier_benchmark/tree/609d7a188b806ff00ac3472c7f8f486e74c72d00) 和参测服务。

八库预设从 `PATH` 查找以下程序，斜杠分隔可替代的名称。

```text
memtier_benchmark   nazo-state-server   redis-server    valkey-server
kevy / kevy-server  kividb              keydb-server    GarnetServer
dragonfly / dragonfly-x86_64 / dragonfly-aarch64
```

只使用可信的前台程序和临时数据目录。测试环境不要接入生产数据或凭据。

## 预览与执行

```bash
git clone https://github.com/nazozero/benchmarks.git
cd benchmarks/nazo-state
bash run-eight.sh --incremental
```

先检查预览结果。归档测试使用 48 vCPU，服务端分配 16 vCPU，客户端分配 32 vCPU。该配置下共有 **19 项基础场景、19 项命令场景和最多 6 项数据集对照场景**。增量模式按 Linux CPU 亲和性、SMT 拓扑和 cgroup 配额自动分配。64 个可用逻辑 CPU、每核双线程时按 24 + 40 分配。GET 和 MIX 在 1、4、8、16、24 vCPU 档运行，其余场景使用最大档。含六项数据集对照时共有 46 项。客户端可用 40 个逻辑 CPU，128 连接的 memtier 场景使用 32 个工作线程。

```bash
bash run-eight.sh --incremental --run ./runs/batch-01
python3 -m http.server 8000 --bind 127.0.0.1 --directory ./runs/batch-01/site
```

打开[本地报告](http://127.0.0.1:8000/resp/)。只对外提供 `site/` 目录，`raw/` 原始资料留在本地。以上命令不会将结果上传到 GitHub。

### 如何复用已有结果

- 工具核验公开归档和输出父目录下最近一次核验通过的报告。预览时从当前目录查找本地历史，也可用 `--previous PATH` 指定已完成的运行目录。
- 新增量计划对每库每个待测场景在前后六轮各复测一次。分析页和 CSV 展示同轮吞吐量与 P99 的对称百分比偏差，复测不进入成绩。
- 双机时在装齐各库的机器上用 `bash run-eight.sh --incremental --split assignments` 预览分配。将生成的两份清单分别复制到对应机器，执行 `python3 -B auto.py --incremental --services assignments/services-1.json --run run-1`，第二台将两个 1 改为 2。两端使用相同历史和客户端构建。分配器依据归档耗时与待测项估算，未校准的库按全量重测，大组每窗口每 GiB 暂按额外 6 秒估算。每台只运行所分配的服务。
- 每次复用一个完整的 12 轮场景。服务端二进制、启动参数、环境、客户端和负载定义均须匹配。只更新 nazo-state 二进制时，该库全部重测，其他条件未变的库继续复用。
- GET、MIX（95% 读）和 HOT（Zipf，s=1）在最大核数档分别对照大小数据集，值均为 1 KiB。预览显示按服务端 L3 和可用内存调整后的载荷字节数或跳过原因。每个窗口额外耗时包括预填充和全量回读。
- 队列场景合并统计 LPUSH 和 RPOP，综合计算只计一次。基础矩阵使用 memtier，新增 19 项使用逐条校验响应的 RESP2 客户端。不支持的命令单列，综合图只计算各库共同支持的场景。

### 自动校准服务端线程

Redis 和 Valkey 校准 I/O 线程，KeyDB 校准服务工作线程。其他预设保留原有核数分配或原生调度。自定义程序可在启动参数中使用 `{threads}` 开启校准，`{cores}` 仍代表分配的 vCPU 数。

每档候选线程数分别进行两轮流水线 GET 和混合读写试跑，第二轮反向执行。取两项吞吐中位数的几何平均，得分相同时优先选择较少线程。同档所有正式场景使用同一设置，试跑不计入成绩。预览时列出待校准的候选值。签名记录匹配时复用既有校准，实际线程配置改变时仅重测对应服务和核数档。

## 如何读图

只要有一项共同有效的负载，就能展示观测前沿。图中标出纳入计算的场景数。配对检验结果和统计覆盖率不影响这个视图。

等效核数按服务端进程 CPU 秒数除以请求测量秒数估算，分母不含客户端退出等待。服务端 CPU 使用率为等效核数占分配 vCPU 的比例。进程计时包含少量启动和收尾开销，估算值可能略高于 100%。吞吐量直接展示实测数值。

新测试的客户端繁忙度**超过 95%** 才提示，正好 95% 不触发。基础矩阵校准时优先选择满足该条件的共同并发档。如果所有档位都超出，仍按表现最好的共同档位测量。仅凭繁忙度无法判断服务端是否达到峰值。

## 选择其他服务

下列命令都只预览。选择其中一种，追加 `--run 新目录` 即可执行。

```bash
python3 -B auto.py --incremental --preset redis valkey
python3 -B auto.py --incremental --services services.json
```

`services.json` 示例包含一个预设和一个自定义程序。自定义启动参数必须包含 `{port}` 占位符。

```json
{
  "reference": "redis",
  "candidate": ["/opt/example/server", "--bind", "127.0.0.1", "--port", "{port}", "--threads", "{cores}", "--dir", "{dir}"]
}
```

## 复核已发布结果

在 Linux 上从本目录执行，两个目标目录均须尚未创建。复核无需启动数据库或压测客户端。

```bash
git clone --depth 1 --branch gh-pages https://github.com/nazozero/benchmarks.git ../gh-pages
python3 -B pages.py ../gh-pages ../verified-site
```

复核程序检查签名、两份 RFC 3161 时间戳和文件摘要，再逐窗口重算指标。在线测量向 FreeTSA 发送 SHA-256 摘要和时间戳协议元数据。缺少时间戳时不能发布。质量记录和配对统计检验独立于实测结果发布。

[完整测试协议](PROTOCOL.zh-CN.md) · [正确性测试](correctness/README.md) · [嵌入式验收](acceptance/README.md)

## 向量检索

在独占的本地测试实例上执行，避免业务流量和其他索引干扰。工具通过 RESP2 创建随机前缀的测试数据，结束时清理自己的索引和键。默认探测 VSIM、FT 和 IDX，指定接口时使用下列命令。

```sh
python -m correctness.vector check check.json --api vsim
python -m correctness.vector bench a.json --api vsim --count 1000 --dim 128 --queries 100 --k 10 --rounds 12 --recall 0.95
python -m correctness.vector review a.json b.json
```

端口默认 6379，可用 `--port` 指定。每次生成新文件。主正确性套件也包含三个 vector.cosine-* 用例。使用已知答案验证方向、尺度、排序、维度错误、更新、删除与重新插入。对异步索引给出最多 5 秒的可见性等待。

性能路径使用固定种子生成归一化 FP32 向量，以双精度穷举计算余弦近邻。逐键自查并预热后，单连接 P1 分轮打乱同一批查询。每轮记录查询顺序、返回 ID、耗时、Recall@K、QPS、P50/P95/P99。写入速率不包含建表和可见性检查。召回率每轮均须达标，低于目标的结果保留并标记 below_recall。复核会重新生成数据与答案，检查原始记录和指标的一致性。

这是小规模合成检索基线。并非多客户端饱和吞吐测试。不同接口使用各自默认索引参数，VSIM 指定 NOQUANT。比较时固定服务端版本、资源预算和运行条件，每库事先选择一条接口，分别报告召回率和性能。复核不能证明机器等价或原始记录未被篡改。该独立性能命令未接入正式发布流程。

## Linux 自动正确性验证

在独立的 Debian 12 x86-64 测试环境中以 root 身份执行 `bash run-correctness.sh runs/check01`。自动安装构建依赖，解析官方发行包、模块与运行时，启动隔离实例，运行含脚本的公开用例并生成带时间戳的八库对照。同一矩阵包含负向测试、时序、进程恢复、显式同步和 TLS 检查。可用 `negative.`、`blocking.`、`storage.` 筛选。系统不支持混合密钥组时自动构建独立的 OpenSSL 3.5.10 客户端。加 `--prepare-only` 仅准备环境，或用 `--preset redis valkey` 选择部分服务。无需 Docker 守护进程。Valkey 从官方镜像提取模块与配套库，仅调整独立副本的 ELF 加载路径。Garnet 使用匹配的 .NET 与 RandomAccess 存储。nazo-state 通过官方 PGO 入口构建 main 全特性版。首次解析的版本缓存在 `${XDG_CACHE_HOME:-$HOME/.cache}/resp-official`，需要新版本时指定新的 XDG_CACHE_HOME。安装失败单独报告，不计作不支持。

## 百万级高召回率专项

在独占 Linux 机器上执行 `bash run-vectors.sh --high-recall ./high01` 仅启动[高召回率专项](VECTOR_HIGH.md)。默认参测库为 nazo-state、Redis、KiviDB、Dragonfly、Kevy。目标为 Recall@10 ≥ 95%、99%、99.9%。重复使用同一目录可续测。用原始数据集和 `python3 -B vector_high.py review ./high01` 在本地复核。

Valkey 和 Garnet 的向量索引构建表现不佳，耗时过长，因此停止这两库的向量性能测试。当前报告和下载包已移除两库的历史向量成绩。其他性能测试及正确性验证不受影响。

## Linux 向量矩阵

在独占的 Linux 机器上准备 Python 3.11+、venv、OpenSSL 3 和服务端。执行以下命令会启动真实测试。重复使用同一输出目录可续测。

```sh
bash run-vectors.sh ./run01
python3 vector_run.py review ./run01 --export ../website/resp/vector
```

启动器在用户缓存中安装固定版本的 NumPy、h5py，默认自动准备上述五个向量服务，下载 [ANN-Benchmarks GloVe 100 angular](https://github.com/erikbern/ann-benchmarks) 并冻结文件摘要。复核导出也需要这两个 Python 包和相同数据文件。可用 `--data` 指向带 angular 属性和 train/test 数组的本地 HDF5，或用 `--services` 指定 JSON 映射。值支持预设名、含 {port} 的参数数组，或含 preset、url、sha256 的独立可执行文件描述。后者使用 HTTPS 下载并核对摘要，不解包、不替换系统软件。自定义命令须在前台仅监听 127.0.0.1，使用独立工作目录。自定义命令自行管理模块与运行时。仅使用可信来源的命令和程序。

按物理核拆分客户端与服务端，1、4、8、16 和可用上限去重。并发 1、4、16、32 受客户端核心数限制。按 FT、VSIM、IDX 顺序选择首个支持的接口。精确计算 512 条 FP32 查询的余弦近邻。前 128 条校准默认参数及 EF 16、64、256，记录达标设置中 P99 最低的一档，正式测试覆盖所有支持的设置。余下 384 条每轮各重复 8 次，按轮次统一洗牌。独立建索引 3 次，每次 4 轮，第 3、9 轮另做 A/A。报告展示实际测得的参数点，95% 区间来自以建索引批次为单位的 2,000 次 bootstrap 重采样，不能代表跨机器差异。客户端峰值繁忙度超过 95% 时保留结果，不推断极限。建索引耗时取三次中位数，包含写入、索引总量检查和抽样可见性等待，内存为采样 PSS。最高档另测 300 秒单连接稳定性及支持 always 配置时的独立进程恢复。完整性检查见正确性套件 storage.vector-*，everysec 要求同步屏障。

v3 启动器会按需准备 Rust 编译器，离线运行需提前安装。每次建索引使用一条连接，按数据集顺序以原始 FP32 字节写入，每批最多 64 条。每条新增都须返回整数 1，最后核对 PONG。仅写入使用流水线。查询请求在计时前编码，每条连接收到完整回复才发下一条。逐条检查近邻 ID、重复项和双精度余弦排序。两次 A/A 使用对应轮次的相同查询顺序，不计入 12 轮统计。按服务和核数档分条保存签名覆盖的 gzip JSON Lines 证据，包含三次校准、每条查询的近邻及耗时。复核工具仍支持 v2 归档。

仅发送计划和完成清单的摘要到 FreeTSA。按独立建索引批次验签续跑，仅复用完整批次，中断批次重建后重新测量。输出目录含私钥和诊断信息，禁止直接上传。只有正式复核导出的白名单文件可放入 Pages 数据目录。`--offline` 仅限本地验证，不可发布。可通过已安装依赖的 Python 直接运行 vector_run.py run 避免启动器联网。
