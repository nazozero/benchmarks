# 正确性与协议兼容性

在 benchmarks/nazo-state 目录执行。Linux、Python 3.11+、可读 /proc、无额外 Python 依赖。
只使用可信的独立前台程序和空白数据目录。不要传现有数据库地址、外部配置、持久化目录、
生产凭据或守护进程参数。测试会删除数据并修改临时实例的配置及 ACL。
每个用例启动新进程，检查回环监听端口归属，多节点用例启动多个隔离实例，单独记录日志和连接事件，最后清理进程组。
测试机应独立，正确性与性能分开执行。无总时限，默认单次 IO 5 秒、单用例 480 秒。

## 执行与复核

```sh
python3 -B -m unittest correctness.test_suite
python3 -B -m correctness --engine nazo --out runs/nazo -- /opt/nazo-state-server '127.0.0.1:{port}' 64
python3 -B -m correctness --engine redis --out runs/redis -- /opt/redis-server --bind 127.0.0.1 --port '{port}' --save '' --appendonly no
python3 -B -m correctness --engine valkey --out runs/valkey -- /opt/valkey-server --bind 127.0.0.1 --port '{port}' --save '' --appendonly no
```

独立执行每条命令。任何用例未通过（含不支持）都返回非零，仍生成完整报告。
按需追加 --require-complete，清单中存在未覆盖项也会返回非零。每次使用新的输出目录。
以下为单独运行的发布前检查，不修改已有的计时入口。只允许完整的同版套件及同一 ELF。
复核使用 SHA-256 清单检查缺失和修改，清单自身需要外部归档，不提供签名或防伪证明。

```sh
python3 -B -m correctness.gate runs/nazo /opt/nazo-state-server --scope compact
python3 -B -m correctness.gate runs/nazo /opt/nazo-state-server --scope async
python3 -B -m correctness.gate runs/nazo /opt/nazo-state-server --scope compact --require XACK 'XGROUP|CREATE'
python3 -B -m correctness.gate runs/nazo /opt/nazo-state-server --scope all
```

* compact 检查当前 36 项 TCP 矩阵的命令和并发、事务、模型用例。参数或模式变化要重新评审。
* async 要求全部 stream、blocking、pubsub 用例通过，包括 TS.READ 等扩展，并要求 soak 慢消费者测试至少 300 秒。
* topology 检查 cluster、replication 和 sentinel。storage 检查所有 storage 用例，含原生 WAL 和 AOF。
  两者均采用严格口径。引擎缺失某项功能时，需分项解读，用例明细保留在对应目录。
* all 要求整个命令并集和所有用例通过，含可选模块和引擎专属用例。存在拒绝或无法验证的项目时禁止宣称全部通过。
* 门禁不能代替性能试验中的状态校验，也不证明服务配置、持久化策略或发布二进制等价。

### 加压与复现

```sh
python3 -B -m correctness --out runs/stress --messages 10000 --deadline 240 \
  --only stream.groups-recovery --only stream.multi-producer --only pubsub.fanout \
  --only blocking.registration-race -- /opt/nazo-state-server '127.0.0.1:{port}' 64
python3 -B -m correctness --out runs/model --only model. --steps 10000 --seed 123 \
  -- /opt/nazo-state-server '127.0.0.1:{port}' 64
```

--only 按名称前缀选择，可重复，仍执行 COMMAND。用相同种子重放独立的字符串、集合、
列表、哈希模型，线程调度不保证重复。并发检查包含单赢家、精确计数、读写快照和
20 组各 9 次操作的有界线性一致性搜索，只覆盖这些已观察历史。

| 重点 | 实际断言 |
| --- | --- |
| Stream | 单调 ID、范围、删除裁剪、阻塞广播、分组隔离、PEL 归属与投递次数、断连后接管、游标分页、幂等、NACK、DUMP/RESTORE |
| Pub/Sub | 订阅确认、频道和模式重叠、分片、二进制与大消息、RESP3 推送、重连不补发、每个发布者的顺序及扇出、短时暂停读取 |
| 阻塞 | CLIENT LIST 逐连接观察 b 标志，唤醒、超时、FIFO、事务、取消、断连、管线、注册竞态、列表及有序集合移动、TS.READ |
| 其他 | 读写语义、错误与副作用、成员过期、扫描、脚本和函数、JSON、搜索、向量、概率结构、时间序列及部分管理命令 |

### 嵌入式

按 ../acceptance/README.md 的目录布局准备源码。执行闭环驱动的 verify 模式，
Nazo-State 与 Kevy 各 36 场景，逐次读完整字节并核验最终状态，不使用结果做性能排名。

```sh
cargo build --locked --manifest-path acceptance/Cargo.toml --bin acceptance-closed
python3 -B -m correctness.embedded acceptance/target/debug/acceptance-closed runs/native
```

### 识别遗漏

catalog.txt 为 Redis 8.12.0 源码 src/commands/*.json 中的命令名，子命令记为
CONTAINER|NAME。运行时取该表、服务 COMMAND 及测试目标的并集。更新上游后可重新生成：

```sh
python3 - /path/to/redis/src/commands <<'PY'
import json, sys
from pathlib import Path
names = set()
for path in Path(sys.argv[1]).glob('*.json'):
    for name, spec in json.loads(path.read_bytes()).items():
        prefix = spec['container']+'|' if 'container' in spec else ''
        names.add((prefix+name).upper())
assert 'XGROUP|CREATE' in names
Path('correctness/catalog.txt').write_text(''.join(x+'\\n' for x in sorted(names)))
PY
```

coverage.csv 区分声明、计划、实际发出及通过。PASS 只表示已注册用例通过，
PARTIAL 表示仅部分通过，REVIEW 需追溯失败用例，UNTESTED 包括前置失败后没执行到的指令。
用例状态区分 UNSUPPORTED、REJECTED、INCORRECT、UNVERIFIED 和 ERROR。
一个复合用例失败不意味着全部关联指令都有缺陷。events.jsonl 按单调时间记录连接、
请求、回复及断开，二进制采用 Base64。plan.json、result.json、server.log 和 failure.txt
供复查。日志包含启动参数与合成测试数据，发布前检查路径和敏感信息。

gaps.txt 固定上一版 Nazo-State 报告中 302 个 UNTESTED 名称。单元测试检查每项均有注册目标。
注册、已发送、验证通过分别统计。父命令、子命令分别计数。部分命令仅检查错误边界或帮助，
PASS 不表示验证了所有选项。原生 Search 的 70 个内部调试入口分别核对禁用与本地启用时
的拒绝原因，仍归入 REVIEW。其他引擎没有原生 Search 时不尝试这些内部操作。
可以从完整报告提取固定清单的统计。

```sh
python3 - runs/nazo/coverage.csv <<'PY'
from collections import Counter
from pathlib import Path
import csv, sys
gaps = set(Path("correctness/gaps.txt").read_text().split())
with open(sys.argv[1]) as f:
    rows = {r["command"]: r["status"] for r in csv.DictReader(f)}
print(Counter(rows.get(k, "MISSING") for k in gaps))
PY
```

### 多进程故障与慢消费者

使用隔离的 Linux 测试机。显式选择 --engine。集群数据和总线端口只用于回环网络，
Redis 与 Nazo-State 测试进程会关闭总线保护。Sentinel 使用临时配置和单哨兵 quorum 1。
测试会主动 SIGKILL 自己创建的进程组。命令示例只执行选定部分，不能代替完整发布检查。

```sh
python3 -B -m correctness --engine nazo --out runs/ha --only cluster. --only replication. --only sentinel. \
  -- /opt/nazo-state-server '127.0.0.1:{port}' 64
python3 -B -m correctness --engine nazo --out runs/disk --only storage. \
  -- /opt/nazo-state-server '127.0.0.1:{port}' 64
python3 -B -m correctness --engine nazo --out runs/hour --only soak. --soak-seconds 3600 --deadline 3720 \
  -- /opt/nazo-state-server '127.0.0.1:{port}' 64
```

* Cluster 分配 16384 个槽，三主一从，在副本确认读到测试值后杀掉对应主节点，
  等待选主、读取旧值、写入新值并检查其他节点重定向。另测 ASK、槽迁移与手动接管。
* 复制检查初始数据、增量、只读拒绝、WAIT 后状态、断线追赶、主动换主及新旧主角色。
  SYNC 和 PSYNC 检查全量快照头和后续命令。Sentinel 分别检查配置恢复、宕机及主动切换。
* 慢订阅者使用 32 KiB 接收缓冲设置，每积压 400 帧读取 300 帧，另一个订阅者持续读取。
  每帧 4104 字节，按序列号生成并在两端逐字节核对，结束前排空。日志仅抽样记录发布请求。
  这是有界积压，不能据此推断无限积压、输出缓冲区溢出或持续数日的表现。

### 落库、恢复和熔断

* always、everysec、no 分别测试进程崩溃恢复。原生非 always 模式追加 NZSYNC，
  Redis 系列 everysec 使用 WAITAOF，no 仅观察进程重启。对比确认记录、文件长度及摘要、
  删除、计数、多键写入、哈希、Stream 内容、PEL 所有者和 ACK。另测 RDB 快照、检查点及重写。
* 原生故障测试需 cc 和允许动态加载的 Linux 二进制。disk_fault.c 仅注入测试子进程，
  仅在标记存在时匹配临时 state/state.wal 的设备号与 inode。未命中注入点会失败。
  延迟同步时先检查未提前确认，再放行真实系统调用。模拟写满 ENOSPC 和同步 EIO 时，
  取消故障后新连接仍须收到 MISCONF。杀进程重开后必须保留已同步前缀、排除被熔断写入，
  并能重新写入、同步和再次恢复。其他引擎不套用此 WAL 布局，标记 UNVERIFIED。
* 普通写流水线共享同步，EIO 后未确认的完整帧可能恢复。显式 NZSYNC 失败时，
  同一流水线后续写入不得恢复。另在停机后将最后一帧截短一字节，核验完整前缀与修复后追加。
  SIGKILL 保留操作系统页缓存。上述测试无法证明物理断电、磁盘缓存掉电或跨机分区安全。

### 独立 Stream 慢消费者试验

```sh
python3 -B -m correctness.endurance.stream --engine nazo --out runs/lag --soak-seconds 300 \
  -- /opt/nazo-state-server '127.0.0.1:{port}' 64
```

按约 10 条每秒追加。快组逐条读取并确认，慢组每新增 10 条读取 8 条、确认最早的 4 条，
形成已投递未确认与尚未投递两种积压。断开慢消费者，逐条检查归属、投递次数和内容，
用 XAUTOCLAIM 每页 64 条接管，核对投递次数由 1 变 2，再读取未投递部分并确认两组清空。
此项独立出报告，不计入 async 门禁。result.json 记录额外试验模块摘要。
长时间运行会增加 Stream 和日志占用，调高 --deadline 时为末尾接管和校验预留时间。
