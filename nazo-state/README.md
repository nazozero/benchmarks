# Nazo-State 跨库基准

这套工具比较同一台 Linux 主机上、同一资源预算和确认语义下的 **RESP2 闭环请求**。所有服务使用同一个 [memtier_benchmark](https://github.com/redis/memtier_benchmark/tree/609d7a188b806ff00ac3472c7f8f486e74c72d00) 二进制。没有按数据库名称切换负载的分支。

[嵌入式与恢复验收](acceptance/) 单独运行。借用读取、事务、故障恢复、开放到达和 TCP 吞吐不混排。此仓库没有导入历史胜率。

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
- `summary.csv` 按引擎取跨轮绝对中位数。`decisions.csv` 每场景、每指标单独裁决。先配对再比较。获胜者对每个对手均须配对中位倍率优于 1.05 且至少 5/6 轮方向一致，否则 unresolved。AA 绝对对数差中位超过 log(1.05) 标记 noisy。客户端利用率达到 85% 或窗口异常标记 client_or_window。P99 和 P99.9 分别至少需要 1 万和 10 万批次等价样本。该规则是工程门槛，不能解释为统计显著性。分母始终为计划总场景数，披露全部未决项。
- 任一缺轮、回读不一致、错误、超时、重试、未完成请求、字节不符或收据变化均禁止发布。逐键回读和回复总长度校验无法证明每个中间响应都正确，正式排名还须独立做语义差分和写入生效验证。验证在计时区外。报告不根据速度自动剔除离群值。

## compact 内存短测

分别运行两层并独立发布结果。先用 `python3 budget.py --engines 5` 查看秒数。
传入实际 TCP 引擎数（不含 AA），将返回的 tcp_rounds 写入配置的 rounds。
指定更多轮次时加 --rounds 和 --repetitions。预算包含预热和等待，不含编译、进程启动、
装载、逐键核验和报告时间。记录实际起止时间，超时也保留完整计划和结果。

* TCP 按上文正式对比流程，将 profile 改为 compact、contract 设为 memory。
  共 12 项，每项预热 1 秒、等待 2 秒、测量 6 秒。GET、同值 SET、50/50
  分别跑 64 B 1c/P1、64 B 4c/P16、4 KiB 16c/P16，另测 512 KiB GET、
  INCR 和 HINCRBY（4c/P16）。512 KiB 只有 128 个键。不同尺寸和并发同时变化，
  不能据此单独推断扩展效率。保留原有审核、AA、轮换与样本门槛。
* 嵌入式按 acceptance/README.md 构建后执行以下命令。示例核号须替换为实际独占核。
  仅比较 Nazo-State 与 Kevy。64 B 读、变化写和 80/20 各跑 1、4 线程，
  再测 4 线程未命中、双键事务和 4 KiB 读、变化写。吞吐与采样分开，每项每阶段
  预热 1 秒、测量 5 秒，默认 5 轮。

```sh
python3 acceptance/accept.py plan --suite compact --cpus 0,1,2,3,4 \
  --build /absolute/new/acceptance-build/acceptance-build.json --output /absolute/new/compact
python3 acceptance/accept.py run --plan /absolute/new/compact/plan.json
python3 acceptance/verify.py --plan /absolute/new/compact/plan.json --output /absolute/new/compact/audit.json
```

五个 TCP 引擎加 AA 时每臂 648 秒，两个嵌入式引擎各 600 秒，串行合计 5088 秒。
双层单库 1248 秒，控制库另承担一份 AA。四个 TCP 引擎加 AA 需要十轮，
双层单库已达 1680 秒。30 分钟是目标，不能保证。短测只描述所列负载，
不覆盖持久化、大集合、长期稳态或全库排名。公开前用独立长窗口复核重要结论，
同时披露短测和复核结果，未决项不判胜。
