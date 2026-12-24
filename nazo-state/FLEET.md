# Fixed-host campaign / 八机八库

Each service stays on one independent Linux host. The coordinator sends code and historical evidence, checks all hosts, runs the full matrix, downloads each completed archive and rebuilds a local site. It never rents, releases or publishes anything.

每库独占一台同规格 Linux 机器。控制端分发工具和历史证据，统一预检后并行全量执行，每库完成即回传校验，最后生成本地站点。不会自动租机、释放或发布。机器与服务固定对应，基线检查可以发现明显差异，不能消除机器个体差异。

## Preparation / 环境

Use Python 3.12+, PyYAML and OpenSSL 3 on the coordinator and hosts. Configure trusted noninteractive SSH. Use identical Linux images, Rust toolchains with a linker, memtier_benchmark binaries, sysbench and fio. Put the corresponding service binary in PATH. Use synced clocks, working timestamp-service access and ample SSD space in the remote home directory. The 16 GiB baseline minimum does not predict AOF growth.

控制端和远端准备 Python 3.12+、PyYAML、OpenSSL 3。配置可信的免交互 SSH。远端统一系统、Rust 和链接器、memtier_benchmark、sysbench、fio，各自安装对应服务并加入 PATH。确认时钟同步、时间戳服务可达、主目录位于目标 SSD。16 GiB 是预检下限，持久化日志可能远超此值。主机清单、会话和原始证据保留在仓库外。

~~~json
{"redis":"bench01","valkey":"bench02","keydb":"bench03","nazo":"bench04","dragonfly":"bench05","garnet":"bench06","kevy":"bench07","kividb":"bench08"}
~~~

From nazo-state, point --history at a local gh-pages checkout. Only run starts a new campaign. Use a new output directory. Collect resumes downloads without launching any service. Merge works offline with the downloaded archives and local trust material.

在 nazo-state 目录执行，--history 指向 gh-pages 检出目录。首次用 run 和新输出目录。断线后用 collect 继续下载，已验证的库不会重跑。merge 从已下载证据重新生成报告。远端失败时根据 session.json 的 token 查看远端 resp-<token>/campaign.log。

~~~sh
python -B fleetctl.py run ../../hosts.json --history ../../pages --out ../../campaign
python -B fleetctl.py collect ../../hosts.json --history ../../pages --out ../../campaign
python -B fleetctl.py merge ../../campaign --history ../../pages
~~~

## Measurement / 测量

On 24 cores with 48 logical CPUs, the 44 memory scenarios use tiers 1/4/8/16 and 32 client vCPUs. The 64-thread, 32-core layout uses 1/4/8/16/24 service threads of CPU capacity and 40 client logical CPUs on separate physical cores. Memory uses 46 scenarios at 3 seconds. Each persistence policy uses eight write workloads at maximum allocation for 8 seconds (everysec) or 5 seconds (always). Each supported case has 12 rounds and two additional controls. Each available mode has a continuous 300-second MIX. Composites use shared workloads within one mode only.

24 物理核、48 逻辑 CPU 时，内存模式 44 项，服务端 1/4/8/16 vCPU，客户端 32 vCPU。32 物理核、64 逻辑 CPU 时，服务配额为 1/4/8/16/24 vCPU，客户端独占另外 40 个逻辑 CPU。内存模式 46 项，每窗 3 秒。每种持久化策略在最高档测 SET、MIX、READ95、INCR、HSET、ZADD、MSET、大数据集 MIX，everysec 每窗 8 秒，always 每窗 5 秒。各项 12 轮加 2 次对照，各可用模式另测 300 秒连续 MIX。每种模式仅汇总共同支持的场景。

Everysec and always are requested policies. Configuration evidence varies by implementation. Recovery checks 4,096 acknowledged writes after SIGKILL and restart on the same filesystem. It does not test power loss. Unsupported policies and failed recovery probes remain visible. Inspect site/resp/results.html through the local site and the measurements/fleet.json and persistence.csv exports.

everysec 和 always 表示请求的策略，具体证据见恢复表。SIGKILL 后从同一文件系统重启，逐键核对 4,096 次已确认写入。此项只测进程崩溃，不模拟断电。不支持或恢复失败会单独记录。结果见本地站点的性能页及 measurements/fleet.json、persistence.csv。
