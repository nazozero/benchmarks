# Benchmarks

[English](README.md) · **简体中文**

面向 RESP 服务端的性能基准与正确性测试。可以直接比较各项负载下的吞吐量、尾延迟和资源占用，也可以下载证据，独立复核结果。

[项目首页](https://nazozero.github.io/benchmarks/) · [性能结果](https://nazozero.github.io/benchmarks/resp/#results) · [正确性结果](https://nazozero.github.io/benchmarks/correctness/)

## 从这里开始

| 想做什么 | 入口 |
| --- | --- |
| 运行基准测试或接入其他服务 | [RESP2 快速开始](nazo-state/README.zh-CN.md) |
| 了解各项负载如何测量 | [负载说明](https://nazozero.github.io/benchmarks/resp/#workloads) |
| 核验签名和时间戳 | [复核已发布结果](nazo-state/README.zh-CN.md#复核已发布结果) |
| 检查命令行为和兼容性 | [正确性测试](nazo-state/correctness/README.md) |
| 测试嵌入式存储和恢复 | [嵌入式验收](nazo-state/acceptance/README.md) |

公开报告按共同负载展示实测数据，统计检验是否分出胜负不影响展示。工具已支持的新增场景将在测量和核验完成后展示。

[单机及多机轮换与持久化测试](nazo-state/FLEET.md)
