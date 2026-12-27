# M3 导读：匹配结果缓存

**M3 给 `GET /matches` 加了一层 Redis 缓存**：同一个查询第二次来，直接返回上次的结果，不碰数据库。难点不在"存和取"，而在两件事：**改了东西之后不能读到旧结果**，以及 **Redis 挂了服务照常**。事件管道（outbox、Kafka）是 M4，还没做。

| 本机实测（约 2 万职位，单进程） | 未命中 | 命中 |
|---|---|---|
| 单个请求 p50 | 10.2 ms | 2.0 ms |
| 每秒最多处理 | 385 | 2256 |

```
读：GET matches
     → 从 Redis 取两个版本号（这个人的、全部职位的）
     → 用版本号拼出 key
         有值且是本人的 → 直接返回                      X-Cache: hit
         没有 → 查库、重排 → 存进 Redis → 返回          X-Cache: miss
         Redis 不可用 → 查库、重排 → 返回               X-Cache: bypass

写：改画像 / 改职位 → Postgres 提交 → 版本号 +1
     旧结果不用删：新版本号拼出新 key，旧 key 再也没人读，到期自己消失
```

> 上图是 M3 时的设计。后来职位版本号从 key 挪进了缓存值里，职位变动后会先返回旧结果
> （`X-Cache: stale`）再后台重算，见 [ADR 0009](adr/0009-serve-stale-while-refreshing.md)。
> 画像改动仍然换 key，下一次读就是新的。

## 1. 开发流程

### 搭建顺序

| 步骤 | 产物 | 解决什么问题 |
|------|------|--------------|
| 1. key 的格式 | `keys.py` | 先定"什么算同一个结果" |
| 2. 读写路径 | `matches.py` | 命中、未命中、失效 |
| 3. 防击穿 | `singleflight.py`、Redis 锁 | 同一个 key 同时来很多请求，只算一次 |
| 4. 降级 | `breaker.py` | Redis 卡住时，不让每个请求都白等 |
| 5. 接到接口和脚本上 | `candidates.py`、`jobs.py`、`sync_jobs.py` | 每个写入口都要 +1 版本号 |
| 6. 测试 | `redis_proxy.py`、`test_match_cache.py` | 能随时"拔掉" Redis，能卡住一个读请求 |
| 7. 测量 | `bench.py cache` | 命中到底省多少 |

### 常用命令

```bash
make up          # compose 里的 Redis 参数改过了，这一步会重建它
make run
make check       # 提交前
```

`.env` 里 `TA_CACHE_ENABLED=false` 可以关掉缓存。

### 开发中踩过的坑

| 问题 | 处理 |
|------|------|
| Redis 断开时改了画像，版本号没加上，恢复后读到断开前的旧结果 | 记下没加成功的版本号，下次读缓存前先补上 |
| `tests/unit/` 和 `tests/integration/` 里有两个同名文件，pytest 收集失败 | 改名 `test_match_cache.py` |
| pytest 的 `monkeypatch` 撤销时把 `app.state.engine` 删掉了 | 手动保存再恢复 |

## 2. 代码

按一个读请求走过的顺序读。

### ① key：[keys.py](../app/cache/keys.py)

```
ta:ver:corpus                      职位变了就 +1
ta:ver:cand:<候选人>               画像改了或删了就 +1
ta:match:v1:<排序版本>:<候选人>:<画像版本>:<职位版本>:<查询参数>
```

"排序版本"是模型、词表、`alpha` 等配置的哈希。换了配置，旧结果自动作废。

### ② 读写：[matches.py](../app/cache/matches.py)（M3 的核心，先读这个文件）

`get()` 是入口，`_fill()` 处理未命中，`_bump()` 让旧结果失效。

**最重要的一条规则：先读版本号，再查库。** 看这个时间线：

```
读请求 A：读版本号(=1) ─ 查库(旧数据) ─────────────────── 存到 key(版本1)
写请求 B：                      提交新数据 ─ 版本号变 2
读请求 C：                                      读版本号(=2) → 版本2 的 key 是空的 → 查库(新数据)
```

A 存下的旧结果挂在版本 1 上，以后没人会读。如果反过来"查完库再读版本号"，A 会把旧数据存到版本 2 下面。

**每个缓存值开头记着主人是谁**。别人拿着同一个候选人 id 来，缓存不理他，走数据库得到 404。

**版本号没加成功**（Redis 当时连不上）会记在 `_pending` 里，下次读缓存前先补。

### ③ 只算一次：[singleflight.py](../app/cache/singleflight.py)

缓存刚过期时可能同时来几十个请求。

- 同一个进程内：第一个请求建一个 task，后面的一起等它。
- 多个进程之间：抢一个 Redis 锁（`SET NX PX`）。没抢到的最多等 200 ms，还没结果就自己算。

single flight 的 key 里带着用户身份，别人不会搭上你的车。

### ④ 降级：[breaker.py](../app/cache/breaker.py)

Redis 调用超时是 500 ms，不重试（原来是 50 ms：高负载时事件循环忙不过来，正常的回复也被判超时，见 ADR 0009）。连续失败 5 次后"熔断"：直接跳过 Redis，每 5 秒放一个请求去试一下，成功了就恢复。

本机实测：Redis 卡住时，前 5 个请求约 70 ms，之后约 15 ms。

### ⑤ 接在哪里

| 位置 | 做什么 |
|------|--------|
| [candidates.py](../app/api/candidates.py) `get_matches` | 原来的查库逻辑挪进 `_rank`，外面包一层缓存 |
| 同上，`PUT`、`DELETE` | 提交后把这个人的版本号 +1 |
| [jobs.py](../app/api/jobs.py) `POST`、`PATCH` | 提交后把职位版本号 +1 |
| [sync_jobs.py](../scripts/sync_jobs.py)、[ingest.py](../scripts/ingest.py) | 跑完把职位版本号 +1 |

投递（`POST /applications`）不影响匹配结果，所以不动版本号。

### ⑥ 配置与观察

- [config.py](../app/core/config.py)：`cache_enabled`、`cache_ttl_s`（默认 300 秒，实际 ±10%）、`cache_prefix`。
- [compose.yaml](../deploy/compose.yaml)：内存上限 512 MB；`volatile-lru` 只淘汰带过期时间的结果，不淘汰版本号；不写盘。
- 响应头 `X-Cache`；指标 `cache_requests_total{result="hit|stale|miss|error"}`。

## 3. 测试（M3 新增 30 个，全部 258 个）

| 文件 | 数量 | 需要 | 测什么 |
|------|------|------|--------|
| [unit/test_cache.py](../tests/unit/test_cache.py) | 5 | — | key、熔断器、single flight |
| [integration/test_match_cache.py](../tests/integration/test_match_cache.py) | 25 | Postgres、Redis | 见下 |

集成测试里有两个工具值得看：

- [redis_proxy.py](../tests/redis_proxy.py)：应用和 Redis 之间的 TCP 代理，可以切成"断开"或"卡死"。不用真的停掉 Redis，CI 里也能跑。
- `Gate`：让第一个读请求查完库后停住，测试这时插入一次写入，再放它走。竞态就从"偶尔出现"变成"每次必现"。

改画像、关职位、加职位、删画像这四种写入，各测三种情况：正常、读写重叠、写的时候 Redis 不在。

我故意改坏过代码来确认测试有用：颠倒读版本号的顺序、去掉补版本号、去掉主人检查、去掉 single flight、漏掉某个写入口的 +1，对应的测试都会失败。

## 4. 已知问题

| 问题 | 影响 | 处理方向 |
|------|------|----------|
| 进程在 Redis 恢复前退出，没补上的版本号就丢了 | 最多约 5 分钟读到旧结果 | M4 的 outbox |
| 任何职位变化都让所有人的缓存失效 | 职位写得频繁时命中率会很低 | M4 合并，最多每 30 秒一次 |
| 直接改数据库不会失效缓存 | 同上，最多 5 分钟 | 不要手改；或等 TTL |
| 定时同步跑的是安装副本 | 同步后缓存不立即失效 | 运行一次 `make schedule-on` |
| 吞吐的 4 倍目标（G3）没有实测 | 只能说"命中率 ≥ 90% 时推算可达" | M6 用独立压测机和真实访问分布 |

数字的来源和局限见[缓存基准](../loadtest/reports/m3-cache.md)，取舍见 [ADR 0004](adr/0004-versioned-match-cache.md)。

## 5. 动手验证（5 分钟）

先 `make up`，再开一个终端 `make run`。

**1. 建一个试验画像：**

```bash
export TOKEN=$(make -s token SUB=alice) ID=11111111-2222-4333-8444-555555555555
```

```bash
curl -s -X PUT localhost:8000/v1/candidates/$ID/profile -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"profile_text":"Backend engineer. Java, Go, PostgreSQL, Kafka."}'
```

**2. 读两次**，第一次 `miss`，第二次 `hit`：

```bash
curl -s -D - -o /dev/null localhost:8000/v1/candidates/$ID/matches -H "Authorization: Bearer $TOKEN" | grep -i x-cache
```

**3. 改画像再读**，应该是 `miss`：

```bash
curl -s -X PUT localhost:8000/v1/candidates/$ID/profile -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"profile_text":"Product designer. Figma, user research."}'
```

**4. 让 Redis 卡住再读**，应该是 `bypass`，仍然有结果：

```bash
docker compose -f deploy/compose.yaml pause redis
```

```bash
curl -s -D - -o /dev/null localhost:8000/v1/candidates/$ID/matches -H "Authorization: Bearer $TOKEN" | grep -iE 'HTTP|x-cache'
```

```bash
docker compose -f deploy/compose.yaml unpause redis
```

**5. 删掉试验数据：**

```bash
curl -s -X DELETE localhost:8000/v1/candidates/$ID -H "Authorization: Bearer $TOKEN" -w '%{http_code}\n'
```

## 下一步：M4

用 outbox 和 Kafka 把投递、职位变化等事件发出去，顺带补上缓存失效的兜底。读法见 [M4 导读](M4_GUIDE.md)。
