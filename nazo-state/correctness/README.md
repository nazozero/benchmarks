# 正确性与协议兼容性

在 benchmarks/nazo-state 目录执行。Linux、Python 3.11+、可读 /proc、无额外 Python 依赖。
只使用可信的独立前台程序和空白数据目录。不要传现有数据库地址、外部配置、持久化目录、
生产凭据或守护进程参数。测试会删除数据并修改临时实例的配置及 ACL。
每个用例启动新进程，检查回环监听端口归属，单独记录日志和连接事件，最后清理进程组。
测试机应独立，正确性与性能分开执行。无总时限，默认单次 IO 5 秒、单用例 120 秒。

## 执行与复核

```sh
python3 -B -m unittest correctness.test_suite
python3 -B -m correctness --out runs/nazo -- /opt/nazo-state-server '127.0.0.1:{port}' 64
python3 -B -m correctness --out runs/redis -- /opt/redis-server --bind 127.0.0.1 --port '{port}' --save '' --appendonly no
python3 -B -m correctness --out runs/valkey -- /opt/valkey-server --bind 127.0.0.1 --port '{port}' --save '' --appendonly no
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
* async 要求全部 stream、blocking、pubsub 用例通过，包括 TS.READ 等扩展。
* all 要求整个命令并集和所有用例通过，包括不一定适用的顶层容器、模块和管理命令。
  目前仍有未覆盖项，此检查预期会拒绝全覆盖声明。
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
Path('correctness/catalog.txt').write_text(''.join(x+'\n' for x in sorted(names)))
PY
```

coverage.csv 区分声明、计划、实际发出及通过。PASS 只表示已注册用例通过，
PARTIAL 表示仅部分通过，REVIEW 需追溯失败用例，UNTESTED 包括前置失败后没执行到的指令。
用例状态区分 UNSUPPORTED、REJECTED、INCORRECT、UNVERIFIED 和 ERROR。
一个复合用例失败不意味着全部关联指令都有缺陷。events.jsonl 按单调时间记录连接、
请求、回复及断开，二进制采用 Base64。plan.json、result.json、server.log 和 failure.txt
供复查。日志包含启动参数与合成测试数据，发布前检查路径和敏感信息。

本套件尚未覆盖每个选项组合、跨节点拓扑、全部扩展、长期慢消费者、断电和完整恢复。
DUMP/RESTORE 仅验证序列化往返。崩溃恢复另见 ../acceptance/README.md。
