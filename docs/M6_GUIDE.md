# M6 导读：部署和压测

**M6 解决一句话问题：简历里的延迟和吞吐数字，要有别人能复现的证据。**

> **现状：已经部署到 AWS 实测过，G2、G3 达标。** 200 RPS、缓存关时 p95 是 9.5 ms（目标 ≤45）；最高稳定吞吐缓存关 300 RPS、缓存开 1,200 RPS（4 倍）。报告在 [latency.md](../loadtest/reports/latency.md) 和 [throughput.md](../loadtest/reports/throughput.md)。

```
你的电脑 ── terraform ──→ AWS
                           ├─ 应用机 m6i.xlarge：Caddy(443) → API×4 → Postgres / Redis / Kafka
                           ├─ 压测机 c6i.xlarge：k6 ──HTTPS──→ 应用机
                           └─ S3（备份和压测结果）、SSM（密钥和登录）、预算告警
压测结果 ──→ scripts/loadreport.py ──→ 达标 / 不达标
```

先记住一个事实：**压测机按固定速率发请求，不管服务器跟不跟得上。** 如果等上一个回来再发下一个，服务器越慢，请求越少，延迟看起来反而不差。

## 1. 开发流程

### 搭建顺序

| 步骤 | 产物 | 解决什么问题 |
|------|------|--------------|
| 1. 压测脚本和判定脚本 | `loadtest/`、`scripts/loadreport.py` | 先定好什么叫“达标”，再去测 |
| 2. 生产配置 | `deploy/compose.prod.yaml`、`Caddyfile` | TLS、4 个 worker、内存上限、日志轮转 |
| 3. 基础设施 | `deploy/terraform/` | 一条命令建，一条命令拆 |
| 4. 实例上的脚本 | `deploy/aws/` | 部署、回滚、备份 |
| 5. 本机演练 | 另起一套 compose 环境 | 花钱之前先把脚本的错找出来 |
| 6. AWS 实测 | `loadtest/reports/` | 第一次没达标，优化后达标，见第 4 节 |

### 常用命令

```bash
terraform -chdir=deploy/terraform test    # 不需要账号，用假的 provider
make lambda                               # 打包通知函数（要发邮件时）
make loadreport                           # 从 loadtest/results 生成报告
```

真正部署的完整步骤在 [部署 runbook](runbooks/deploy.md)。

### 开发中踩过的坑

| 问题 | 处理 |
|------|------|
| 每改一次职位，API 就立刻清空所有人的缓存。M4 做的“30 秒合并一次”从来没生效 | 去掉 API 里的直接失效，职位改动只走流水线。**代价：职位改动最多 30 秒后才在匹配结果里生效** |
| 400 RPS 这一档延迟合格、没有错误，却丢了 40 个请求 | k6 只预分配了 100 个虚拟用户，临时加人时丢请求。改成按速率预分配（上限 500） |
| 压测机读密钥靠的是 AWS 托管策略“顺带”给的权限 | 在 IAM 里显式写明 |
| 写入流量改职位标题，跑完一轮数据就变了 | 只改 `url`：照样让缓存失效，但不影响排序 |

## 2. 代码

按“先定标准，再搭环境”的顺序读。

### ① 判定：[loadreport.py](../scripts/loadreport.py)（先读这个）

报告里的“达标”由代码决定，不由人决定：

- 跑 3 次取中位数，不够 3 次只写“Not judged”。
- 只要丢过请求，就不算数：那说明压测机没发出它该发的量。
- 吞吐取“从低到高连续合格”的最高一档。中间失败过，后面侥幸合格的不算。
- 最高一档也合格，会提示“还没测到极限”。

### ② 压测脚本：[loadtest/k6/](../loadtest/k6/)

| 文件 | 内容 |
|------|------|
| [lib.js](../loadtest/k6/lib.js) | 签 token、固定速率、记录缓存命中率 |
| [latency.js](../loadtest/k6/latency.js) | G2：200 RPS、缓存关、随机候选人、预热 2 分钟后测 10 分钟 |
| [throughput.js](../loadtest/k6/throughput.js) | G3：逐档加压。候选人按 Zipf 分布（少数人被查得多），同时每秒改一次职位 |

[run.sh](../loadtest/run.sh) 在压测机上启动它们；[seed_candidates.py](../scripts/seed_candidates.py) 造 5,000 个固定 ID 的候选人。

### ③ 生产配置：[compose.prod.yaml](../deploy/compose.prod.yaml)

它只写和开发环境**不一样**的部分，两个文件叠在一起用。对外只开 443；[Caddyfile](../deploy/caddy/Caddyfile) 把 `/metrics` 挡在外面。没有域名，所以证书是自签的。

多 worker 有个细节：每个进程各记各的指标，抓一次只会抓到其中一个。`PROMETHEUS_MULTIPROC_DIR` 让它们写到同一个目录，再加总。

### ④ 基础设施：[deploy/terraform/](../deploy/terraform/)

| 文件 | 内容 |
|------|------|
| [main.tf](../deploy/terraform/main.tf) | 两台机器、安全组、密钥、S3、预算 |
| [iam.tf](../deploy/terraform/iam.tf) | 每台机器能做什么，只给用得到的 |
| [lambda.tf](../deploy/terraform/lambda.tf) | 通知函数和 DynamoDB，只在填了邮箱时创建 |
| [user_data.sh.tftpl](../deploy/terraform/user_data.sh.tftpl) | 机器第一次开机装什么 |

省钱的三道保险：预算邮件、开机 8 小时自动停机、`terraform destroy`。

### ⑤ 实例上的脚本：[deploy/aws/](../deploy/aws/)

[deploy.sh](../deploy/aws/deploy.sh) 按 git 版本构建并启动，镜像 tag 就是 commit SHA；`--rollback` 回到已经构建过的旧镜像，不跑迁移。密钥从 SSM 读出来写到内存里的文件，不落盘。[backup.sh](../deploy/aws/backup.sh) 每天把数据库传到 S3。

为什么这样设计：[ADR 0007](adr/0007-deployment-and-load-testing.md)。

## 3. 测试

| 文件 | 测什么 |
|------|--------|
| [test_loadtest.py](../tests/unit/test_loadtest.py) | 造的数据每次一样、token 能被服务端接受、达标判定不放水 |
| [plan.tftest.hcl](../deploy/terraform/tests/plan.tftest.hcl) | 只开 443、强制 IMDSv2、自动停机、权限开关 |
| [test_match_cache.py](../tests/integration/test_match_cache.py) | 单改职位不清缓存；流水线处理后才更新 |

CI 里多了两项：生产 compose 配置检查、Terraform 测试。

## 4. AWS 实测和优化

同一套机器和数据（19,859 个职位、5,000 个候选人），正式数字都是三轮：

| | 优化前 | 优化后 |
|---|---|---|
| p95，200 RPS，缓存关 | 152 ms | 9.5 ms |
| 最高稳定吞吐，缓存关 | 175 RPS | 300 RPS |
| 最高稳定吞吐，缓存开 | 700 RPS | 1,200 RPS |

“稳定”指 p95 < 100 ms、错误 < 0.1%、没有一个请求被跳过。跳过是指服务器卡住时 k6 的虚拟用户全在等回复，到点的请求发不出去。

按做的顺序：

| 改了什么 | 看哪里 | 效果 |
|----------|--------|------|
| 缓存没命中时少算：职位详情留在进程里（按行版本核对），只把要返回的几条排完 | [retrieval.py](../app/matching/retrieval.py) 的 `JobCards`、[rerank.py](../app/matching/rerank.py) 的 `best_matches` | 一次计算的 CPU 4.21 → 2.25 ms |
| Redis 超时 50 → 500 ms | [config.py](../app/core/config.py)、[ADR 0009](adr/0009-serve-stale-while-refreshing.md) | 原来 1,000 RPS 就雪崩，改后通过 |
| 启动后 `gc.freeze()`、Caddy 长连接放大、搜索事件攒 50 ms 一起发 | [main.py](../app/main.py)、[Caddyfile](../deploy/caddy/Caddyfile)、[search.py](../app/events/search.py) | 摸底（单次）1,000 → 1,100 |
| 访问日志抽样、统计去重改成传一个数组 | [middleware.py](../app/core/middleware.py)、[analytics.py](../app/workers/analytics.py) | 摸底（单次）1,100 → 1,300；正式三轮停在 1,200 |

为什么超时太短会雪崩：服务一忙，事件循环来不及读 Redis 的回复，50 ms 一过就被当成 Redis 挂了。熔断打开后缓存全部失效，请求都去查数据库，连接池耗尽，越来越慢。

## 5. 已知问题

| 问题 | 影响 | 打算 |
|------|------|------|
| 1,200 RPS 就是这台机器的上限附近 | 1,300 时有请求被跳过 | 要更高就换大机器或多台 |
| Redis 熔断后请求全压到数据库 | 真的挂了时连接池可能耗尽 | 误判超时已修；限制同时回源的请求数还没做 |
| 生产环境访问日志只记 1% 的成功读请求 | 查某一次成功请求时可能没有日志 | 需要时设 `TA_ACCESS_LOG_SAMPLE=1` |
| 单台机器 | 机器坏了全停 | 作品项目可接受 |
| 机器能读账号里所有 SSM 参数 | SSM 托管策略带来的 | 账号里只放这一个项目 |

本机演练的数字每档只跑 30 秒，不能当结果引用。

## 之后的优化

| 改了什么 | 看哪里 | 效果（笔记本上） |
|----------|--------|------------------|
| 统计消费者整批入库 | [consuming.py](../app/workers/consuming.py) 的 `_process_many`、[analytics.py](../app/workers/analytics.py) | 积压不再拖慢吞吐 |
| 读缓存一次往返（Lua） | [matches.py](../app/cache/matches.py) 的 `_LOOKUP` | 命中一次的 CPU 1.81 → 0.90 ms（和上一项合计） |
| 职位变动后先返回旧结果 | [matches.py](../app/cache/matches.py)、[ADR 0009](adr/0009-serve-stale-while-refreshing.md) | 2,000 RPS 从垮掉变成撑住（单次测试）；代价是职位改动最晚 60 秒可见 |
| 排序看职级 | [seniority.py](../app/matching/seniority.py)、[ADR 0008](adr/0008-job-level-in-ranking.md) | 留出画像 NDCG@10 0.654 → 0.699 |

读 `seniority.py` 时按这个顺序：`candidate_level` 从档案读级别，`job_level` 从职位名读级别，
`seniority_gap` 算差几级；扣分发生在 [rerank.py](../app/matching/rerank.py) 的 `rerank`。

读“先返回旧结果”时，从 [matches.py](../app/cache/matches.py) 的 `get` 看起：版本号对得上是 `hit`；
对不上但结果不到 60 秒是 `stale`，先返回，同时 `_refresh` 在后台重算；更旧或没有才是 `miss`。

## 6. 动手验证

**1. 不用账号，检查 Terraform：**

```bash
terraform -chdir=deploy/terraform init -backend=false
```

```bash
terraform -chdir=deploy/terraform test
```

**2. 看生产配置合并后长什么样：**

```bash
POSTGRES_PASSWORD=x docker compose -f deploy/compose.yaml -f deploy/compose.prod.yaml --profile app config
```

**3. 本机跑一小段吞吐测试。** 先 `make stack` 起服务（数据库里要有职位），灌 500 个候选人，需要 `.env` 里的 `TA_JWT_SECRET`：

```bash
set -a; . ./.env; set +a; python3 scripts/seed_candidates.py --count 500
```

如果候选人已经灌过，会显示 `0 profiles written, 500 already there`，这是正常的。

再跑两档，每档 30 秒（这里用本机装的 k6，不经过 Docker）：

```bash
set -a; . ./.env; set +a; cd loadtest && mkdir -p data results && python3 ../scripts/seed_candidates.py --count 500 --ids-only > data/candidates.json && BASE_URL=http://localhost:8000 CANDIDATES=../data/candidates.json OUT=results/try.json WARMUP=10s HOLD=30s RATES=50,100 WRITES_PER_S=0 k6 run k6/throughput.js; cd ..
```

结果在 `loadtest/results/try.json`；文件名不符合报告脚本认的格式，不会混进报告。

## 下一步

M6 是最后一个性能里程碑。对照简历逐条核对时，数字以 `loadtest/reports/` 为准。不用的时候把实例停掉；不再需要就 `terraform destroy`（停机状态下磁盘仍在计费）。
