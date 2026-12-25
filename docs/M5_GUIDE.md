# M5 导读：可观测与加固

**M5 解决一句话问题：出事了，不翻日志也能知道。** 外加一道门：带已知漏洞或密钥的东西发不出去。

```
API、relay、三个消费者 ──/metrics──┐
Kafka ──→ kafka-exporter ──────────┼─→ Prometheus ──→ 6 条告警 ──→ runbook
                                    │        │
                                    │        └────→ Grafana 3 张看板
                                    │
CI：测试 + 覆盖率 + 告警规则测试 + pip-audit + Trivy（密钥、镜像）
```

先记住一个事实：**进程挂了，它的指标也跟着消失**。“错误率 > 1%”这种告警在 API 整个没了的时候一声不吭，所以要单独有一条“抓不到了”。

## 1. 开发流程

### 搭建顺序

| 步骤 | 产物 | 解决什么问题 |
|------|------|--------------|
| 1. 告警规则和它的测试 | `alerts.yml`、`alerts_test.yml` | 不用等 10 分钟就能知道规则会不会响 |
| 2. 看板 | `deploy/grafana/` | 看板是文件，跟代码一起评审 |
| 3. 接进 compose | `deploy/compose.yaml` | `make stack` 一条命令全起来 |
| 4. 扫描和加固 | `ci.yml`、`Makefile` | 漏洞、密钥、容器权限 |
| 5. runbook | `docs/runbooks/` | 告警响了下一步做什么 |
| 6. 实地演练 | `scripts/drill.py` | 真的弄坏，看告警真的响 |

### 常用命令

```bash
make stack        # 全部服务；Grafana 在 localhost:3000，Prometheus 在 localhost:9090
make alerts-test  # 改了告警规则之后
make drill        # 另起一套环境，逐个弄坏（约半小时）
make audit        # 依赖有没有已知漏洞
make scan         # 镜像漏洞 + 仓库里有没有密钥
```

`make drill` 用自己的 compose 项目、端口和数据卷，不会碰你正在用的数据。

### 开发中踩过的坑

| 问题 | 处理 |
|------|------|
| Kafka 停掉时，“最老事件等了多久”不再更新，积压告警永远不响 | 测量原来写在发送成功之后。改成单独一个任务（算作 M4 的修复） |
| 每个进程都导出这个指标（值是 0），relay 挂了时看板显示“积压 0 秒” | 告警和看板只看 `job="relay"` |
| 数据库冻住（不回应）时，请求一直挂着 | 超时原来只设在服务端，服务端停了它就没用。客户端加了 `command_timeout`，比服务端多 2 秒。修之前 30 个并发请求里 10 个 90 秒没返回，修之后 5 秒内全部返回 503 |
| 看板上“使用中的连接数”掉到负数 | 连接重连失败时 SQLAlchemy 只报“归还”不报“借出”。现在只给借出过的连接做减法 |
| 覆盖率报告说投递接口只跑到 53% | SQLAlchemy 用 greenlet 切换，coverage 要配 `concurrency = ["greenlet", "thread"]`，配完是 97% |

## 2. 代码

按“从指标到人”的顺序读。

### ① 指标：[metrics.py](../app/core/metrics.py)

大部分是 M2 和 M4 埋好的。注意标签只用固定取值（路由模板、状态码），不放用户 ID，否则时间序列会无限增长。

### ② 抓取：[prometheus.yml](../deploy/prometheus/prometheus.yml)

每个进程一个 `job`，这样“谁挂了”直接写在标签里。用的是固定地址：如果用 DNS 发现，容器停了目标会直接消失，`TargetDown` 反而不会响。

### ③ 告警：[alerts.yml](../deploy/prometheus/alerts.yml)（M5 的核心，先读这个文件）

| 告警 | 条件 | 为什么这样写 |
|------|------|--------------|
| `MatchLatencyHigh` | p95 > 100 ms 持续 5 分钟 | 只看匹配接口；写接口要算向量，本来就慢 |
| `ErrorRateHigh` | 5xx > 1% 持续 5 分钟 | 健康检查不算进去 |
| `OutboxBacklog` | 最老事件 > 60 秒 | 看“等了多久”，不看“有多少条” |
| `ConsumerLagGrowing` | 积压持续增长 10 分钟 | 批量导入的积压会自己消化，不该叫人 |
| `DeadLetters` | 死信 topic 有新消息 | 直接读 topic，进程重启也不会漏 |
| `TargetDown` | 进程抓不到 1 分钟 | 上面那个事实 |

`for:` 是“条件要持续多久才算数”，用来过滤抖动。

[alerts_test.yml](../deploy/prometheus/alerts_test.yml) 喂假的时间序列，断言某一时刻哪些告警在响。每条告警有一个“该响”的用例，容易误报的几条还有“不该响”的用例。

### ④ 看板：[deploy/grafana/](../deploy/grafana/)

`provisioning/` 告诉 Grafana 数据源和看板目录，`dashboards/` 是三个 JSON。Grafana 只读、不能登录，只监听本机。

### ⑤ compose：[compose.yaml](../deploy/compose.yaml)

新增 `prometheus`、`grafana`、`kafka-exporter`。应用容器多了 `x-locked-down`：文件系统只读、去掉所有 Linux capability、禁止提权。

### ⑥ 门禁：[ci.yml](../.github/workflows/ci.yml)、[Makefile](../Makefile)

- `pip-audit`：锁文件里的依赖有没有已知漏洞。
- Trivy：仓库里有没有密钥；镜像里有没有**能修的**高危漏洞（修不了的不拦，否则永远过不了）。
- 扫描器按 digest 固定版本，只给它镜像的副本，不给 Docker socket。
- 覆盖率下限 80%，只算处理请求和事件的目录。
- [nightly.yml](../.github/workflows/nightly.yml)：每晚跑完整的故障矩阵。

### ⑦ 演练：[drill.py](../scripts/drill.py)

起一套独立环境，按顺序：发一条读不懂的消息、停掉消费者、给 API 只留 0.05 个 CPU、暂停 Postgres、暂停 Kafka。每一步等告警响，修好，记时间。

### ⑧ runbook：[docs/runbooks/](runbooks/README.md)

每条告警一篇：是什么意思、看哪里、怎么修、怎么确认好了。另有 Redis 宕机、Kafka 宕机、回滚、备份恢复。回滚那篇有个陷阱值得看：回到旧镜像时不能跑它的迁移步骤。

## 3. 测试

| 东西 | 数量 | 测什么 |
|------|------|--------|
| [unit/test_observability.py](../tests/unit/test_observability.py) | 33 | 看板和告警里用到的指标真的存在；每条告警有 runbook、有测试；连接数指标不会变负 |
| [alerts_test.yml](../deploy/prometheus/alerts_test.yml) | 9 个场景 | 告警什么时候响、什么时候不响 |
| [test_dependencies.py](../tests/integration/test_dependencies.py) | +1 | 数据库不回应时，查询会超时而不是挂住 |
| `make drill` | 6 条告警 | 在真环境里真的响 |

pytest 一共 336 个。我故意改坏过告警规则 8 次（阈值、持续时间、过滤条件），规则测试都失败了。

### 演练结果

`make drill` 实测（[报告](../loadtest/reports/m5-alerts.md)，整套服务在一台笔记本的 Docker 里）：

| 弄坏了什么 | 响了哪条 | 多久响 | 修好后多久消 |
|---|---|---|---|
| 发一条读不懂的消息 | `DeadLetters` | 15 秒 | 没等（约 5 分钟后自己消） |
| 停掉 analytics | `TargetDown` | 80 秒 | 没等 |
| 停着的同时继续发事件 | `ConsumerLagGrowing` | 约 10 分钟 | 30 秒 |
| API 只给 0.05 个 CPU | `MatchLatencyHigh` | 5.5 分钟 | 约 2 分钟 |
| 暂停 Postgres | `ErrorRateHigh` | 约 7 分钟 | 约 2 分钟 |
| 暂停 Kafka，同时改职位 | `OutboxBacklog` | 110 秒 | 25 秒 |

演练是在上表两个修复（超时、连接数指标）之前跑的；告警规则没变，冻住数据库的场景修完后单独又测过。

备份恢复和回滚也在同一套环境里按 runbook 走过一遍。回滚那个陷阱是真的：旧镜像带着迁移步骤启动，会报 `Can't locate revision`。

## 4. 已知问题

| 问题 | 影响 | 处理方向 |
|------|------|----------|
| 告警只显示，不发送 | 没人看页面就没人知道 | 接 Alertmanager，定好发给谁 |
| `ConsumerLagGrowing` 要约 12 分钟才响；积压停在高位不涨时不响 | 反应慢 | 进程挂了由 `TargetDown` 兜底 |
| 从没提交过 offset 的新消费者组看不到积压 | 第一次部署时的盲区 | 同上 |
| Grafana 匿名可看、Prometheus 无认证 | 只能监听本机 | M6 部署时不对公网开放 |
| 回滚和备份恢复只在本机演练过 | 线上步骤可能不同 | M6 |
| 没有链路追踪 | 跨进程排查靠 `request_id`/`trace_id` 搜日志 | 以后再说 |

取舍见 [ADR 0006](adr/0006-observability-and-hardening.md)。

## 5. 动手验证（5 分钟）

**1. 起全部服务：**

```bash
make stack
```

打开 <http://localhost:3000>（看板）和 <http://localhost:9090/alerts>（告警）。

**2. 停掉一个进程，约 1 分钟后 `TargetDown` 变红：**

```bash
docker compose -f deploy/compose.yaml --env-file .env --profile app stop relay
```

**3. 趁 relay 停着改点数据，事件会攒在数据库里。** 再启动它，告警消失，事件自动发出：

```bash
docker compose -f deploy/compose.yaml --env-file .env --profile app start relay
```

**4. 不弄坏任何东西，只测告警规则：**

```bash
make alerts-test
```

## 下一步：M6

部署到 AWS（Terraform、EC2、Lambda）和压测，把简历里的延迟和吞吐数字做实。读法见 [M6 导读](M6_GUIDE.md)。
