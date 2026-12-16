# 压力测试工具

这些脚本用于隔离测试环境，会创建测试用户、优惠券和订单，部分测试会删除指定缓存 Key、修改测试 Token TTL。不要指向生产数据库或 Redis。原始输出保存在 `benchmark/results/`，默认不提交，以避免泄露 Token、业务数据或本机路径。

## 小规模起步

先启动 MySQL、Redis、Kafka 和后端，在项目根目录运行：

```powershell
python benchmark/auth-benchmark.py --users 20 --requests 2000 --concurrency 20
powershell -ExecutionPolicy Bypass -File benchmark/run-cache-benchmark.ps1 -LoadThreads 20 -LoadLoops 100 -RampSeconds 10 -JMeterPath "你的JMeter目录/bin/jmeter.bat" -RedisCliPath "你的Redis目录/redis-cli.exe"
python benchmark/seckill-benchmark.py --stock 20 --users 40 --concurrency 10
```

Python 脚本使用标准库；认证及秒杀脚本依赖 redis-cli，参数详情用 `--help` 查看。缓存脚本依赖 JMeter 5.6.3 与 redis-cli。公开初始化数据包含 ID=1 的虚构商户。

## 脚本说明

| 文件 | 测量内容 |
| --- | --- |
| auth-benchmark.py | 多 Token 身份一致性、请求耗时与 TTL 续期 |
| cache-benchmark.jmx / run-cache-benchmark.ps1 | 删除指定 Key 后冷路径、单线程热路径、热缓存负载；JMeter 原始样本与 HTML 报告 |
| http-warmup.py | HTTP 预热 |
| voucher-cache-benchmark.py | 热点券接口；配合后端参数做 Caffeine 开/关对照 |
| shop-protection-benchmark.py | 不存在 ID 与热点 Key 失效后的请求 |
| seckill-benchmark.py | 抢券受理、重复申请检查、订单 ID 可见性轮询 |
| sharding-route-benchmark.py | 已准备历史路由数据的 ID 返回一致性；不是完整订单查询 |

运行其他脚本前先阅读 `--help`，自行准备隔离测试券/历史路由数据。仓库不包含历史 Token、已过期的测试券或十万条生成数据。

## 解释指标前必须知道

- Python 查询脚本使用共享请求计数与延迟启动线程；请求可能在线程全部启动前结束。配置并发是上限，不是持续实测并发。
- JMeter 固定循环数与 ramp-up 组合也可能使早启动的线程提前退出。短时 QPS 会受升压限制。
- 除商户缓存 JMeter 外，历史 Python 实验主要保留汇总而非逐请求样本，不能据此重算所有百分位或统计置信区间。
- 秒杀脚本先预检 1 单；基础档并发阶段实际是剩余 999 个用户，不是整批同时发起。
- 秒杀“asynchronousPersistence”字段实际来自订单 ID 接口可见性轮询，可能命中缓存/路由，不能当成数据库提交延迟或 Kafka 端到端时延。
- 秒杀脚本短连接轮询曾在大样本下触发 WinError 10055；先改进连接复用与数据库批量核验，再做更高档位。
- `X-Forwarded-For` 用于本地模拟不同客户端，测试未证明公网限流效果；生产需设置可信代理边界。
- 脚本不会自动清理所有测试数据；请使用可销毁的专用环境，按测试数据标识核验后处理。

历史结果和失败分析见 [2026-12-09 报告](../docs/benchmark-2026-12-09.md)。本次发布整理没有重新运行压力测试。
