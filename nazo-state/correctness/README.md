# RESP 服务逐项验证与跨库对照

在 benchmarks/nazo-state 目录执行。Linux、Python 3.11+、OpenSSL 3、可读 /proc、无额外 Python 依赖。
只使用可信的独立前台程序和空白数据目录。不要传现有数据库地址、外部配置、持久化目录、
生产凭据或守护进程参数。测试会删除数据并修改临时实例的配置及 ACL。
每个用例启动新进程，检查回环监听端口归属，多节点用例启动多个隔离实例，单独记录日志和连接事件，最后清理进程组。
测试机应独立，正确性与性能分开执行。无总时限，默认单次 IO 5 秒、单用例 480 秒。

## 可信证据

RESP、独立 Stream 长测、嵌入式验收、参考复核和跨库对照默认自动在运行前后申请 FreeTSA RFC 3161 时间戳。发送 SHA-256 摘要和协议元数据，服务方可见出口 IP。原始命令、参数、路径和日志留在本地。可用 `--offline` 关闭请求，离线结果不能正式发布。

`report.html` 保留本地诊断，`evidence.html` 显示签发时间、摘要及核验状态。双时间戳、签名、时序和报告摘要均通过才生成 `public/`。跨库对照要求每个来源都通过，独立封存对照计划和完成清单，随包保留各库脱敏凭证。公开用例报告仅导出用例标识和状态等必要字段。服务标签、用例标识属于公开信息，避免使用主机名、路径或敏感文本。

历史报告及未取到时间戳的运行可做本地对照，无法事后补签为正式结果。退出码 0 不表示允许发布。仅 RESP 单库、跨库对照及性能报告可提交至网站，其他辅助报告可离线核验。参见[复核和发布命令](../PROTOCOL.zh-CN.md#可信证据和正式发布)。

## 公开范围与依据

默认只运行公开范围的用例。测试结束时，单库、嵌入式、跨库对照各自自动生成独立的
`report.html`。浏览器本地打开，无需服务器或网络；可按状态、分组、命令和差异筛选，
点击行查看完整原因或实测值。维护时请保留同目录的 HTML 模板。CSV 和 JSON 作为原始证据。

[visibility.py](visibility.py) 使用 Redis 8.12.0 [命令元数据](https://github.com/redis/redis/tree/8.12.0/src/commands)
中 SYSCMD、内部标志及明确的 internal command 描述，另排除下划线私有命名空间、BF.DEBUG、
CF.DEBUG 和 Sentinel 节点投票接口。第三方可在配置中追加 internal_commands 数组，以大写命令名
或 PARENT|CHILD 表示。服务端 COMMAND 返回的原始日志保留完整内容，主动请求和展示清单独立过滤。
废弃指令不执行、不列入覆盖表，使用 --include-internal 也不恢复。以 Redis 8.12.0 的 deprecated_since、DEPRECATED 和旧版 Search 接口清单为准。其他服务可用 deprecated_commands 数组追加命令或 PARENT|CHILD。
现行公开诊断、管理及可选命令继续列出，包括 JSON.DEBUG、SENTINEL DEBUG。SCRIPT DEBUG 随脚本套件开启。
若用例包含私有目标，默认跳过整项。已将公共断言与内部断言分开注册。

测试人员可单独运行以下命令。内部范围与公开范围的报告禁止混合对比。

```sh
python3 -B -m correctness --include-internal --only search.internal-availability \
  --out runs/private --engine nazo -- /opt/nazo-state-server '127.0.0.1:{port}' 64
```

### 参考实现复核

准备可信、已编译的 Redis 8.12.0 独立源码目录。下面第一条检查命令清单增删、内部与废弃分类、空 PEL
回复定义。第二条还需要 Tcl，执行上游自身的字符串、Stream 消费组、订阅和等待同步四个测试单元，采用回环 TCP 并禁用 Unix socket。
只在可丢弃的独立目录内运行。输出保存命令定义摘要、测试与程序哈希、运行参数、日志及完成标志。

```sh
python3 -B -m correctness.reference /opt/redis-8.12.0 --out runs/metadata
python3 -B -m correctness.reference /opt/redis-8.12.0 --out runs/reference --run-upstream
```

| 验证项 | 依据与判定 |
| --- | --- |
| RESP | [协议规范](https://redis.io/docs/latest/develop/reference/protocol-spec/) 。protocol.resp2-exact 和 protocol.resp3-exact 逐字节比较二进制、空值、空串、数组、整数及状态回复；其他用例以逻辑值为主 |
| Stream | [XPENDING 结构](https://github.com/redis/redis/blob/8.12.0/src/commands/xpending.json) 与 [消费组用例](https://github.com/redis/redis/blob/8.12.0/tests/unit/type/stream-cgroups.tcl) 。分开检查空列表摘要、重复确认、跨组隔离、非法 COUNT 后的归属及投递次数 |
| 订阅 | [投递语义](https://redis.io/docs/latest/develop/pubsub/) 和 [上游用例](https://github.com/redis/redis/blob/8.12.0/tests/unit/pubsub.tcl) 。退订确认后发布消息，再用同一连接 PING 检查有无残留推送 |
| 同步 | [WAITAOF](https://redis.io/docs/latest/commands/waitaof/) 与 [上游用例](https://github.com/redis/redis/blob/8.12.0/tests/unit/wait.tcl) 。普通写入回复、显式同步结果与重启读回独立观察 |

参考测试只证明指定的 Redis 参考环境运行了这些测试。其他引擎仅对本套件实际发出的请求负责。
公开时附版本、启动参数、筛选条件及逐项证据。不要按命令数给不同扩展集合的服务排名。
尚无穷举选项的证明、跨主机网络分区测试、长期随机历史证明或真实掉电证明。

## 完整功能与脚本范围

默认使用 [上级文档](../README.md) 的模块清单。Redis 与 Valkey 必须安装对应的完整模块包，
可用 `--module-dir /absolute/path` 或 profile 的 `module_dir` 指定目录。其他扩展用
`modules` 字符串数组提供可信的模块绝对路径（需支持 --loadmodule）。参数作用于数据节点，
不传给独立 Sentinel。每次启动核对进程映射，运行前后核对模块摘要。原生功能需在构建时启用。
明确使用 `--minimal` 才省略自动加载。精简与完整报告禁止合并。

默认排除 EVAL、EVALSHA、FCALL 及其只读变体、SCRIPT 和 FUNCTION 命令族。
如需单独验证脚本，加 `--include-lua`，此范围与默认报告不能混合。Sentinel 待执行通知
和 Redis 内部实现不在脚本 API 过滤范围内。原始 COMMAND 响应保留完整证据。

## 执行与复核

```sh
python3 -B -m unittest correctness.test_suite correctness.test_features
python3 -B -m correctness --engine nazo --out runs/nazo -- /opt/nazo-state-server '127.0.0.1:{port}' 64
python3 -B -m correctness --engine redis --out runs/redis -- /opt/redis-server --bind 127.0.0.1 --port '{port}' --save '' --appendonly no
python3 -B -m correctness --engine valkey --out runs/valkey -- /opt/valkey-server --bind 127.0.0.1 --port '{port}' --save '' --appendonly no
```

每次使用新的输出目录。运行结束后直接打开 report.html。cases.csv 逐项列出用例结果、耗时、
原因、目标和发送记录。coverage.csv 包含服务端声明、实际触达、关联用例和配置声明。
各项独立报告，无总分或一票否决。退出码 0 代表生成了有请求记录的报告，允许包含失败和错误。
参数不合法、无法产生任何请求记录、运行期间可执行文件变化等会返回非零。对照时检查计划、
实际运行记录和二进制摘要。SHA-256 清单绑定到已签名的完成清单。

```sh
python3 -B -m correctness.compare --out runs/comparison runs/nazo runs/redis runs/valkey
```

合并工具核对各报告文件清单，按用例名和指令名合并，另列 persistence.csv。
该表逐行对齐共用的持久化用例，检查点和 AOF 重写各自独立显示，
不应据此推断两者所用算法或持久性窗口相同。重复的标签需在启动时用 --label 区分。
比较前强制核对套件与目录摘要、模式、选中用例、种子、消息数、步数、时长、超时、所选自定义断言和显式排除项。
旧报告缺少比较字段时需重跑。不同启动参数、引擎特有功能和同步指令仍需按 plan.json 复核。
仅执行部分测试时，表外项目没有结论。

| 状态 | 含义 |
| --- | --- |
| PASS | 该用例全部断言通过，声明的测试目标已发出 |
| FAIL | 回复或状态与断言不符，检查是否适用该语义 |
| UNSUPPORTED | 实际收到未知命令或子命令等回复 |
| REJECTED | 服务端拒绝请求，可能涉及配置、权限或前置条件 |
| N/A | 架构不适用或配置明确排除，原因随表保留 |
| UNVERIFIED | 缺少适配器、不可观察或只能确认内部操作受限 |
| EXTERNAL | 外部 Sentinel 给出通过结果，不能归为被测数据库的原生指令 |
| ERROR | 运行异常，例如超时、连接中断或启动失败 |
| UNTESTED / NOT RUN | 尚无目标发送记录，或此次未选中 |

### 接入其他 RESP 服务

默认使用 resp 适配器，在本地启动隔离前台进程。只传服务自身的启动参数，必须包含 {port}，
可用 {dir} 表示临时工作目录。要求单实例、回环监听、无需初始认证。不要接入在线服务。
普通指令、事务、并发、阻塞、订阅和复制等用例直接使用 RESP。COMMAND 仅作为声明来源，
不可用时标为 unknown，继续发送测试。RESP 定义消息格式。具体命令的内置断言采用 Redis
兼容语义，协议相同并不保证语义相同。集群启动、Sentinel 和落盘故障等需要专用启动参数，
按下方配置声明启动方式和恢复契约后可直接测试，未配置的项目保留 UNVERIFIED。

```sh
python3 -B -m correctness --profile correctness/example.json --label my-service --out runs/other \
  -- /opt/my-resp --bind 127.0.0.1 --port '{port}'
```

可省略 --profile。配置文件须可信，scenarios 中的请求会直接发给临时实例。
使用 example.json 作为起点，按服务实际承诺调整。adapter 指定启动与故障适配器，
name 指定名称，commands 记录大写指令名和支持声明，不根据声明自动授予 PASS。
not_applicable 按完整用例名给出排除理由，公开对比时必须保留。scenarios 为每项自定义语义
新建独立实例，逐步发送 send 数组并核对 expect 或完整错误文本 error。支持 UTF-8 字符串、
数字、数组、布尔值与 null 回复。未知命令不会通过预期错误断言。自定义断言不覆盖内置结果。
例子见 [example.json](example.json)。

### 仅验证自定义 RESP 契约

非 Redis 服务使用 `--contract-only` 和 resp 适配器。只运行明确给出的场景，不自动发送
COMMAND、PING、HELLO，不加载 Redis 模块、命令目录或保留名称规则。指令可见性仅由该配置的
internal_commands、deprecated_commands 和 --include-internal 控制。每个场景独占一个新进程和连接。
例如将下面内容保存为 contract.json，按目标服务的约定替换指令和预期回复。

```json
{"scenarios":{"roundtrip":[
  {"send":["PUT","k",{"hex":"00ff"}],"expect":"OK"},
  {"send":["FETCH","k"],"wire_hex":"24320d0a00ff0d0a"}
]}}
```

```sh
python3 -B -m correctness --contract-only --profile contract.json --out runs/custom -- /opt/my-resp --port '{port}'
```

send 使用 RESP 批量字符串数组，命令名为文本，参数可为字符串、整数或十六进制字节对象。
expect 比较逻辑值，error 比较完整错误文本，wire_hex 逐字节核对一个回复帧（上例为内容 00 ff 的两字节批量字符串）。
三种断言每步只能选一种。仅支持 wire.py 能解码的帧和本地可隔离的前台 TCP 服务。
不自动推导服务语义，不凭其他指令的成功推断未测行为。配置、参数及事件均会留档，勿使用真实凭据。

### 通过配置接入 Cluster、Sentinel、崩溃恢复和故障注入

在 Linux 隔离环境中使用 Python 3.11+。下面的示例使用 KiviDB 1.3.0 和独立的 Redis 8.12.0
Sentinel 进程，均以前台方式运行。KiviDB 的启动参数已经写入预设。将末尾两个可执行文件
路径替换为本机绝对路径。在 benchmarks/nazo-state 目录执行。

```sh
python3 -B -m correctness --profile correctness/presets/kividb.json \
  --only cluster. --only sentinel. --only replication. --only storage. \
  --out runs/kividb-ha --sentinel-bin /opt/redis-server -- /opt/kividb
```

不指定 --sentinel-bin 且未在配置中提供 executable 时，依赖外部 Sentinel 的行标为
UNVERIFIED。外部模式下 registry 与 diagnostics 检查该 Sentinel 本身，crash 与 failover
验证它对被测主从的实际切换。不可将此结果表述为被测服务自带 Sentinel。
取消所有 --only 即可同时执行普通 RESP 用例。可在每次运行时用 --label 区分版本。

接入新服务时复制 [kividb.json](presets/kividb.json) 修改。也可参考 [redis.json](presets/redis.json)、
[valkey.json](presets/valkey.json) 和 [nazo.json](presets/nazo.json)。--engine 指定内置预设，
--profile 可按顶层字段覆盖，嵌套对象整体替换。自定义引擎保留默认 resp 并设置 name。
配置内容随 plan.json 归档，避免将口令等敏感数据写入参数。仅使用可信的配置和二进制。

| JSON 字段 | 约定 |
| --- | --- |
| launch | 服务端参数数组，插入可执行文件之后。支持 {port} 和 {dir}，限定回环监听 |
| cluster | args 为节点追加参数。默认独立分配 {bus}，bus_offset 用于固定端口差。meet_bus 控制 MEET 是否传总线端口 |
| sentinel | args 为哨兵参数。external 为 true 时用 --sentinel-bin 或 executable，命令行优先。配置内可直接给绝对路径 |
| 两种角色 | inherit 控制是否沿用 launch 和原参数，集群默认开启，哨兵默认关闭。config 为首次写入的配置内容，args 使用 {config} 引用，重启保留改写结果 |
| storage.modes | 按 always、everysec、no 指定追加参数。仅选择适用策略，参数支持 {dir} 和 {port} |
| storage.barriers | 每个策略的 send 和 expect 数组或回复值。缺省时普通崩溃测试只观察重启，不证明同步完成 |
| storage.commands | 可选扩展 checkpoint、waitaof、rewrite。storage.snapshot 是临时目录中的快照相对路径，magic 是可接受的快照及全量复制头列表 |
| storage.log | 临时目录内的相对路径或 glob，必须恰好匹配一个非空活动日志。支持单文件、分段增量文件和 WAL |
| storage.failure | always 同步/写入故障契约。exit 要求进程退出并核对 exit_code。fence 要求故障解除后继续拒写，refusal 默认为 MISCONF |
| storage.tail_bytes | 离线截短末尾帧的字节数。exact_repair 另检查恢复后的日志等于完整前缀 |
| storage.test_sync_fence | 对 no 策略的显式屏障注入 EIO，检查后续管线写入未执行 |
| storage.retry | everysec 写满后通过 send 的回复检查 failed 和 recovered 字段，pending 可配置同步探测请求及预期回复，reply_timeout 在 storage 下指定等待秒数 |

省略某个角色代表未知，设为 false 代表明确不适用。单项排除请在 not_applicable 写明理由。
仅实现 SET/GET 也可运行 storage.basic-*。storage.crash-* 额外要求哈希、Stream 和消费者组。
故障测试需要 Linux 动态链接、cc 及可拦截的系统调用。日志目标不唯一或未观察到注入命中不会计为通过。
直接系统调用、io_uring、mmap、多文件事务、自定义选主协议或不符合现有契约的故障响应仍需要新测试代码。

storage.fault-everysec-full 检查解除写满后能否继续落库。storage.fault-everysec-crash
在写满未解除时杀进程，分别记录 ack_while_full、reply_seconds、sync_reply 与 probe_present。
例如 SET 已回复 OK、WAITAOF 返回 [0,0] 且探针重启后消失，表示异步确认有丢失窗口。
此项 PASS 只说明同步探测符合配置、已同步前缀完好、被拒绝的后续写入未出现。务必同时阅读观测列。

### 加压与复现

```sh
python3 -B -m correctness --out runs/stress --messages 10000 --deadline 240 \
  --only stream.groups-recovery --only stream.multi-producer --only pubsub.fanout \
  --only blocking.registration-race -- /opt/nazo-state-server '127.0.0.1:{port}' 64
python3 -B -m correctness --out runs/model --only model. --steps 10000 --seed 123 \
  -- /opt/nazo-state-server '127.0.0.1:{port}' 64
```

--only 按名称前缀选择，可重复，除 --contract-only 外仍执行 COMMAND。用相同种子重放独立的字符串、集合、
列表、哈希模型，线程调度不保证重复。并发检查包含单赢家、精确计数、读写快照和
20 组各 9 次操作的有界线性一致性搜索，只覆盖这些已观察历史。
MSET 和 MSETEX 的并发快照每轮使用两次唯一值写入和两次读取，同时核对上轮终值、实时先后与本轮终值。
[字符串上游用例](https://github.com/redis/redis/blob/215f2e33da9dfb2e0783cdd3a7acd29f8f6e9dd2/tests/unit/type/string.tcl#L300-L352)
对应的 MSETEX 检查包括共享截止时间、NX/XX 条件失败后的状态、KEEPTTL 和实际过期。
SET KEEPTTL 比较写入前后的绝对毫秒截止时间。

| 重点 | 实际断言 |
| --- | --- |
| Stream | 单调 ID、范围、删除裁剪、阻塞广播、分组隔离、PEL 归属与投递次数、断连后接管、游标分页、幂等、NACK、DUMP/RESTORE |
| Pub/Sub | 订阅确认、频道和模式重叠、分片、二进制与大消息、RESP3 推送、重连不补发、每个发布者的顺序及扇出、短时暂停读取 |
| 阻塞 | 超时按客户端实测耗时、空回复与同连接 PING 判定。需确认等待者注册的唤醒、FIFO 等用例另用 CLIENT LIST 观察 b 标志。还检查事务、取消、断连、管线、注册竞态、列表及有序集合移动、TS.READ |
| 其他 | 读写语义、错误与副作用、成员过期、扫描、脚本和函数、JSON、搜索、向量、概率结构、时间序列及部分管理命令 |

独立积压测试不执行删除，接受 XAUTOCLAIM 的两元素回复或附带空删除列表的三元素回复。
逐条核对接管内容、所有者、投递次数与清空后的 PEL。删除场景仍单独要求正确的删除 ID。
MEMORY MALLOC-STATS 只检查诊断可用性，非空但不含数字的说明记为未验证，不以文本长度判错。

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
Path('correctness/catalog.txt').write_text(''.join(x+'\n' for x in sorted(names)))
PY
```

coverage.csv 区分声明、计划、实际发出及通过。PASS 只表示已注册用例通过，
PARTIAL 表示仅部分通过，REVIEW 需追溯失败用例，UNTESTED 包括前置失败后没执行到的指令。
用例状态区分 UNSUPPORTED、REJECTED、FAIL、UNVERIFIED 和 ERROR。
一个复合用例失败不意味着全部关联指令都有缺陷。events.jsonl 按单调时间记录连接、
请求、回复及断开，二进制采用 Base64。plan.json、result.json、server.log 和 failure.txt
供复查。日志包含启动参数与合成测试数据，发布前检查路径和敏感信息。

gaps.txt 固定上一版 Nazo-State 报告中 302 个 UNTESTED 名称。单元测试检查未废弃项均有注册目标。
注册、已发送、验证通过分别统计。父命令、子命令分别计数。部分命令仅检查错误边界或帮助，
PASS 不表示验证了所有选项。302 项历史清单含内部接口，新版公开清单不以此为分母。
如需核对旧清单请单独运行 --include-internal。内部 Search 入口明确拒绝操作时记录 UNVERIFIED。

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

### 负向测试、状态一致性与时序

* `negative.arity-*` 依据预列的公开数据指令检查缺少必需参数。不会从 COMMAND 自动挑选管理操作。每项独立记录，未知命令不能作为有效拒绝。仅通过负向用例的指令最多记为 PARTIAL。
* `negative.type-*` 使用语法正确的请求访问类型不匹配的键，要求 WRONGTYPE。溢出、无效分数、选项冲突、非法索引、Stream ID 和多键写入另有具体断言。另一条连接复核原值、目标、见证键和剩余 TTL。原连接须能继续执行 PING 和正常写入。
* 条件写入失败、WATCH 冲突与 DISCARD 均检查不可见的写入。EXEC 中单条执行错误要求其前后合法操作仍生效。消费组检查重复建组、无效 ACK 与重复 ACK 后的待确认消息。
* 阻塞超时依次请求 80、200、450 ms。以单调时钟测量，容差为提前 5 ms、延后 250 ms，随后检查新数据未被旧等待者取走。键、哈希字段和集合成员实际到期检查要求截止前 25 ms 内有存活样本，提前超过 5 ms 或迟至 150 ms 后仍可读判失败。无法获得关键采样记 UNVERIFIED。容差是本套件的观测标准。
* 使用 `--only negative. --only blocking. --only storage.` 可独立复测。逐项原始请求、响应、时序和证据保存在私有目录。公开报告保留脱敏状态。测试覆盖列出的契约，不代表穷举所有指令组合。

### 落库、恢复和熔断

* `storage.crash-prefix-*` 连续提交 16 笔事务，每笔更新两个键并递增一次计数。恢复后要求三者对应同一前缀。异步无同步保证时允许观察到合法短前缀，记录为未验证。
* `storage.crash-transaction-*` 核对 DISCARD、执行期溢出、未 EXEC 时进程终止，以及恢复后再次写入并重启。`storage.crash-expiry-*` 在仍存活的短 TTL 键到期前终止进程，停机跨过截止时间，核对删除、覆盖、PERSIST、长期 TTL 和再次重启。always 依赖已确认写入，其他模式必须取得预设屏障确认。RDB 快照同时核对删除和溢出拒绝。

* always、everysec、no 分别测试进程崩溃恢复。storage.basic-* 和 storage.crash-* 的普通用例均不追加同步。
  独立的 basic-synced-* 和 crash-synced-* 要求配置并成功执行显式同步，未配置时记 UNVERIFIED。
  普通用例检验本次已确认写入是否全部读回。everysec/no 未同步时，若仅观察到合法前缀，记 UNVERIFIED 并保留原因。拆分的多键写入、矛盾的计数及同步成功后丢失仍判 FAIL。对比确认记录、文件长度及摘要、
  删除、计数、多键写入、哈希、Stream 内容、PEL 所有者和 ACK。另测 RDB 快照、检查点及重写。
* 原生故障测试需 cc 和允许动态加载的 Linux 二进制。disk_fault.c 仅注入测试子进程，
  仅在标记存在时匹配临时 state/state.wal 的设备号与 inode。未命中注入点会失败。
  延迟同步时先检查未提前确认，再放行真实系统调用。模拟写满 ENOSPC 和同步 EIO 时，
  取消故障后新连接仍须收到 MISCONF。杀进程重开后必须保留已同步前缀、排除被熔断写入，
  并能重新写入、同步和再次恢复。显式屏障后的写入隔离仅适用于声明此契约的服务。
* Redis、Valkey 使用 appendonlydir 下唯一的增量 AOF。用硬链接固定临时目标 inode，
  标记存在时拦截该文件的 write、writev、fsync 或 fdatasync。always 下延迟同步检查回复顺序，
  EIO 和 ENOSPC 需断开且进程以 1 退出，恢复时核验已确认前缀，写满时排除失败写入。
  everysec 写满时核验 INFO 中的错误、第二连接 MISCONF、撤销故障后的自动重试、
  WAITAOF 和重启状态。另测停机后截掉最后一条 MSET 的末尾两字节并检查恢复与再次追加。
  这些断言针对当前适配器的同步策略，其他实现可增加自己的故障用例。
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
此项独立生成报告。result.json 记录额外试验模块摘要。
长时间运行会增加 Stream 和日志占用，调高 --deadline 时为末尾接管和校验预留时间。

## TLS 1.3 互操作

主矩阵分别记录 tls.classic（X25519）和 tls.hybrid（X25519MLKEM768）。
建议测试机使用 OpenSSL 3.5+。每项仅向服务端提供一个组，核对实际协商组、协议版本、
临时自签证书信任和 localhost 名称，精确比对 PING 和含 NUL、CRLF 的 SET/GET 回复。
另测错误主机名、不信任证书和明文 PING。证书采用 ECDSA P-256，后量子范围限于密钥交换。
握手日志在 events.jsonl，私钥随临时目录清理。TLS 行独立于明文命令覆盖率。

Redis、Valkey 和启用 TLS 的 KiviDB 预设已提供启动参数。用下列命令单独运行，inventory 仍用明文临时实例。

```sh
python3 -m correctness --engine redis --only tls. --out runs/redis-tls -- \
  /usr/bin/redis-server --bind 127.0.0.1 --port '{port}'
```

其他引擎在 profile 中提供如下字段，按实际 CLI 替换。args 是专用 TLS 进程的完整参数，
不含程序名和由工具追加的模块参数。必须只监听回环。缺配置或客户端缺组记 UNVERIFIED，
显式 tls=false 记 N/A。已配置的握手失败只说明该配置下未通过，不能推断所有构建均不支持。

```json
{"tls":{"args":["--bind","127.0.0.1","--port","0","--tls-port","{port}",
 "--tls-cert-file","{cert}","--tls-key-file","{key}","--tls-ca-cert-file","{cert}",
 "--tls-auth-clients","no"]}}
```
