# M2 导读：匹配 API 与相关性评测

**M2 让人能用上 M1 的数据**：存画像、返回匹配职位、投递、发职位，加鉴权；另外做了一套评测，回答"语义匹配到底比关键词搜索好多少"。做完 M2 时，缓存（M3）和 Kafka（M4）都还没有。

**结果先说**：目标 G1（test 集上明显好于关键词搜索）**没有达成**。分数高一些（0.556 对 0.473），但差距在统计上分不清是不是运气，见 ⑨。

> 后续（2026-12-25）：排序开始看职级后，G1 在 60 份新画像上达成，见 [ADR 0008](adr/0008-job-level-in-ranking.md)。下文是 M2 当时的状态。

```
请求 → middleware（请求 id、日志、指标、兜底错误）
     → security.py（验 token，得到 sub）
     → api/*.py
         PUT profile:  skills.py 抽技能 → encoder.py 算向量 → candidates 表
         GET matches:  读画像 → retrieval.py 召回 100 条（HNSW）
                       → rerank.py 重排、合并同名职位 → 返回前 N 条
```

## 1. 开发流程

### 搭建顺序

| 步骤 | 产物 | 解决什么问题 |
|------|------|--------------|
| 1. 排序公式 | `rerank.py`（纯函数） | 不连数据库就能测 |
| 2. 召回 | `retrieval.py`、`stats.py` | 向量召回，加一个关键词基线用来比 |
| 3. 鉴权与错误 | `security.py`、`problems.py`、`metrics.py` | 接口出现之前先定好规矩 |
| 4. 接口 | `app/api/`、`repositories.py` | 六个接口 |
| 5. 评测 | `scripts/evaluate.py`、`eval/` | 在 dev 上选参数，在 test 上只下结论 |
| 6. 压测 | `scripts/bench.py`、`loadtest/reports/` | 延迟、召回率、HNSW 值不值 |

### 常用命令

```bash
make up && make model      # M1 的前置
make sync                  # 库里要有职位
make run                   # 第一次会往 .env 写一个随机密钥，API 在 :8000
make token SUB=alice       # 本地 token；管理员加 ADMIN=1
make check                 # 提交前
```

### 开发中踩过的坑

| 问题 | 处理 |
|------|------|
| `alpha` 在 0.5–0.9 时，重排比不重排还差 | 相似度在 top-100 里的波动只有技能重合度的约 1/5，改用 0.97 |
| `ef_search=100` 在 2 万条上只找回 93% 的最近邻 | 改为 200 |
| 同一职位在不同城市占掉前十的好几位 | 按（公司，职位名）合并 |
| 测试用的假向量是噪声，`alpha` 调高后排序全乱 | API 测试里单独设 `match_alpha=0.5` |
| 校验错误默认会把输入原样返回（里面是简历） | 只返回位置和原因 |
| SQLAlchemy 的 `Row` 是变长泛型，mypy 报错 | `type AnyRow = Row[*tuple[Any, ...]]` |

## 2. 代码

按一个请求走过的顺序读。

### ① 启动：[main.py](../app/main.py)、[config.py](../app/core/config.py)

`create_app` 装配一切。没有 `TA_JWT_SECRET`（至少 32 个字符）直接启动失败。模型、数据库连接池在 `lifespan` 里建。测试用 `encoder=FakeEncoder()` 替换模型。

匹配相关的参数都在 `config.py`：`match_alpha`、`match_recall_size`、`hnsw_ef_search`。

### ② 每个请求都经过：[middleware.py](../app/core/middleware.py)、[problems.py](../app/core/problems.py)

- 分配请求 id，记一行日志和一个耗时指标。指标标签用路由模板（`/v1/candidates/{candidate_id}/matches`），不用实际路径，否则每个 id 一条时间序列。
- 错误统一是 `application/problem+json`。
- 数据库忙或连不上 → 503 加 `Retry-After`；别的意外 → 500。

### ③ 鉴权：[security.py](../app/core/security.py)

HS256 JWT。`sub` 是用户，`role: admin` 只用来发职位。算法写死在服务端，不读 token 里声明的。失败一律 401，不说原因。

### ④ 画像：[candidates.py](../app/api/candidates.py)

```
PUT /v1/candidates/{id}/profile
 → 内容哈希、模型、词表都没变：直接返回 changed=false
 → 否则在线程池里抽技能、算向量（此时不占数据库连接）
 → upsert，新建 201，更新 200
```

"这个 id 是不是你的"写在 upsert 的 `WHERE` 里（[repositories.py](../app/db/repositories.py)），两个人抢同一个 id 不会都成功。别人的 id 一律 404，和不存在一样。

### ⑤ 召回：[retrieval.py](../app/matching/retrieval.py)

- `recall`：按 cosine 距离取最近的 100 条在招职位。`ORDER BY` 必须是裸的距离升序，索引才用得上。
- `iterative_scan`：带 `remote`、`location` 过滤时，被过滤掉的不够数就继续往下扫。
- `keyword_search`：全文检索基线。接口不用它，只给评测做对照。

### ⑥ 重排：[rerank.py](../app/matching/rerank.py)（M2 的核心，先读这个文件）

```
overlap = 你会的、且职位要的技能的 idf 和 / 职位要的全部技能的 idf 和
score   = 0.97 × similarity + 0.03 × overlap      （任一方没有技能时只用 similarity）
```

- idf 让罕见技能更值钱，在 [stats.py](../app/matching/stats.py) 里缓存 5 分钟。
- 同分按 `job_id` 排，结果可复现。
- `collapse_roles` 把同公司同名职位合成一条，其余地点放进 `other_locations`。
- 返回 `matched_skills` 和 `missing_skills`，说明为什么排在这里。
- `rrf_rerank` 是评测里的对照方案，效果更差，没有上线。

### ⑦ 写职位：[jobs.py](../app/api/jobs.py)

管理员用。清洗和向量化复用导入流水线（`build_job_records`）。`manual:` 开头的职位同步不会碰；手动关闭的职位 `closed_at` 留空，同步不会把它重新打开。

### ⑧ 投递：[applications.py](../app/api/applications.py)

必须带 `Idempotency-Key`。同一个 key 重试返回原来那条（200），不会投两次；key 换了职位返回 422；重复投同一职位或职位已关返回 409。并发靠数据库唯一约束兜住。

### ⑨ 评测：[evaluate.py](../scripts/evaluate.py)、[eval/](../eval/)

```
snapshot → load          冻结一份职位快照，单独的库 talent_eval
pool dev → grade         各方案结果合并、打乱，看不到来源地打 0–3 分
tune                     在 dev 上选 alpha、查询写法、FTS 写法，写 eval/config.json
pool test → grade        参数冻结后才做
report                   eval/reports/relevance.md
```

三个指标里主看 **NDCG@10**：好职位排得越靠前分越高，1.0 是理想顺序。

| test 集（30 份画像） | NDCG@10 |
|---|---|
| 关键词（FTS） | 0.473 |
| 纯向量 | 0.566 |
| 向量 + 技能重排（线上） | 0.556 |

线上减关键词是 +0.083，95% 置信区间 [-0.012, +0.180]：包含 0，所以**不能说一定更好**。要分清这么大的差距，大约需要 87 份 test 画像。

[evaluation/](../app/evaluation/) 里是指标、bootstrap 和数据读写；完整结果和局限见[评测报告](../eval/reports/relevance.md)。

**还差一步需要你做**：分数全是 LLM 打的，要人工抽检 100 条。

抽检表已经生成在 `data/eval/spotcheck.csv`（丢了可以运行 `uv run python -I scripts/evaluate.py spotcheck` 重新生成）。打开它，按 [rubric.md](../eval/rubric.md) 填 `your_grade` 列（先别看 `eval/judgments/`），然后：

```bash
uv run python -I scripts/evaluate.py agreement && uv run python -I scripts/evaluate.py report
```

### ⑩ 压测：[bench.py](../scripts/bench.py)

本机、单 worker、约 2 万职位、无缓存：200 RPS 时 p95 约 10 ms（预算 45 ms）。这不是正式的 G2 测试。细节见[基准报告](../loadtest/reports/m2-local.md)。

## 3. 测试（M2 新增 59 个，全部 228 个）

| 文件 | 数量 | 需要 | 测什么 |
|------|------|------|--------|
| [unit/test_rerank.py](../tests/unit/test_rerank.py) | 10 | — | 公式、平局、合并同名职位 |
| [unit/test_security.py](../tests/unit/test_security.py) | 14 | — | 过期、错签名、缺字段的 token |
| [unit/test_evaluation.py](../tests/unit/test_evaluation.py) | 5 | — | 指标，应用默认值和评测选定值一致 |
| [integration/test_api.py](../tests/integration/test_api.py) | 28 | Postgres、Redis | 鉴权、归属、幂等与并发、过滤、503、HNSW |
| [unit/test_text.py](../tests/unit/test_text.py) | +1 | — | 查询文本的拼法 |
| [integration/test_relevance_gate.py](../tests/integration/test_relevance_gate.py) | 1 | 模型 | dev NDCG@10 下降超过 0.02 就失败 |

## 4. 已知问题

| 问题 | 影响 | 处理方向 |
|------|------|----------|
| **G1 当时没达成** | 之后排序加了职级规则，在 60 份新画像上达成（[ADR 0008](adr/0008-job-level-in-ranking.md)），评分仍是 LLM 给的 | — |
| 评分没有人工抽检 | 所有相关性数字都是暂定的 | 见 ⑨ |
| 非工程类画像（品牌设计、机房项目管理、公关、SDR）常输给关键词搜索 | 这类用户体验差 | 同上 |
| 公司套话仍被当成技能（M1 遗留） | 重排权重只能给得很小 | 去掉套话段落 |
| 没有请求体大小限制 | 大请求会占内存 | M6 的 Caddy 上设；同时不要转发 `/metrics` |
| Docker 镜像只在 CI 里构建过，没有启动过 | 不确定容器能否正常运行 | 部署前 `make stack` 跑一遍 |

## 5. 动手验证（5 分钟）

先 `make up`、`make model`、`make sync`，再开一个终端 `make run`。

**1. 存画像**（返回里能看到抽出的技能）：

```bash
export TOKEN=$(make -s token SUB=alice) ID=11111111-2222-4333-8444-555555555555
```

```bash
curl -s -X PUT localhost:8000/v1/candidates/$ID/profile -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"profile_text":"Backend engineer with 5 years building payment services in Java and Go on PostgreSQL and Kafka."}'
```

**2. 看匹配**，注意 `matched_skills`、`missing_skills`、`other_locations`：

```bash
curl -s "localhost:8000/v1/candidates/$ID/matches?limit=3" -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

**3. 换个用户读同一个画像**，应该是 404：

```bash
curl -s localhost:8000/v1/candidates/$ID/matches -H "Authorization: Bearer $(make -s token SUB=bob)"
```

**4. 删掉试验数据**：

```bash
curl -s -X DELETE localhost:8000/v1/candidates/$ID -H "Authorization: Bearer $TOKEN" -w '%{http_code}\n'
```

自动生成的接口文档在 `localhost:8000/docs`。

## 下一步：M3

给匹配结果加缓存，见 [M3 导读](M3_GUIDE.md)。M2 的取舍见 [ADR 0003](adr/0003-matching-api-and-evaluation.md)。
