# RESP2 服务端基准

[独立正确性测试与发布前检查](correctness/README.md)覆盖嵌入式和 RESP，包含 Stream、Pub/Sub、阻塞命令及覆盖缺口报告。

这套工具比较同一台 Linux 主机上、同一资源预算和确认语义下的 **RESP2 闭环请求**。所有服务使用同一个 [memtier_benchmark](https://github.com/redis/memtier_benchmark/tree/609d7a188b806ff00ac3472c7f8f486e74c72d00) 二进制。没有按数据库名称切换负载的分支。

[嵌入式与恢复验收](acceptance/) 单独运行。借用读取、事务、故障恢复、开放到达和 TCP 吞吐不混排。此仓库没有导入历史胜率。

## 完整八库一键执行

在独占 Linux 服务器上准备 Python 3.11+、OpenSSL 3、Git、可用的 procfs / sysfs、cgroup CPU 统计和至少 4 个可用物理核心。将本文指定版本的 memtier_benchmark 和八个官方服务端可执行文件及其运行库装好，确保在 PATH 中可找到下列文件。脚本不会以 root 权限安装服务，也不会连接已有实例。

```text
memtier_benchmark   nazo-state-server   redis-server    valkey-server
kevy 或 kevy-server  kividb              keydb-server    GarnetServer
dragonfly 或 dragonfly-x86_64 或 dragonfly-aarch64
```

```bash
git clone --depth 1 https://github.com/nazozero/benchmarks.git && bash benchmarks/nazo-state/run-eight.sh
```

也可指定新的输出目录。脚本固定全部八个服务及 full 负载。缺依赖、能力不足或预测无法在预算内跑完即停止，绝不静默缩减。二进制参数须与 `auto.py` 的预设兼容。只预检可运行 `python3 -B benchmarks/nazo-state/auto.py --preset nazo redis valkey kevy kividb dragonfly keydb garnet --scope full`。预检不会启动程序，无法验证运行兼容性。

打开结果目录的 `report/index.html`。重算及双时间戳核验均通过后自动生成 `public/`，包含可部署的 `report/`、逐轮数值、完成清单、签名、公钥、校验状态和两份时间戳。只发布这个目录，勿发布原始运行目录。它可以核对表格摘要，但不能独立替代全部原始回执。页面使用 URL 片段实现无刷新导航，支持前进与后退。按 Tab 和核数懒加载带内容摘要的脚本，复制时保留整个 report 目录。测试方法逐项展示冻结参数，机器配置展示可见 CPU、核数与配额、内存条、数据盘、虚拟内存及前后快照。缺失信息按不可见处理；容器可见的物理拓扑可能为虚拟拓扑。不会主动采集主机名、网卡地址或磁盘序列号。系统换页计数不能归因于特定服务。原始日志可能含环境信息，应保留在本地。

[项目首页](https://nazozero.github.io/benchmarks/) · [正确性报告](https://nazozero.github.io/benchmarks/correctness/) · [性能测试方法](https://nazozero.github.io/benchmarks/resp/) · [运行指南](https://nazozero.github.io/benchmarks/guide/)

## RESP2 自动预检和两小时模式

在 Linux、Python 3.11+、OpenSSL 3 下执行 `python3 -B auto.py`。默认只读 CPU 拓扑、当前进程亲和性、可见 cgroup v1/v2 配额并检查 PATH，打印缺少的程序、分档、窗口数与预算。执行 `python3 -B two_hour.py` 可查看场景名。两条命令均不启动服务或压测。预检不安装软件，不验证二进制兼容性。需能读取 sysfs、procfs、cpu.stat 和进程 smaps_rollup。

默认发现 PATH 中已安装的预设服务。需要固定参测名单时用 `--preset redis valkey` 或 `--services services.json`。前者可选 nazo、redis、valkey、kevy、kividb、dragonfly、keydb、garnet 中的任意组合。后者支持自定义前台服务，无需改 Python。未安装的显式参测项会阻止执行。单服务仅描述，跨库比较要求不同可执行文件摘要。

```json
{
  "reference": "redis",
  "candidate": ["/opt/example/server", "--bind", "127.0.0.1", "--port", "{port}", "--threads", "{cores}", "--dir", "{dir}"]
}
```

标签使用 ASCII 标识符，AA 和 AA2 保留。启动参数是 argv 数组，按服务实际 CLI 填写，必须含 `{port}`。仅使用可信程序和配置，要求回环监听、前台单进程、临时空数据目录。先执行 `python3 -B auto.py --services services.json --scope kv`，检查名单、对照和预算。正式执行时追加 `--run results-001`，使用不存在的输出目录。自动模式不额外加载模块。各服务的持久化默认值可能不同。

RESP 是通信协议。此工具测量明文 RESP2 下的 Redis 风格命令，要求 PING、DBSIZE、SET 和 GET 及相应返回语义。`--scope kv` 仅测基础键值场景，不含 TTL 和集合。full 还要求 INCR、哈希、列表、有序集合、MGET、写入过期时间和 PTTL。CONFIG GET 用于核验配置，缺失时只给描述结果。所有参测服务使用相同范围，业务命令失败使整组未完成。只支持 RESP3、需要认证或 TLS 的服务暂不适用。

- 每组 SMT 同胞只取一个可用 CPU，再按可见配额向下取整限制总数 N。服务端上限为 N 整除 2，客户端固定使用剩余核心。取 1、4、8、上限中不超上限的值并去重。2～3 核仅测单核，少于 2 核拒绝执行。绑核限制可用资源，不代表实际用满所有线程。
- 每档测统一连接数的流水线 GET 和非流水线 1:1 读写。最大档另测单连接、SET、4 KiB 读取、16 个热点计数器、哈希读取、95% 读 5% 写、Zipf 热点 80% 读 20% 写、ZSCORE 查分、LINDEX 读表头、MGET 四键（一个随机键和三个固定热键）和带 120～180 秒 TTL 的写入。普通 SET 重写相同数据，INCR 核验累加总量。短窗口无法评估长时间稳态、过期风暴或持久化。
- 按服务标签排序取对照。奇数个服务重复第一个，偶数个服务分别重复前两个。含对照的标签数为偶数，轮数取不小于 10 的最小标签数倍数。每场景按 Williams 设计平衡位置和相邻顺序。每窗口重新启动、预填和校验，预热 1 秒，等待 0.1 秒，采样 2～5 秒。八库四档 full 共 1,900 个窗口，按最短窗口计算耗时 5,890 秒，平均每窗口可用约 0.63 秒做其他工作。固定时间超预算时拒绝启动，可事前另选 kv 范围或减少参测服务。超时不会缩减矩阵或删轮。
- 自动执行从冻结开始计时，118 分钟截止采样与归档，报告最迟在第 7,185 秒触发中断，余量用于清理。信号中断无法保证操作系统阻塞时精确退出。失败或超时保留现场，只有 verification.json 存在且没有 INCOMPLETE 才表示自动重算完成。两小时是预算，机器性能决定能否完整跑完。

### 一次执行，自动分析和复核

```sh
python3 -B auto.py --run results-001
```

此命令会在准备好程序的 Linux 主机上实际启动临时服务和压测，不需要填写来源、审核表、签名或手工整理结果。默认从 PATH 发现预设服务，固定名单可用 `--preset`。无 `--run` 时只预览，不联网、不执行程序。

1. 对每个服务在临时空实例探测命令行为，检查 SET/GET、计数、集合、过期和批量返回。默认 `--scope auto` 优先 full。扩展行为不支持或完整预算不足时，全组统一退到 kv，保留原因。显式指定 full 或 kv 时不能缩减。基础能力不全或最小预算也不足时停止。探测不替代完整协议正确性测试。
2. 在最大服务端档位对每个实现各做 32、64、128 连接 GET 试跑，流水线深度 16。32 连接使用一半客户端线程，其余使用可用的最大二次幂线程数（最多 64）。排除任一服务客户端占用达到 85% 或采样缺失的候选，选取各服务相对自身试跑峰值的最小比例最高的一组，并列时优先低并发。没有安全候选时标记风险，不判定优势。单连接场景保持单连接。所有试跑和正式测量均分开归档。
3. 用试跑最慢窗口的非计时开销乘 1.15，扣除已耗时间和额外 30 秒余量，再按窗口总数统一选 2～5 秒的测量长度。试跑只代表 GET，无法保证每种负载都在预算内。正式采样前冻结计划，之后不改参数、不删慢轮。
4. 自动生成 `report/index.html` 中英双语离线报告，以及吞吐、尾延迟、每核和每 GiB 吞吐、相对单核加速比与扩展效率的 CSV。按单场景单指标报告统计优势、证据不足或未决。所有结果仅适用于本次运行，不构成权威认证。工具自动在临时目录重算并对比全部报告，结果见 `verification.json`。

### 帕累托总览与稳定性

默认首页展示最大核数、全部负载、吞吐量与 P99 的统计稳健综合前沿。切换核数后只比较该档位。使用负载选择器、纳入范围列表或覆盖率热力图下钻到单项。选择“全部负载 · 综合”返回。

**综合计算。** 固定核数、纵轴、模式及参测名单。先核对每个场景的吞吐、所选成本指标及 PSS。任一服务阻断全组时统一排除此场景，任何轮次分母非正也统一排除。稳健模式额外排除仅描述场景。每个视图公开共同纳入的场景和排除原因。少于两个有效场景时不生成综合点。不跨不同服务集合、核数、指标或场景集合比较指数。

每个场景先取各服务跨轮中位数。吞吐除以同场景最高吞吐，成本和内存分别除以同场景最低值。对每个服务的场景比值取等权几何平均，再乘 100。吞吐指数越接近 100 越好，成本、内存指数越接近 100 越好。气泡面积编码内存指数，只有选择 PSS 为纵轴时它才参与支配判断。等权代表各场景各占一份，不能推断实际业务流量权重。

按相同轮次编号重新归一化和聚合，计算逐轮稳定性与配对检验。综合图误差线只显示这些轮次指数的最小到最大范围，不能解释为置信区间。综合坐标由单项中位数计算，不一定落在逐轮范围内。结果与纳入明细分别保存在 `composite.csv` 和 `composite-cases.csv`，若所有分组都不足两项则仅保存明细。它们和 HTML 都参与自动重算与签名清单。

**单项计算。** 打开 `report/index.html`，选择核数、场景和纵轴。横轴为吞吐量，纵轴为 P99、P99.9、PSS 或每操作 CPU 时间，右下方更优。气泡面积编码同一场景内的 PSS。每个点取配对轮次的各轴中位数，误差线为各轴单独计算的非参数中位数区间，覆盖率至少 95%，不代表联合置信区域。图中连线只辅助阅读，两个实测点之间的性能并未测量。SVG 可离线导出。

- **观测前沿**要求没有另一项同时满足吞吐不低、开销不高且至少一项严格更好。完全并列的点互不支配。
- **统计稳健前沿**仅在观测支配、至少一项中位倍率超过 1.05 且两个方向的逐轮改善都通过单侧符号检验时排除被支配项。平局计入未改善。取两项检验中较大的 p 值，按同一被比较对象的全部 N−1 个挑战者进行 Bonferroni 校正，阈值 0.05。这里只检验严格改善，5% 是额外的观测效果筛选条件。校正不覆盖其他目标、场景或指标。稳健模式虚线仍是观测前沿。未能排除的点不一定领先。
- **前沿稳定性**为固定核数、场景和指标下，逐轮进入观测前沿的次数除以计划轮数。两种视图均显示这一频率。复用已有轮次，不额外压测。它不能推断连续运行可靠性、内存泄漏或崩溃概率。
- **覆盖率**按相同物理核档位、纵轴和模式分别汇总。有效场景等权，A/A 副本不作为参赛者。单服务、任一轴有质量阻断或样本不足时不计入覆盖率。仅描述的场景不参与稳健比较。缺轮、重复轮次直接中止分析。有效场景为零时显示空值。覆盖率不是胜率，不用于跨档综合排名。

`pareto.csv` 给出逐点区间、支配关系、入围轮数和排除原因，`coverage.csv` 给出各分组的计划、有效、排除和入围场景数。两个文件与 HTML 一起纳入签名清单和离线重算。

### 来源、签名和时间

优先使用官方发行包，缺少适用二进制时按项目推荐方式构建。工具不安装或替换程序。对预设项目及 memtier，默认查询 [GitHub Releases](https://docs.github.com/en/rest/releases/assets) 最近十次发布的公开资产摘要。匹配安装文件，或核对同目录同名 zip、tar 归档及其内的可执行文件，不上传二进制或本机摘要。自定义命令、源码构建、无摘要的发行物或网络不可用均保留未核实标记。资产匹配不等于发布者签名认证。每次执行保留程序 SHA-256，报告不把预期版本填作实测版本。

自动生成本次运行专用的临时 P-256 密钥，用 OpenSSL 对计划、完成清单和最终复核状态做分离签名。私钥不写入证据包。公钥随包提供，计划绑定公钥摘要。默认通过 HTTPS 向 [FreeTSA](https://freetsa.org/index_en.php) 请求 RFC 3161 时间戳，仅提交两个 SHA-256 消息印记和协议元数据。外部服务可见出口 IP。程序固定根证书指纹并校验返回的签名和消息印记。时间戳缺失、签名无效、顺序异常、测量超出时间区间或重算不一致时，禁止正式发布。保留本地诊断，失败的运行不生成 `public/`。`--offline` 禁用上述来源查询和时间戳请求。第三方服务端自身的联网行为由其启动设置决定。

本机签名提供包内一致性。独立时间戳证明对应摘要在签发时间已经存在，无法证明执行者身份、机器隔离或测试公平。第三方应从独立渠道取得计划和完成摘要，避免信任整包替换。无需填写人工复核字段。文档后续旧协议的 review 流程不适用于 auto.py。

### 可信证据和正式发布

`auto.py --run` 和 `python3 -m correctness` 默认自动申请计划和完成时间戳。无需填写签发时间、签名或复核人。报告内的「可信证据」链接打开 `evidence.html`，显示 UTC 签发时间、摘要和凭证。网络不可用或指定 `--offline` 时可保留本地结果。成功执行测试不代表准许发布，只接受完整的 `public/`。不要上传整个运行目录。

如要在实测完成后直接提交，使用 `bash benchmarks/nazo-state/run-eight.sh --publish`。`auto.py --run`、`python3 -m correctness` 和 `python3 -m correctness.compare` 也可加 `--publish`。外部提交在测量结束后执行，默认不推送。

在仓库根目录运行第一条命令可离线核验。只有要对外发布时才执行第二条，要求当前克隆的 origin 指向有写权限的 GitHub 仓库且已配置 Git 身份和凭据。工具在临时克隆内替换对应板块的公开包、复验并推送到 gh-pages，不改动当前工作区。

```bash
python3 -B nazo-state/publication.py <运行目录>/public
python3 -B nazo-state/publication.py <运行目录>/public --publish
```

Pages 在部署前从 main 读取核验工具，再次检查 `correctness/public` 和 `resp/public` 中的凭证和发布文件；失败时不部署。旧正确性数据按固定摘要单独保留，未经当时时间戳核验，不得替代新证据。公开复核不依赖原始计划，按完成清单内的计划摘要核验。此步骤不能重算未公开的原始数据，也不能证明作者身份、测试公平或结果通过。完整原始证据另用 `replay.py` 复核。FreeTSA 根证书若更换须重新核实固定指纹。

### 两小时模式的证据与判定

**客户端余量。** 在每个多线程场景内，预热用一半发压线程、每线程两倍连接，保持连接总数、命令和流水线不变。正式测量恢复全部计划线程。按标签计算各轮正式吞吐与预热吞吐之比的中位数，任一标签超过 1.10 时标记 `client_scaling`。预热与测量的时长和先后顺序不同，缓存和 JIT 也会影响该比值。这项筛查只能发现风险，正式复核还要独立验证发压余量。单发压线程场景仅作描述。

`pairs.csv` 中 `busiest_pct` 来自客户端 /proc 线程 CPU 时间，以同一线程在首尾两次采样间的 CPU 增量除以墙钟间隔，取最大值。间隔不足一秒、无共同线程、最忙线程或 memtier 利用率达到 85% 均禁止判胜。短命线程可能漏采。客户端、配置和噪声检查按顺序返回首个阻断原因，逐窗口数据可单独核对。

**配置。** 服务初始化后和测量校验后分别用 CONFIG GET 仅读取四个字段。要求 appendonly 为 no、save 为空、maxmemory 为 0、maxmemory-policy 为 noeviction。应答缺失或不支持为 unknown，冲突为 mismatch。任一窗口未通过即标记 `config_unverified`。这些字段不能证明各实现的日志、复制、ACK 语义、构建优化或后台任务完全等价。独立复核仍须检查相应证据。列表与有序集合均为单元素随机键读取，不代表实际队列消费或大排行榜。

**统计。** `intervals.csv` 对 N 个主标签生成每场景、每指标最多 N(N−1)/2 个比较，对照副本只用于噪声检查。先按轮配对，吞吐取 A/B，其他指标取 B/A。大于 1 表示 A 占优。报告对数比中位数的指数、对数绝对中位差及覆盖率至少 95% 的最窄对称顺序统计量区间。十轮时取第 2 和第 9 个比值。假定各轮独立且具有相同总体中位数时，十轮双侧非参数区间覆盖率至少 97.85%（1−22/1024），达到 95% 目标。区间是逐对的，未作同时覆盖校正。非正指标不计算倍率，受阻场景的区间只供诊断。

通过全部门槛的自动模式对每个候选库逐一检验是否优于每个对手 1.05 倍。用全部轮次进行单侧精确符号检验，等于阈值计为未胜。取候选库对其余对手的最大 p 值，再对所有候选库做 Bonferroni 校正，显著性水平 0.05。八库十轮下需每轮对每个对手都超过阈值，否则 `unresolved`，不表示性能等价。校正范围仅为单场景单指标，不能据此推导跨场景总冠军。机器漂移及轮次相关性会削弱推断。

### 第三方离线重算

自动模式在启动前打印计划摘要，结束后打印完成清单摘要。将两个摘要分别保存在可信独立渠道。自动打印不会完成公开预注册。结果目录包含工具源码快照、计划、原始回执清单及报告。分享前检查原始日志、主机标识与路径，未经授权请保留在本地。复核者使用可信、与计划一致的代码运行下列命令，不直接执行陌生证据包内的代码。

```sh
python3 -B replay.py results-001 --plan "$PLAN_SHA256" --completion "$COMPLETE_SHA256"
```

复核器核验源码、计划、原始文件清单和报告摘要，在临时目录重算 CSV 并逐文件比较，无需数据库和 memtier。结果一致只说明给定证据可重算。验证真实来源还需独立保管的摘要、构建记录和第三方重跑。不同机器重跑时按本机资源生成新计划，保留不同环境的独立结果。

## 默认功能配置

正确性和性能默认覆盖各库提供的非脚本功能。使用可信的前台可执行文件和配套模块。
引擎标识由引擎名、adapter 或标准程序文件名确定。模块随每个数据节点启动，
不会在各个测试中同时强制开启集群、复制和持久化。各场景的拓扑及确认语义保持独立。

| 服务 | 构建与加载方式 |
| --- | --- |
| Nazo-State | 使用默认服务端功能构建，嵌入式使用默认特性加 persistence、JSON、Search |
| Redis 8.12.0 | 官方包的 redisbloom.so、redisearch.so、rejson.so、redistimeseries.so，向量集由服务端提供 |
| Valkey 9.2.1 | 官方 valkey-bundle 的 libjson.so、libvalkey_bloom.so、libsearch.so、libvalkey_ldap.so |
| KiviDB 1.3.0 | cargo build --release --locked --features tls,mimalloc --bin kividb，保留回环明文 RESP 负载 |
| Kevy Embedded 7.0.0 | 使用上游完整默认功能集 |

Redis 和 Valkey 使用标准 /usr/lib/redis/modules 和 /usr/lib/valkey 或对应安装前缀。
自定义目录可在每个 TCP engine 添加 `"module_dir": "/opt/modules"`，必要时指定
`"adapter": "redis"` 或 `"adapter": "valkey"`。额外模块通过 `modules` 路径数组传入。
不要在 argv 重复写 --loadmodule。模块缺失时无法冻结完整计划。工具校验文件摘要和进程映射，
在预热前对已知引擎核查代表性命令的声明。第三方可用 required_commands 数组追加要求。
显式在顶层填写 `"minimal": true` 可测试不带扩展的本地构建。此类结果应单列。

Lua 解释器可能静态集成在服务端。默认不执行脚本接口，也不从进程内存中扣除解释器。
双键事务使用同一流水线中的 MULTI、两条 INCRBY 和 EXEC，逐个校验回复。历史脚本数据不能直接合并。
功能可用性由正确性报告单列，compact 仍然只测下列 36 + 36 个场景。

## 可比较的范围

| profile | 工作负载 | 测量时长 |
| --- | --- | --- |
| `redis` | Redis 上游 1M 键 × 100 B，GET P1、GET P10、50/50 SET 与 GET P10，100 连接 | 各 180 秒 |
| `core` | GET、同值 SET、50/50，64 B、4 KiB、16 KiB、512 KiB；1c P1、4c P16、16c P16、4c P64，跳过每批总载荷超过 64 MiB 的组合 | 各 30 秒 |
| `collections` | 65,536 个单元素键，4c P16，HGET、同值 HSET、SISMEMBER、ZSCORE、LINDEX、XRANGE | 各 30 秒 |
| `mutations` | 65,536 个键，INCR 和 HINCRBY，1c P1、4c P16、16c P16。逐键回读，核对累加总量等于预热和测量的完成总数 | 各 30 秒 |
| `smoke` | 256 键，十个场景，单轮验证 | 各 1 秒，不计胜场 |

[specs/](specs/) 的三个 YAML 原样取自 [redis-benchmarks-specification @6614a4d](https://github.com/redis/redis-benchmarks-specification/tree/6614a4dab7292e784f54903994941f66739ef9fe/redis_benchmarks_specification/test-suites)，按 Apache-2.0 分发，见 [LICENSE](LICENSE)。读取上游预装、客户端参数和键数，固定客户端源码代替浮动镜像，外加预热、隔离、核验和轮换。其余 profile 为本项目定义。上游没有为本项目背书。

只发布与 profile 相符的结论。相同字节覆盖可能被引擎优化，不能代表变长更新或新增。单元素键不代表大集合。不要将这些场景加总成全功能数据库排名，或把闭环尾延迟当作固定到达率下的排队延迟。每份计划只属于一个持久化合同，测的是客户端收到回复的速率。最终刷盘屏障、断电恢复和持续积压需另做专项实验。

## 准备与冒烟

使用独占 Linux 主机、cgroup v2、Python 3.11+ 和 PyYAML，允许读取子进程的 procfs。以下在本目录执行。Debian 构建依赖见 [CI](../.github/workflows/resp.yml)。

```sh
git clone https://github.com/redis/memtier_benchmark.git /tmp/memtier
(cd /tmp/memtier && git checkout --detach 609d7a188b806ff00ac3472c7f8f486e74c72d00 &&
 autoreconf -ivf && ./configure && make -j2 && sudo make install)
python3 -B -m unittest -v
mkdir -p runs
SHA=$(python3 -B bench.py freeze smoke.json runs/smoke.plan)
python3 -B bench.py run runs/smoke.plan runs/raw --sha256 "$SHA"
python3 -B bench.py report runs/raw runs/report --sha256 "$SHA"
```

[smoke.json](smoke.json) 假设本机已安装 Redis、Valkey。按实际二进制绝对路径及可用 CPU 修改。可添加以下启动项，替换实际版本与路径。每次启动都使用随机回环端口、干净的独立工作目录和最小环境。仅运行已审查的前台程序。不得传生产目录、凭据、守护化参数、外部配置或 shell 包装器。程序需支持 PING、DBSIZE 和被测命令。运行时临时目录会被清理。

```json
"NazoState": {
  "version": "replace-with-exact-release-and-build",
  "argv": ["/opt/nazo-state-server", "127.0.0.1:{port}", "64"]
}
```

## 正式对比

1. 事前确定版本、编译选项、数据盘、资源预算、合同与全体参赛引擎。复制 smoke.json，改为正式 profile，替换版本和路径。control 选择一台参赛引擎，另跑同 ELF 的 AA，不计入排名。五引擎加 AA 可跑六轮。四引擎加 AA 需十轮。每个场景用固定种子生成 Williams 顺序，位置和一阶前序均衡。控制端、服务端和发压端预留独立物理核，关闭同机其他服务，避免共享映射影响 PSS。上游组需至少四个客户端核。
2. 先执行 `python3 -B bench.py review config.json review.json`。由独立复核人检查实际版本、编译来源、客户端余量、机器隔离、内存淘汰、读者可见性、ACK 边界及刷盘节奏。在生成的文件内填写结论和原始证据引用（含 SHA-256），在 config.json 添加 `"review": "/absolute/path/review.json"`。不要手改自动生成的引擎、参数及摘要。工具校验绑定关系，无法代替人工核实外部记录。
3. 内存组关闭快照和日志。持久化组使用 `{dir}` 下的新目录，独立验证实际 write、fsync、回包和恢复顺序。用短写、延迟刷盘、强杀和并发观察者核实合同。按确认到排队、确认到内核写入、确认到同步完成分别分组。`everysec` 同名不能证明等价。未通过等价性审查的引擎单列，不得补成零分。后台子进程、外置存储进程等超出本协议的计量边界。不得对其发布进程级 CPU 或内存名次。
4. 执行 `python3 -B bench.py freeze config.json runs/plan.json`。**先公开**工具提交、完整计划、打印的 SHA-256、上游版本、机器与配置证据、分组和主指标。校验主机 CPU 拓扑、cgroup、磁盘、NUMA、调频策略及系统负载。验证发压端增加独立资源后吞吐不再上升。正式执行 run/report，沿用上述命令并换成对应路径和事前摘要。禁止挑轮、换参后沿用旧计划、跨主机拼表。异常重测须保存首轮证据并完整重跑。
5. 同时公开源码、计划、原始目录及 SHA256.json 的独立摘要、三张 CSV 和失败记录。在另一台独立主机复核方向。私有仓库链接本身无法支持公众复现。没有独立复核、可访问原始数据或可复现构建时，请只作内部观察。

## 读表

- `pairs.csv` 一行一个引擎、场景、轮次和位置。ops_s 来自客户端实际完成数与测量时段，P50/P99/P99.9 是 memtier 闭环请求延迟（µs）。服务 CPU 为客户端进程启动至退出期间 Linux 整个服务进程 CPU 差值除以完成数（µs/op），含连接、收尾和同期后台工作。没有把异步写全部后续成本算入 CPU。Pss、Pss_Anon、Pss_File、Rss 为窗口 10%–95% 内约每 200 ms 的采样中位数（MiB）。peak_sampled_mib 为采到的峰值下界。
- `summary.csv` 按引擎取跨轮绝对中位数。`decisions.csv` 每场景、每指标单独裁决。下述规则适用于 two-hour 以外的协议。先配对再比较。获胜者对每个对手均须配对中位倍率优于 1.05 且至少 5/6 轮方向一致，否则 unresolved。AA 绝对对数差中位超过 log(1.05) 标记 noisy。客户端利用率达到 85% 或窗口异常标记 client_or_window。P99 和 P99.9 分别至少需要 1 万和 10 万批次等价样本。该规则是工程门槛，不能解释为统计显著性。分母始终为计划总场景数，披露全部未决项。
- 任一缺轮、回读不一致、错误、超时、重试、未完成请求、字节不符或收据变化均禁止发布。逐键回读和回复总长度校验无法证明每个中间响应都正确，正式排名还须独立做语义差分和写入生效验证。验证在计时区外。报告不根据速度自动剔除离群值。

## compact 内存短测（36 + 36）

适用于短时、闭环、内存负载。两个面板分别计划、串行执行、独立发布，不合并排名。
一个场景指一种负载和参数组合。引擎数、测量阶段、重复和 AA 不计入场景数。
原有 core、collections、mutations、redis 和 smoke 继续独立使用。

### 嵌入式

按 [构建说明](acceptance/README.md) 构建，示例核号替换为实际独占物理核。
比较 Nazo-State 和 Kevy。每个场景独立测纯吞吐和每 16 次分块随机采样的延迟。
每阶段每轮开新进程，预热 0.5 秒、测量 1.5 秒，至少 5 轮。
每轮随机打乱场景和阶段，同组两引擎相邻，每轮交换先后。

| 负载 | 组合 | 场景 |
| --- | --- | ---: |
| 读命中、未命中、变化写、80/20、50/50、存活 TTL 读、取删后带 TTL 重写、双键事务 | 1、2、4 线程 × 65,536 键，普通值 64 B，事务使用整数 | 24 |
| 读、变化写、取删后带 TTL 重写 | 4 线程 × 4 KiB、16 KiB、512 KiB，有效载荷合计 64 MiB | 9 |
| 读、80/20、双键事务 | 4 线程争用 16 键 | 3 |

```sh
python3 acceptance/accept.py plan --suite compact --cpus 0,1,2,3,4 \
  --build /absolute/new/acceptance-build/acceptance-build.json --output /absolute/new/compact
python3 acceptance/accept.py run --plan /absolute/new/compact/plan.json
python3 acceptance/verify.py --plan /absolute/new/compact/plan.json --output /absolute/new/compact/audit.json
```

### TCP

按上文正式对比流程执行 review、freeze、run、report，配置 profile 为 compact、
contract 为 memory。每窗口预热 1 秒、等待 0.1 秒、测量 2 秒。
默认 4 连接、P16、8192 键、64 B，单场景值载荷上限 64 MiB。

| 负载 | 组合 | 场景 |
| --- | --- | ---: |
| GET、同值 SET、50/50 | 1c/P1、4c/P1、4c/P16、4c/P64 | 12 |
| GET、同值 SET | 4 KiB、16 KiB、512 KiB | 6 |
| GET、同值 SET、50/50 | 16 键均匀竞争 | 3 |
| HGET、同值 HSET、SISMEMBER、ZSCORE、LINDEX、XRANGE | 每键一个元素 | 6 |
| HINCRBY | 4 个哈希，每个 8、512、4096 字段，更新 f，回读计数、长度及所有其余字段 | 3 |
| INCR | 1c/P1、4c/P16 | 2 |
| SET NX 已存在 | 64 B、512 KiB，逐键核验原值未变 | 2 |
| MGET | 每次 4 或 16 键，首键随机，后续固定为 memtier-1 到 memtier-(宽度减一)，按命令计数 | 2 |

### 预算与证据边界

执行 `python3 budget.py --engines 5`，传入 TCP 引擎数（不含 AA），把 tcp_rounds
写入 TCP 配置。指定更多轮次时同步传入 --rounds 和 --repetitions。

| TCP 引擎数 | 含 AA 的轮换轮数 | 双层单库固定窗口 | 额外 AA |
| ---: | ---: | ---: | ---: |
| 2 或 5 | 6 | 23 分 9.6 秒 | 11 分 9.6 秒 |
| 3 | 8 | 26 分 52.8 秒 | 14 分 52.8 秒 |
| 4 | 10 | 30 分 36 秒 | 18 分 36 秒 |

五库时每个嵌入式引擎 360 个进程共 720 秒，每个 TCP 臂 216 个窗口共 669.6 秒。
两个嵌入式引擎和五个 TCP 引擎加 AA 串行共 5457.6 秒。控制库另跑 AA。
预算不含构建、启动、预填充、校验和报告。记录实际墙钟，超时保留全部轮次。
发布时披露所有场景、失败、未决、客户端受限和样本不足项，分别注明阶段和分母。
短测前在目标机器独立做长窗口校准，检查预热和稳定性。重要结论用更长窗口复核，
短长结果一并公开，方向不一致时不判胜。不得用短测推断持续稳态、持久化、精确过期、
独立 DEL、成功 NX、任意批量访问、所有大型容器或全库性能。

## TCP 键分布和过期扩展

将独立计划的 profile 设为 `patterns`，按相同的 review、freeze、run、report 步骤执行。
保留 compact 原有 36 项。新增 7 项均使用 65,536 键、64 B、4 连接、P16。

| 分布 | 操作 | 每窗口测量 |
| --- | --- | --- |
| 顺序 S:S | GET、SET 分开 | 各 5 秒 |
| Zipf Z:Z（指数 1.1）、高斯 G:G | 各 80% GET、20% SET | 各 5 秒 |
| 均匀随机 R:R | SET 随机 TTL 120–180 秒、1–3 秒 | 各 10 秒 |
| 均匀随机 R:R | 99% GET、1% SET 随机 TTL 1–3 秒 | 10 秒 |

短 TTL 预装后给初始键设置 1 秒有效期。校验客户端实际分布、比例、过期区间、
命中和未命中对应的 RESP 字节数。计时后逐键核对值及 PTTL，短 TTL 等待上限后再查
EXISTS 与 DBSIZE。这里只确认逻辑过期，不推断物理内存回收时间。逐窗口 CSV 含命中率
指标（每秒次数）及剩余 TTL 范围。短 TTL 混合读写的命中比例受吞吐影响，仅展示数据，
不判胜负。新增窗口、预热与复核耗时另计。
