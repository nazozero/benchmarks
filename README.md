# Benchmarks

**English** · [简体中文](README.zh-CN.md)

Reproducible benchmarks and correctness tests for RESP servers. Explore measured throughput, tail latency and resource use, or verify the evidence behind each result.

[Project website](https://nazozero.github.io/benchmarks/) · [Performance results](https://nazozero.github.io/benchmarks/resp/#results) · [Correctness results](https://nazozero.github.io/benchmarks/correctness/)

## Start here

| Goal | Guide |
| --- | --- |
| Run a benchmark or add a server | [RESP2 quick start](nazo-state/README.md) |
| Understand the workloads | [Workload definitions](https://nazozero.github.io/benchmarks/resp/#workloads) |
| Check signatures and timestamps | [Verify the published results](nazo-state/README.md#verify-the-published-results) |
| Test command behavior and compatibility | [Correctness suite](nazo-state/correctness/README.md) · 中文 |
| Test embedded storage and recovery | [Embedded acceptance](nazo-state/acceptance/README.md) |

The chart includes shared measurements regardless of whether a paired test finds a winner. The toolkit also includes new scenarios that will appear after measurement and verification.

[Single-host and multi-host rotation with persistence testing](nazo-state/FLEET.md)
