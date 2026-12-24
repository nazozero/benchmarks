# One to eight Linux hosts / 单机及多机轮换

Supply one to eight Linux hosts. Hosts work in parallel. Services assigned to the same host alternate one isolated window at a time. The coordinator sends code and historical evidence, checks all hosts, runs the full matrix, downloads each completed archive and rebuilds a local site. It never rents, releases or publishes anything.

提供 1–8 台同规格 Linux 机器，机器间并行，同机每次只运行一个窗口。控制端分发工具和历史证据，统一预检后并行全量执行，每库完成即回传校验，最后生成本地站点。不会自动租机、释放或发布。机器与服务固定对应，基线检查可以发现明显差异，不能消除机器个体差异。

## Preparation / 环境

Use Python 3.12+, PyYAML and OpenSSL 3 on the coordinator and hosts. Configure trusted noninteractive SSH. Use identical Linux images, Rust toolchains with a linker, memtier_benchmark binaries, sysbench and fio. Put the corresponding service binary in PATH. Use synced clocks, working timestamp-service access and ample SSD space in the remote home directory. The 16 GiB baseline minimum does not predict AOF growth.

控制端和远端准备 Python 3.12+、PyYAML、OpenSSL 3。配置可信的免交互 SSH。远端统一系统、Rust 和链接器、memtier_benchmark、sysbench、fio，各自安装对应服务并加入 PATH。确认时钟同步、时间戳服务可达、主目录位于目标 SSD。16 GiB 是预检下限，持久化日志可能远超此值。主机清单、会话和原始证据保留在仓库外。

For automatic placement, put a JSON array of SSH destinations in hosts.json, for example ["bench01"] or ["bench01","bench02","bench03"]. To pin services, use the object below. The same destination may appear more than once in the object. Use one SSH alias per machine.

自动分配时 hosts.json 只需写 SSH 地址数组，例如单机用 ["bench01"]，三机用 ["bench01","bench02","bench03"]。每台机器只用一个 SSH 别名。也可用下面的对象手动指定，多个库可以填写同一地址。先用以下命令查看分配，按结果安装各库。

~~~sh
python -B fleetctl.py plan ../../hosts.json
~~~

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

For a dedicated disk, add `--volume /srv/resp-bench` to run. Every worker, including later additions, must mount its test volume there. If omitted, the remote SSH home filesystem is used. The saved session retains this choice.

使用独立测试盘时在 run 后追加 `--volume /srv/resp-bench`。初始及新增机器都必须在此挂载测试盘，未挂载时停止。省略该选项时使用 SSH 用户主目录所在的文件系统。续测沿用会话中的设置。

Use `--isolate-l3` to exclude every server L3 domain from client affinity. This keeps the server budget and leaves any spare CPUs outside both pools. The run stops if cache membership is unavailable or too few client CPUs remain. The default allocation below uses separate physical cores. With four domains of 12 logical CPUs, L3 isolation gives 16 server, 24 client and 8 unused logical CPUs.

`--isolate-l3` 保留服务端配额，客户端只使用其余 L3 缓存域。无法确定共享拓扑或客户端余量不足时停止。下文示例为默认的物理核隔离。若有四组各 12 个逻辑 CPU 的 L3，启用此选项时分配为服务端 16、客户端 24，另外 8 个不参与压测。

`--first nazo kividb dragonfly garnet` completes the named group first on each worker. The remaining services follow. Calibration and signing happen before measurements. Within each group, rotate order across rounds. With no priority list all services share one rotation. The signed host records include priority and cache placement.

用 `--first nazo kividb dragonfly garnet` 可让每台机器先测指定组，再测其余库。各组内按轮次交错，正式窗口之前统一完成校准和签名。省略此项则所有服务同组。优先组及缓存分配写入签名记录。

## Expand a running campaign / 运行中追加机器

Run these from a second terminal on the same controller using the original output directory. Put only the new SSH destinations in extra.json, for example ["bench02"]. Preview the service assignment first. Install the matching binaries for the incoming services on the new machine. The controller distributes the original tool bundle. It does not provision machines or install packages.

在同一控制端另开终端，沿用原输出目录。extra.json 仅写新增机器的 SSH 地址数组，例如 ["bench02"]。先预览自动分配，再给新机器安装对应服务的相同二进制。工具自动分发原始测试包，不负责开机和安装依赖。

~~~sh
python -B fleetctl.py expand-plan ../../extra.json --out ../../campaign
python -B fleetctl.py expand ../../extra.json --out ../../campaign --history ../../pages
~~~

With eight unfinished services on one host, adding one host moves four services. Only their remaining windows execute there. The new controller takes over monitoring and collection. Original servers remain required until the handoff and local archive verification finish. After an SSH interruption, collect only downloads results. If a worker stops, or a copy fails after the pause, resume from the committed assignment.

一台机器还有八库未完成时，追加一台会迁走四库，只执行剩余窗口。新控制进程接管监控和下载。请保留原机器到交接完成并校验本地归档。仅控制端断线时用 collect 继续下载。远端进程中断或暂停后交接失败时，用 resume 从已提交的分配恢复。

~~~sh
python -B fleetctl.py resume ../../campaign --history ../../pages
~~~

Expansion requires matching CPU topology, RAM modules including part numbers (dmidecode), storage models, OS, client and service binaries, and compatible baseline measurements. Missing module or disk identification prevents expansion. An unsuccessful preflight leaves active workers running. A transfer waits for each current window to finish. An interrupted, uncommitted window runs again. A broken signed chain stops recovery. The raw checkpoints and campaign signing key remain private on the worker disks and move over SSH. Do not publish the working directories. Losing the only copy of a disk before transfer cannot be recovered from the controller.

扩容先核对 CPU 拓扑、内存条型号和规格（需 dmidecode）、硬盘型号、系统、客户端与服务二进制和性能基线。无法识别内存条或硬盘时拒绝扩容，预检失败不会暂停原任务。交接等待当前窗口结束。中断且未提交的窗口会重新执行，签名链损坏时停止恢复。检查点与本轮签名私钥保存在远端受限目录，经 SSH 迁移，勿公开工作目录。若迁移前唯一的原盘丢失，控制端不能恢复尚未回传的内容。

## Isolation / 隔离

Each pair of rounds reverses service order. The start rotates across pairs and scenarios. Replay checks timing and order within each host. Every measured window starts a fresh process in a new directory. Only immutable request templates and compiled clients are shared. Every preload and readback still runs against the current process. Command probes use disjoint keys in one separate process per service.

同机各服务每两轮反向执行，起始顺序随轮次对和场景轮换。回放检查同机窗口顺序及时间重叠。每个计分窗口启动独立进程和空目录，只共享请求模板与编译好的客户端，保留每次预填充和逐键回读。命令探测在每库一个独立进程内分键执行。

## Measurement / 测量

On 24 cores with 48 logical CPUs, the 44 memory scenarios use tiers 1/4/8/16 and 32 client vCPUs. The 64-thread, 32-core layout uses 1/4/8/16/24 service threads of CPU capacity and 40 client logical CPUs on separate physical cores. Memory uses 46 scenarios at 3 seconds. Each persistence policy uses eight write workloads at maximum allocation for 8 seconds (everysec) or 5 seconds (always). Each supported case has 12 rounds and two additional controls. Each available mode has a continuous 300-second MIX. Composites use shared workloads within one mode only.

24 物理核、48 逻辑 CPU 时，内存模式 44 项，服务端 1/4/8/16 vCPU，客户端 32 vCPU。32 物理核、64 逻辑 CPU 时，服务配额为 1/4/8/16/24 vCPU，客户端独占另外 40 个逻辑 CPU。内存模式 46 项，每窗 3 秒。每种持久化策略在最高档测 SET、MIX、READ95、INCR、HSET、ZADD、MSET、大数据集 MIX，everysec 每窗 8 秒，always 每窗 5 秒。各项 12 轮加 2 次对照，各可用模式另测 300 秒连续 MIX。每种模式仅汇总共同支持的场景。

Everysec and always are requested policies. Configuration evidence varies by implementation. Recovery checks 4,096 acknowledged writes after SIGKILL and restart on the same filesystem. It does not test power loss. Unsupported policies and failed recovery probes remain visible. Inspect site/resp/results.html through the local site and the measurements/fleet.json and persistence.csv exports.

everysec 和 always 表示请求的策略，具体证据见恢复表。SIGKILL 后从同一文件系统重启，逐键核对 4,096 次已确认写入。此项只测进程崩溃，不模拟断电。不支持或恢复失败会单独记录。结果见本地站点的性能页及 measurements/fleet.json、persistence.csv。
