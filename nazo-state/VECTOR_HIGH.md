# Million-vector high recall / 百万级向量高召回率

## Run and review

```sh
bash run-vectors.sh --high-recall ./high01
"${XDG_CACHE_HOME:-$HOME/.cache}/resp-vector-v1/bin/python" -B vector_high.py review ./high01
```

Only the first command starts databases. Use the same work directory, source, binaries and dataset to resume. The default is the five-service suite. Pass `--services services.json` for the existing RESP vector adapter format. An explicit list replaces the defaults. Each server must run in the foreground on the private loopback port. Use an isolated Linux host with Python 3.11+, venv, OpenSSL 3, a Rust compiler and sufficient memory. The launcher provisions missing dependencies on supported hosts. The built-in installer uses the cached official distributions or the upstream build recipe. Record the actual binary hashes in any comparison.

第一条命令仅启动本专项，不运行常规负载、稳定性、FLAT 或 arXiv 测试。默认使用 nazo-state、Redis、KiviDB、Dragonfly、Kevy。通过 `--services` 可使用其他兼容服务。第二条命令用同一份本地 GloVe 数据复核，不启动服务。运行时需要时间戳服务，离线复核使用已有凭证。

## Protocol

- Use the pinned GloVe 1,183,514 × 100 FP32 corpus and cosine Top-10. Compute exhaustive FP64 ground truth from the original FP32 vectors and handle ties at rank 10. Calibration uses test IDs 0–999. Measurements use IDs 1,000–9,999.
- Use the largest discovered physical server pool and a separate client pool, one request in flight per connection, up to 32 connections. Rotate query order with the same fixed seeds for every engine. Each complete pass partitions all 9,000 queries across the clients. Workers synchronize at pass boundaries. Timing includes those barriers. A formal window and each control must last at least 3 seconds and cover at least one full pass.
- On the first fresh index, test the default and EF 64 through 8,192 by powers of two until reaching 99.9% or an explicit parameter rejection. Refine the brackets for 95%, 99% and 99.9% twice. Choose the fastest eligible observed calibration point per target, breaking ties by lower P99. If none qualifies, retain the best observed recall. Deduplicate configurations and freeze them before opening the holdout set. A rejection, timeout and recall miss are different outcomes. Search is bounded and cannot prove the engine's theoretical maximum.
- Use three fresh processes and indexes per service. Measure four rounds per build. Repeat rounds 3 and 9 as A/A controls with identical query orders. Controls do not affect the 12-round scores. Only configurations meeting a target in every scored round are eligible. Select the highest median QPS among those measured configurations. Report the best observed recall separately on a miss. Build-block 95% bootstrap intervals describe variation between runs on this query set. They do not establish a population guarantee at 99.9%.
- One failed build restarts once with a clean process. Other services can proceed. A signed checkpoint is reused only for the same frozen plan. Missing builds prevent sealing. The planner and final manifest use RFC 3161 timestamps. Keep resume.pem and diagnostic logs private. The reviewer replays every returned ID, checks cosine order, clock evidence and hashes, and regenerates summary.json and targets.csv.

## 结果解读

正式查询共 9,000 条，每遍有 90,000 个 Top-10 近邻位置。校准和正式查询分离，三次独立建索引各运行四轮。第 3、9 轮做 A/A 对照。不同目标命中相同配置时只测一次。每档以 12 轮最低召回率判定，达标配置中选取吞吐中位数最高者。未达标行的主吞吐列留空，单列展示最佳召回率配置的吞吐。不能把未达标推断为数据库不支持更高精度。置信区间按三次建索引分组重采样，反映当前查询集上的波动。

## Scope of the historical report

Valkey and Garnet were excluded after observing excessive index build times. On the previous 12-core GloVe run their three builds together took about 68 of 89 minutes. This was a runtime-budget decision based on build performance. It does not establish a retrieval ranking. Only the five remaining measured services enter this comparison.

上次 12 核 GloVe 测试中，Valkey 和 Garnet 的三次建索引合计约占 89 分钟中的 68 分钟。因建索引表现不佳、耗时过长，本次放弃这两库的向量性能评测。该决定基于测试时间成本，不代表对两库所有查询性能的判断。历史下载包保留其余服务逐次签名，原始签名计划中的参与者和摘要不作改写。
