# High-concurrency Life Service Platform

面向本地生活场景的服务平台，覆盖商户查询、用户登录、优惠券秒杀、异步订单与社交互动。围绕热点数据访问和集中抢购场景，结合 Redis 多级缓存、Lua 原子操作、Kafka 异步处理与 ShardingSphere 数据路由，提供业务实现与配套性能测试工具。

## 技术栈

Java 17 · Spring Boot 3.5.4 · MyBatis-Plus · Redis · Redisson · Kafka · ShardingSphere · Caffeine · MySQL 8 · Vue 3 · Vite · JMeter · Python

## 核心能力

| 方向 | 当前实现 |
| --- | --- |
| 共享登录态 | Redis + Token、双拦截器、ThreadLocal 身份上下文与续期；验证码登录及已有密码用户登录 |
| 热点缓存 | 商户 Redis 缓存、布隆过滤器、空值缓存、锁保护；优惠券 Caffeine + Redis 多级缓存 |
| 优惠券秒杀 | 访问令牌、限流、Redis + Lua 资格校验与库存预扣、数据库条件扣减、事务 |
| 异步订单 | 当前主链路为 Kafka，包含消费确认、重试及补偿逻辑；可靠性存在待修复问题 |
| 数据路由 | ShardingSphere 两库分片，订单路由表、分布式 ID |
| 社交功能 | 关注与共同关注、探店点赞、Feed 流、附近商户、签到 |

## 工程与测试支持

- 修复密码登录与前端业务失败提示，清理预填凭据和浏览器 Token 日志。
- 增加 `benchmark.cache.local.enabled` 对照参数，默认开启本地缓存。
- 提供认证、商户缓存、多级缓存、缓存保护、秒杀及路由测试脚本。
- 记录 2026-12-09 本机实验结果与失败案例，明确指标口径。
- 分离私有配置与公开模板，提供不含原始用户数据的初始化 SQL。

## 性能测试

### 测试环境与结果概览

测试日期：2026-12-09。客户端与后端同机，后端单实例。

| 项目 | 配置 |
| --- | --- |
| CPU / 内存 | Intel Core i5-11400H，6 核 12 线程 / 约 16 GB |
| 系统 / Java | Windows / JDK 17.0.1 |
| 数据存储 | MySQL 8.0.30、Redis 5.0.14.1 |
| 消息队列 | Kafka 3.9.2，秒杀 Topic 为单分区、单消费者 |
| 压测工具 | JMeter 5.6.3、Python 脚本 |
| 后端 JVM | `-Xms256m -Xmx1536m` |

表中线程数为配置上限；QPS 为对应测试窗口的请求吞吐，汇总指标取各轮中位数。具体升压方式与统计口径见[完整报告](docs/benchmark-2026-12-09.md)。

| 实验 | 负载与样本 | 结果 |
| --- | --- | --- |
| 身份上下文校验 | 500 Token，最多 200 工作线程，2 万请求 × 3 轮 | 汇总记录中 6 万请求无业务错误/身份不匹配；各轮 QPS 中位数 1634.66，P95 中位数 154.37 ms |
| 商户冷热路径 | 每轮各 100 次冷/热单线程请求，3 轮 | 各轮平均延迟降幅的中位数 82.57%；冷路径并非纯数据库基线 |
| 优惠券多级缓存 | 20 张热点券，每组 2 万请求 × 3 轮 | Avg 中位数 11.47 → 10.42 ms（下降 9.15%）；P95 中位数 27.55 → 25.54 ms |
| 秒杀基础档 | 1000 用户竞争 500 库存，最多 100 工作线程 | 1 次预检 + 999 次并发阶段请求；受理 500，物理库核验 500 单、无重复、库存为 0 |
| 订单 ID 路由 | 10 万历史订单及路由记录，每轮 1 万请求，3 轮 | 返回 ID 断言错误为 0；QPS 中位数 692.82，P95 中位数 146.68 ms；不是完整订单查询 |

### 1. 登录态与用户上下文

使用 500 个独立 Token 访问 `/user/me`，校验每次响应的用户 ID；最多 200 个工作线程，每轮 20,000 次请求，预热 30 秒、升压 10 秒。

| 轮次 | QPS | Avg（ms） | P95（ms） | P99（ms） | 错误 / 身份不匹配 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 1619.82 | 72.91 | 155.34 | 195.93 | 0 |
| 2 | 1634.66 | 71.77 | 154.37 | 196.54 | 0 |
| 3 | 1641.76 | 71.24 | 149.98 | 187.52 | 0 |

累计 60,000 次正式请求，记录中未出现身份不匹配。三轮均验证了登录续期：将一个测试 Token 的 TTL 缩短为 60 秒后访问接口，TTL 恢复至当前配置值 2,160,000 秒。

### 2. 商户冷热缓存对照

每轮分别执行 100 次冷路径和 100 次单线程热缓存请求，再执行最多 200 线程、每线程 100 次的热缓存负载。

| 轮次 | 冷路径 Avg（ms） | 热路径 Avg（ms） | 本轮延迟降幅 | 热负载 QPS | 热负载 P95（ms） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 5.89 | 1.01 | 82.85% | 2001.60 | 1 |
| 2 | 5.17 | 1.04 | 79.88% | 2002.40 | 1 |
| 3 | 5.05 | 0.88 | 82.57% | 2002.00 | 1 |

各轮延迟降幅的中位数为 82.57%，记录中业务错误为 0。冷路径通过删除指定商户 Key 触发，包含缓存未命中、锁处理与数据库回源；热负载耗时使用 JMeter 毫秒计时。

### 3. Caffeine + Redis 多级缓存

使用同一批 20 张热点券进行对照，每组每轮 20,000 次请求、最多 200 个工作线程。通过 `benchmark.cache.local.enabled` 切换 Caffeine 读写，保留其他锁与业务流程。

| 配置 | 第 1 / 2 / 3 轮 Avg（ms） | Avg 中位数（ms） | P95 中位数（ms） | QPS 中位数 |
| --- | --- | ---: | ---: | ---: |
| Redis-only | 12.02 / 11.47 / 10.99 | 11.47 | 27.55 | 1990.21 |
| Caffeine + Redis | 10.43 / 10.42 / 10.27 | 10.42 | 25.54 | 1989.83 |

本组对照中，平均响应耗时中位数下降 9.15%，P95 中位数下降 7.30%，吞吐基本相当。

### 4. 秒杀基础档与订单核验

1000 个用户竞争 500 份库存，最多 100 个工作线程；先执行 1 次预检，再进行剩余 999 次请求的并发阶段。

| 指标 | 结果 |
| --- | ---: |
| 请求受理 / 拒绝 | 500 / 500 |
| 并发阶段 QPS | 228.94 |
| Avg / P95（ms） | 419.52 / 873.03 |
| 物理分片订单总数 / 唯一用户数 | 500 / 500 |
| 重复用户订单 / MySQL 剩余库存 | 0 / 0 |

该轮通过独立数据库核验确认 500 单落库，没有观测到超卖或重复订单；单独重试一位已购用户，收到重复领取拒绝。更高负载档位的测试过程与问题分析保留在完整报告中。

### 5. 十万级订单 ID 路由查询

通过 SQL 准备 10 万条历史订单及 10 万条对应路由记录，分布在两库四表；最多 100 个工作线程，每轮 10,000 次查询，验证接口返回的订单 ID。

| 轮次 | QPS | Avg（ms） | P95（ms） | P99（ms） | ID 断言错误 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 688.96 | 94.33 | 157.39 | 267.37 | 0 |
| 2 | 712.67 | 89.57 | 140.33 | 249.28 | 0 |
| 3 | 692.82 | 93.54 | 146.68 | 263.12 | 0 |

QPS 中位数 692.82，P95 中位数 146.68 ms。测量对象为订单 ID 路由接口，不包含完整订单详情读取。

### 测试资料

- [完整压测报告](docs/benchmark-2026-12-09.md)：各项实验、缓存保护观察、高负载问题分析与后续优化方向。
- [16 份历史汇总记录](docs/benchmark-evidence/summary-records.json)：对应实验参数和指标；为汇总记录而非逐请求样本。
- [压测脚本与运行说明](benchmark/README.md)：认证、缓存、秒杀和路由测试入口。

## 项目结构

```text
life-service-core-service/             业务入口、控制器、服务、Kafka 消费
life-service-common/                   公共工具、异常与常量
life-service-parameter/                DTO / VO
life-service-sharding/                 分片适配
life-service-id-generator-framework/   分布式 ID
life-service-redis-tool-framework/     Redis 缓存、限流与令牌
life-service-redisson-framework/       锁、延迟队列等组件
life-service-mq-framework/             消息生产与消费抽象
life-service-vue3/                     Vue 前端
sql/public/                   无历史用户数据的建表与演示数据
benchmark/                    压测脚本
docs/                         实验与安全说明
```

## 本地启动

Windows 建议克隆到较短路径，并启用 Git 长路径支持（仅对本次克隆仓库生效）：

```powershell
git clone -c core.longpaths=true https://github.com/Allenwannasleep/High-concurrency-Life-Service-Platform.git
cd High-concurrency-Life-Service-Platform
```

模块目录与构建产物统一使用 `life-service-*` 命名。数据库名称、Redis Key 和 Java 包名暂不迁移，以兼容已有数据和配置。

仅在隔离的学习/测试环境运行。需要 JDK 17、Maven、Node.js（兼容 Vite 6）、MySQL 8、Redis、Kafka；本项目未提供一键安装中间件。

### 1. 初始化数据库

先启动 MySQL，在项目根目录打开终端并登录：

```powershell
mysql -u root -p
```

在 MySQL 客户端依次执行：

```sql
SOURCE sql/1_create_database.sql;
SOURCE sql/public/hmdp_0.sql;
SOURCE sql/public/hmdp_1.sql;
```

公开 SQL 不删除已有表；仅用于新建空库。已有本地数据库无需再次导入。它只包含结构及虚构商户，不包含历史账号、订单或本次压测数据。

### 2. 配置数据库连接

首次克隆后复制模板（已有配置时不要覆盖）：

```powershell
Copy-Item life-service-core-service/src/main/resources/shardingsphere.example.yaml life-service-core-service/src/main/resources/shardingsphere.yaml
```

在生成的 `shardingsphere.yaml` 中填写两处数据库用户名与密码。该文件被 Git 忽略；不要强制提交。

默认端口：MySQL 3306、Redis 6379、Kafka 9092；Redis/Kafka 连接见核心模块 `application.yml`。先启动上述中间件，再启动服务。

### 3. 后端

在项目根目录执行：

```powershell
mvn -pl life-service-core-service -am package -DskipTests
java -Xms256m -Xmx1536m -jar life-service-core-service/target/life-service-core-service-0.0.1-SNAPSHOT.jar --mybatis-plus.configuration.log-impl=org.apache.ibatis.logging.nologging.NoLoggingImpl
```

后端默认地址：`http://127.0.0.1:8085`。`-DskipTests` 只表示跳过单元测试，不代表功能验证通过。

### 4. 前端

另开终端：

```powershell
cd life-service-vue3
npm ci
npm run dev -- --host 127.0.0.1
```

访问终端输出的地址，默认 `http://127.0.0.1:5173`。前端 `/api` 代理到 8085。

新库没有默认密码账号。使用“验证码登录”创建测试用户；当前验证码接口会直接返回验证码，仅用于本地演示。密码登录仅适用于已经设置密码的用户。

## 已知限制与安全边界

- 启动初始化会清理商户/秒杀相关缓存；不要在真实活动中直接重启使用。
- 高负载下 Kafka 积压、固定超时阈值和回滚 Lua 存在一致性风险，详见报告。
- 验证码明文返回、历史密码哈希方案及部分接口权限需要生产化改造。
- 未验证生产集群、多实例切换、故障恢复、长时间稳定性与公网安全。
- 不要将数据库、Redis、Kafka 或演示后端直接暴露公网。

## 许可

沿用 Apache License 2.0。fzl 为本仓库维护者及新增工作的整理者，原有版权和第三方声明保留；详见 [NOTICE](NOTICE)。
