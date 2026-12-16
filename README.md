# High-concurrency Life Service Platform

面向本地生活场景的高并发后端学习与性能验证项目，覆盖商户查询、用户登录、优惠券秒杀、异步订单与社交互动。

维护者：**fzl**。本仓库基于 HMDP Plus 二次开发，保留上游架构与模块，在此基础上完成登录问题修复、缓存对照开关、压测脚本和实验分析。不是从零独立实现，也不是已验证的生产级平台。来源与版权见 [NOTICE](NOTICE) 和 [LICENSE](LICENSE)。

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

本仓库不把 Redis Stream / Consumer Group 描述为当前压测使用的消息链路；也不把未单独验证的功能与优化收益当成实测结论。

## 本仓库新增与整理

- 修复密码登录与前端业务失败提示，清理预填凭据和浏览器 Token 日志。
- 增加 `benchmark.cache.local.enabled` 对照参数，默认开启本地缓存。
- 提供认证、商户缓存、多级缓存、缓存保护、秒杀及路由测试脚本。
- 记录 2026-12-09 本机实验结果与失败案例，明确指标口径。
- 分离私有配置与公开模板，提供不含原始用户数据的初始化 SQL。

## 压测结果摘要

环境：i5-11400H（6 核 12 线程）、约 16 GB 内存、Windows、MySQL 8.0.30、Redis 5.0.14.1、Kafka 3.9.2。客户端与后端同机，后端单实例。

**以下为历史实验观测，不是容量承诺。线程数是配置上限，不代表全程维持的并发请求数；短时测试包含升压过程，QPS 不应视为系统极限。**

| 实验 | 负载与样本 | 结果 |
| --- | --- | --- |
| 身份上下文校验 | 500 Token，最多 200 工作线程，2 万请求 × 3 轮 | 汇总记录中 6 万请求无业务错误/身份不匹配；各轮 QPS 中位数 1634.66，P95 中位数 154.37 ms |
| 商户冷热路径 | 每轮各 100 次冷/热单线程请求，3 轮 | 各轮平均延迟降幅的中位数 82.57%；冷路径并非纯数据库基线 |
| 优惠券多级缓存 | 20 张热点券，每组 2 万请求 × 3 轮 | Avg 中位数 11.47 → 10.42 ms（下降 9.15%）；P95 中位数 27.55 → 25.54 ms |
| 秒杀基础档 | 1000 用户竞争 500 库存，最多 100 工作线程 | 1 次预检 + 999 次并发阶段请求；受理 500，物理库核验 500 单、无重复、库存为 0 |
| 订单 ID 路由 | 10 万历史订单及路由记录，每轮 1 万请求，3 轮 | 返回 ID 断言错误为 0；QPS 中位数 692.82，P95 中位数 146.68 ms；不是完整订单查询 |

没有实测证据支持“180 ms 降至 25 ms”。更高负载秒杀实验出现连接资源错误和补偿缺陷，不能作为成功案例。

详细记录、每轮数据和局限见 [压测报告](docs/benchmark-2026-12-09.md)，执行说明见 [benchmark](benchmark/README.md)。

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
