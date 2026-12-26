# M4 导读：事件管道

**M4 让"发生了什么"可靠地传出去**：投递了职位、改了画像、职位下架了，这些事件要进统计、发通知、让缓存失效。难点只有一句话：**任何一个进程在任何一行代码上被杀掉，事件都不能丢，也不能算两遍**。

```
改数据 ──┐ 同一个数据库事务
         └→ outbox 表 ─→ relay ─→ Kafka ─┬→ analytics      → analytics_daily（每个事件计一次）
                                          ├→ notification   → Lambda → 邮件
                                          └→ invalidator    → Redis 版本号 +1

读匹配结果 ─→ search 事件（内存队列，直接发 Kafka，丢了也行）
处理不了的消息 ─→ 死信队列（DLQ）─→ 修好后用脚本重发
```

先记住两个事实，后面的代码都是围着它们写的：

1. **写数据库和发 Kafka 是两个系统，没法一起成功或一起失败。** 所以先把事件写进数据库（outbox），和业务数据同一个事务，再由另一个进程搬到 Kafka。
2. **消息一定会重复投递。** 进程做完事、还没来得及说"做完了"就死掉，Kafka 会再发一次。所以每个消费者都必须"做两次等于做一次"。

## 1. 开发流程

### 搭建顺序

| 步骤 | 产物 | 解决什么问题 |
|------|------|--------------|
| 1. 事件长什么样 | `schemas.py`、`schema.v1.json` | 只放 ID，不放简历内容；以后只做兼容修改 |
| 2. 写进 outbox | `outbox.py`，接到 API、导入、同步 | 数据改了就一定有事件，回滚了就一定没有 |
| 3. 搬到 Kafka | `relay.py` | broker 确认收到后才标记"已发" |
| 4. 消费 | `consuming.py`、`analytics.py` 等 | 先干活后提交 offset，重试，死信 |
| 5. 通知 | `notification.py`、`lambdas/notify` | 邮件没法放进事务，两层去重 |
| 6. 故障注入 | `faults.py`、`tests/chaos/` | 在指定的行上杀进程，再数数 |

### 常用命令

```bash
make up           # 现在还会启动 Kafka（localhost:9094）
make run          # API
make workers      # 另开终端：relay 和三个消费者，一个进程跑完
make check        # 提交前
make chaos ROUNDS=1 EVENTS=2000   # 跑一轮故障矩阵（只打印结果，不改报告）
```

装了定时同步的话，运行一次 `make schedule-on`，让安装的副本也写 outbox。

### 开发中踩过的坑

| 问题 | 处理 |
|------|------|
| 测试里判断"消费者追上了"总是立刻成立 | aiokafka 的 `consumer.topics()` 不更新它自己的元数据，分区列表是空的。改用 admin 接口查分区（DLQ 重放也依赖它） |
| 读死信队列读到 0 条 | 读取端默认从最新位置开始，抢在了 `seek` 前面。直接设 `auto_offset_reset="earliest"` |
| 一批消息都在重试时，可能超过 Kafka 的 5 分钟 poll 上限 | consumer 会被踢出组，这批永远提交不了。现在一批最多处理 10 秒就先提交（读代码时发现的，不是测试发现的） |
| relay 遇到一行解析不了的数据会卡住后面所有事件 | 不再解析，按存进去的原样发 |
| Kafka 不可用时，“最老事件等了多久”这个指标停止更新 | 测量原来写在发送成功之后。现在单独一个任务测（准备做告警时发现的） |
| M3 打的 Redis 错误日志缺错误类型 | 日志字段白名单里没有 `error`，补上了 |

## 2. 代码

按一个事件走过的顺序读。

### ① 事件：[schemas.py](../app/events/schemas.py)

信封字段：`event_id`（去重靠它）、`event_type`、`schema_version`、`occurred_at`（统计按这个时间算日期，不按处理时间）、`trace_id`、`payload`。

8 种类型分到 4 个 topic。同一个 key（同一个职位、同一个候选人）进同一个分区。

### ② 写入：[outbox.py](../app/events/outbox.py)

只有一个函数，关键在调用的地方：**和业务写入用同一个 `connection`**。

```python
async with engine.begin() as connection:
    ...写业务数据...
    await outbox.add(connection, [event])   # 一起提交，或一起回滚
```

看 [applications.py](../app/api/applications.py)：重试的请求返回原来那条投递，不会产生第二个事件。

### ③ 搬运：[relay.py](../app/events/relay.py)

`publish_batch()` 一个事务里做完：抢锁 → 取 100 条未发的 → 发 Kafka → 全部确认 → 标记已发。

- 发完还没标记就崩了：下次会重发，消费者认得出来。
- 为什么不记"上次发到 id=500"：id 小的事务可能后提交，会被永远跳过。
- 同一时间只有一个 relay 干活（Postgres advisory lock），这样同一个 key 的顺序不乱。

### ④ 消费循环：[consuming.py](../app/workers/consuming.py)（M4 的核心，先读这个文件）

```
取一批 → 逐条处理（analytics 是整批一个事务） → 处理完的才提交 offset
          ├ 读不懂          → 直接进死信
          ├ 出错            → 重试 5 次（间隔翻倍），还不行进死信
          └ 数据库连不上    → 不进死信，退回去等它恢复
```

最后一条很重要：数据库挂 10 分钟，不能把所有正常消息都扔进死信队列。

### ⑤ 三个消费者

**[analytics.py](../app/workers/analytics.py)**：在同一个事务里先往 `processed_events` 插事件 ID，插进去了的才计数。重复消息插不进去，什么也不做。这就是"零重复计数"的全部原理。M6 起一次处理一整批：每次搜索都是一个事件，逐条开事务太贵。整批失败时退回逐条处理，坏的那条单独进死信。

**[notification.py](../app/workers/notification.py)**：`pending` → 调 Lambda → `sent`。调完还没写 `sent` 就崩了，会再调一次；[Lambda](../lambdas/notify/handler.py) 自己用 DynamoDB 记着发过的 `event_id`，不会发第二封。

**[invalidator.py](../app/workers/invalidator.py)**：给 M3 兜底。API 提交后、版本号 +1 之前崩了，事件还在，由它来加。职位变化最多每 30 秒加一次；**没加成功之前不提交 offset**，所以最后一批变化不会漏。

### ⑥ 通知函数：[handler.py](../lambdas/notify/handler.py)

注意两点：

- Lambda 里的代码抛异常时，调用方收到的仍是 HTTP 200，要看 `FunctionError` 字段（[notifier.py](../app/workers/notifier.py)）。
- **邮件做不到"恰好一次"**：SES 收下了、去重记录还没写完时崩溃，会重发一封。

候选人数据里没有邮箱，邮件发到配置的一个固定收件箱。

### ⑦ 故障注入：[faults.py](../app/events/faults.py)、[harness.py](../tests/chaos/harness.py)

代码里在关键的行上放了 `fault("名字")`。设环境变量 `FAULT_POINT=名字:第几次`，走到那一行时进程直接退出（和 `kill -9` 一样）。生产环境下无效。

| | 在哪里杀 | 靠什么保证正确 |
|---|---------|----------------|
| C1 | 收到消息、还没处理 | 没提交 offset，会重发 |
| C2 | 数据库提交前 | 事务回滚，重发 |
| C3 | 数据库提交后、offset 提交前 | 重发，`processed_events` 拦住 |
| C4 | relay 发完、还没标记 | 重发，同上 |
| C5 | Lambda 返回后、还没写 `sent` | Lambda 自己去重 |
| C6 | 三个消费者里杀掉一个 | 分区交给别人，同上 |

## 3. 测试（M4 新增 44 个，全部 302 个）

| 文件 | 数量 | 需要 | 测什么 |
|------|------|------|--------|
| [unit/test_events.py](../tests/unit/test_events.py) | 12 | — | 事件格式的兼容性、路由、故障点 |
| [unit/test_notify.py](../tests/unit/test_notify.py) | 6 | —（moto 假 AWS） | 真实的 Lambda 函数：重复只发一次 |
| [integration/test_outbox.py](../tests/integration/test_outbox.py) | 5 | Postgres、Redis | 每种写入都有事件，且同生共死 |
| [integration/test_pipeline.py](../tests/integration/test_pipeline.py) | 15 | 加 Kafka | 计数、死信、数据库宕机、重放、缓存失效、积压时长 |
| [chaos/test_fault_matrix.py](../tests/chaos/test_fault_matrix.py) | 6 | 加 Kafka | C1–C6，每个场景杀真实进程 |

测试里的 [fake_lambda.py](../tests/fake_lambda.py) 值得看：它在本机开一个 HTTP 端口冒充 AWS Lambda，里面跑的是真实的函数代码，DynamoDB 和 SES 由 moto 模拟。所以被杀掉的消费者进程用的是和线上一样的 boto3 调用。

完整矩阵（每轮 10,000 个事件 × 20 轮）的结果见 [G4 报告](../loadtest/reports/m4-chaos.md)。

和 M3 一样，我故意改坏过代码来确认测试有用：去掉去重账本、提前提交 offset、relay 不等确认、Lambda 不去重、提前提交职位事件、把数据库宕机当坏消息、事件另开事务写、两个 relay 同时发、忽略 `FunctionError`、漏掉窗口末尾的那次 +1，对应的测试都会失败。

## 4. 已知问题

| 问题 | 影响 | 处理方向 |
|------|------|----------|
| 只有一个 broker、一份副本 | broker 磁盘坏了，已标记"已发"的事件就没了 | 生产环境用 MSK 多副本 |
| Lambda、DynamoDB、SES 只用假的测过 | 权限、超时、SES 沙箱这些没验证 | M6 部署 |
| relay 没开时 outbox 一直攒着 | 不丢，但表会变大 | M5 告警"最老事件 > 60 秒" |
| consumer lag、死信数量还没有告警和看板 | 出问题只能看日志 | M5 |
| search 事件可能丢 | 搜索次数偏少 | 有意的取舍 |
| 重发失败的一批后，同一个 key 的事件顺序可能颠倒 | 现在的三个消费者都不在乎顺序 | 加新消费者时要记得 |

取舍见 [ADR 0005](adr/0005-event-pipeline.md)。

## 5. 动手验证（5 分钟）

先 `make up`，再开两个终端：`make run` 和 `make workers`。

**1. 建画像，看匹配（产生 search 事件）：**

```bash
export TOKEN=$(make -s token SUB=alice) ID=11111111-2222-4333-8444-555555555555
```

```bash
curl -s -X PUT localhost:8000/v1/candidates/$ID/profile -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"profile_text":"Backend engineer. Java, Go, PostgreSQL, Kafka."}'
```

```bash
curl -s "localhost:8000/v1/candidates/$ID/matches?limit=1" -H "Authorization: Bearer $TOKEN"
```

**2. 投递上一步返回的职位**（把 `123` 换成它的 `job_id`）。`make workers` 的终端会打出一条 `notification (not sent ...)`：

```bash
curl -s -X POST localhost:8000/v1/applications -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: demo-1' -H 'Content-Type: application/json' -d "{\"candidate_id\":\"$ID\",\"job_id\":123}"
```

**3. 看统计：**

```bash
docker compose -f deploy/compose.yaml exec postgres psql -U talent -d talent -c 'select * from analytics_daily order by day desc, event_type limit 10'
```

**4. 让 Kafka 停住，再投递或改画像**：请求照常成功。恢复后 workers 会自己追上。

```bash
docker compose -f deploy/compose.yaml pause kafka
```

```bash
docker compose -f deploy/compose.yaml unpause kafka
```

**5. 删掉试验数据**（统计里的计数会留下）：

```bash
curl -s -X DELETE localhost:8000/v1/candidates/$ID -H "Authorization: Bearer $TOKEN" -w '%{http_code}\n'
```

## 下一步：M5

看板、告警、安全扫描和 runbook：让"事件积压了""死信来了"不用翻日志就能知道。读法见 [M5 导读](M5_GUIDE.md)。
