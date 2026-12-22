# M1 导读：数据层与每日同步

**M1 让职位数据进库**：建表、清洗导入、抽技能、生成向量，另外加了每天自动同步招聘网站。匹配接口还没做（M2），现在用 SQL 看结果。

```
Kaggle CSV ─────────→ sources.py + select.py ─┐
                                              ├→ clean.py → pipeline.py → Postgres jobs 表
Greenhouse / Lever ─→ ats.py ─────────────────┘              ├ skills.py   抽技能
                                                             └ encoder.py  生成 384 维向量

sync.py      招聘网站这条线：导入后，关掉已下架的职位
launchd    → daily_sync.py → sync_jobs.py（默认每天 10:00）
```

## 1. 开发流程

### 搭建顺序

| 步骤 | 产物 | 解决什么问题 |
|------|------|--------------|
| 1. 建表 | 迁移 0002、0003 | 核心表和事件表一次定下来 |
| 2. 固定模型 | `app/embeddings/`、`make model` | 任何机器算出同样的向量 |
| 3. 技能词表 | `app/matching/` | 给 M2 的重排提供可解释的特征 |
| 4. 清洗与导入 | `app/ingest/`、`make ingest` | 脏数据能处理，重复跑不出错 |
| 5. 接招聘网站 | 迁移 0004、`make sync` | Kaggle 是 2023–2024 年的快照，需要当前职位 |
| 6. 定时任务 | `make schedule-on` | 每天自动跑 |

### 常用命令

```bash
make up           # 启动 Postgres、Redis，执行迁移
make model        # 下载向量模型（约 134 MB，只需一次，校验 sha256）
make sync-check   # 试跑：抓取并清洗，不碰数据库和模型
make sync         # 正式同步
make check        # 提交前：lint + 类型检查 + 全部测试
```

导入 Kaggle 数据另外需要先手动下载 `data/kaggle-linkedin/postings.csv`（要登录，先看许可），再跑 `make ingest-check` 和 `make ingest`。

### 开发中踩过的坑

| 问题 | 处理 |
|------|------|
| `tokenizers` 1.x 的 API 和 0.x 不同 | 先 `compile()`，截断和补齐在每次调用时传入 |
| “Go”“R”“Excel” 在普通句子里也会命中 | 要求出现在类似技能列表的上下文里 |
| 状态约束的测试因为别的原因（唯一键重复）“通过”了 | 改用不同的 id，并断言报错里有约束名 |
| Greenhouse 的内容整体多转义了一层，八成职位的描述残留 `&nbsp;` 等实体 | 在 `parse_greenhouse` 里先解掉外层；`make sync-check` 现在也查实体 |
| Lever 的 `descriptionPlain` 不含任职要求 | 把 `lists` 和结尾段一起拼进描述 |
| Lever 的 spotify 板块返回 200 和空列表 | 加批量关闭保护，见 ⑦ |
| asyncpg 一次只能执行一条语句 | 迁移里每条 SQL 单独 `op.execute` |
| 后台任务读 `~/Downloads` 报 `Operation not permitted` | 复制一份到项目外再调度，见 ⑧ |

## 2. 代码

按数据流动的顺序读。

### ① 表：[0002](../migrations/versions/0002_core_tables.py)、[0003](../migrations/versions/0003_event_tables.py)、[0004](../migrations/versions/0004_job_sources.py)、[models.py](../app/db/models.py)

先看懂 `jobs` 表就够了：

| 列 | 用途 |
|----|------|
| `external_id` | 唯一键，如 `greenhouse:stripe:123` |
| `source` | 如 `greenhouse:stripe`，同步时按它决定关哪些 |
| `embedding` | 384 维向量，HNSW 索引（cosine） |
| `search` | 数据库自动生成的全文检索列，GIN 索引 |
| `skill_ids` | 抽出的技能 id |
| `content_hash`、`model_version`、`skills_version` | 判断要不要重算 |
| `status`、`closed_at` | 是否下架，什么时候被同步关闭 |

候选人、投递、outbox 等表已经建好，还没有代码写它们。

### ② 清洗：[clean.py](../app/ingest/clean.py)

输入 `RawJob`，输出 `CleanJob` 或拒收原因：`missing_field`、`too_short`（描述不足 150 字符）、`not_english`。

- 只删常见的 HTML 标签，所以 `salary <$50k` 这类文字保得住。
- 链接只收 `http(s)://`，因为候选人以后可能点它。
- `content_hash` 不含链接：只换链接不会触发重算。

### ③ 两个数据来源

**Kaggle**：[sources.py](../app/ingest/sources.py) 读 CSV 并先检查表头；[select.py](../app/ingest/select.py) 读两遍文件，去重后抽 2 万条。内存占用小，同一个 seed 永远抽到同一批。

**招聘网站**：[ats.py](../app/ingest/ats.py)，抓哪些公司写在 [job_sources.toml](../config/job_sources.toml)。最重要的一条规则：**响应看起来不像职位列表就报错，绝不当成空列表**，否则同步会把那家公司的职位全关掉。外部输入一律设限：最多试 4 次、响应上限 64 MB、不跟随重定向。

### ④ 技能抽取：[skills.py](../app/matching/skills.py)、[skills.tsv](../app/matching/skills.tsv)

- 311 个技能，id 永久不变，新技能只往后追加。
- Aho-Corasick 扫一遍文本匹配所有词，再查单词边界和上下文；重叠时最长的赢，`C++` 不会算成 `C`。
- tsv 里的标记：`cs` 区分大小写，`ctx` 要求出现在列表上下文。
- `Skills: Python, Go, R` 抽出 3 个；`We go to market in spring.` 一个也没有。

### ⑤ 向量：[spec.py](../app/embeddings/spec.py)、[text.py](../app/embeddings/text.py)、[encoder.py](../app/embeddings/encoder.py)

- 模型是 `bge-small-en-v1.5`，固定 revision 和 sha256。
- 喂给模型的文本：标题 + `Skills: …` + 描述。模型只读前 512 个 token，所以把任职要求那一段挪到描述最前面。
- 取 CLS 向量做 L2 归一化。
- `Encoder` 是接口，测试用 [FakeEncoder](../tests/fakes.py)，不需要模型。

### ⑥ 入库：[pipeline.py](../app/ingest/pipeline.py)（M1 的核心）

```
每批 128 条，按 external_id 查已有的行
 → 内容、模型版本、词表版本都没变：跳过
 → 否则：抽技能 → 算向量 → upsert（一批一个事务）
```

- **幂等**：同样的数据再跑一遍，一个向量都不算，一行职位都不写。
- **可续跑**：每批单独提交，中断后重跑接着来。
- upsert 不改 `status`，关掉的职位不会因为重新导入而复活。
- 改了词表或模型，下次运行会全部重算（2 万条在笔记本上约 14 分钟）。

### ⑦ 每日同步：[sync.py](../app/ingest/sync.py)、[sync_jobs.py](../scripts/sync_jobs.py)

每个来源依次：抓取 → 清洗 → 入库 → 对账（`reconcile`）。

| 情况 | 结果 |
|------|------|
| 库里是 open，今天的列表里没有（或没通过清洗） | 关闭，记 `closed_at` |
| 之前被同步关闭，现在又出现 | 重新打开，内容没变就不重算 |
| 别的方式关闭的（`closed_at` 为空） | 保持关闭 |
| open 不少于 10 条，却要关掉一半以上 | 一条都不关，报 `close_refused`；确认属实再加 `--allow-mass-close` |
| 某个来源抓取失败 | 它的数据不动，其他来源照常，退出码 1 |

### ⑧ 定时任务：[schedule.py](../scripts/schedule.py)、[daily_sync.py](../scripts/daily_sync.py)

macOS 不让后台任务读 `~/Downloads`，所以 `make schedule-on` 把项目复制到 `~/Library/Application Support/TalentAgent`，让 launchd 跑那份副本。**改了代码或 `job_sources.toml` 后要重新执行它。**

任务做的事：Docker 没开就启动 → 启动 Postgres → 同步 → Postgres 原本没开就停掉。失败时弹 macOS 通知，日志在 `~/Library/Logs/TalentAgent-sync.log`。

## 3. 测试（M1 新增 158 个，全部 169 个）

| 文件 | 数量 | 需要 | 测什么 |
|------|------|------|--------|
| [unit/test_clean.py](../tests/unit/test_clean.py) | 21 | — | 清洗、拒收、链接、哈希 |
| [unit/test_select.py](../tests/unit/test_select.py) | 7 | — | 去重、可复现的抽样 |
| [unit/test_skills.py](../tests/unit/test_skills.py) | 34 | — | 该命中的命中，不该命中的不命中 |
| [unit/test_text.py](../tests/unit/test_text.py) | 5 | — | embedding 文本的拼法 |
| [unit/test_ats.py](../tests/unit/test_ats.py) | 50 | — | 解析、重试、分页、坏响应（离线） |
| [unit/test_schedule.py](../tests/unit/test_schedule.py) | 10 | — | 定时任务（用假的 docker 命令） |
| [integration/test_schema.py](../tests/integration/test_schema.py) | 4 | Postgres | 表和 `models.py` 一致、索引、约束 |
| [integration/test_ingest.py](../tests/integration/test_ingest.py) | 8 | Postgres | 幂等、续跑、版本变化、HNSW |
| [integration/test_sync.py](../tests/integration/test_sync.py) | 14 | Postgres | 关闭、重开、保护规则 |
| [integration/test_model.py](../tests/integration/test_model.py) | 5 | 模型、Postgres | 真实向量是否合理 |

集成测试[每次新建一个临时数据库](../tests/integration/conftest.py)，不碰你的数据。

## 4. 已知问题

按 2026-12-22 开发库里的 2,837 条在招职位统计。

| 问题 | 影响 | 处理方向 |
|------|------|----------|
| **公司套话被当成技能**：Anthropic 几乎每条都有 Logistics（小节标题）和 Recruiting（招聘套话），Databricks 每条都有 Compliance（多数来自小节标题） | M2 按技能重合打分会被带偏 | M2 前去掉套话段落，或给某公司几乎每条都有的技能降权 |
| 同一职位按地点存了多份 | 搜索结果出现重复 | M2 排序时合并 |
| 真实的 Kaggle 文件还没导入过 | 2 万条的流程只用生成的替身数据验证过 | 下载后 `make ingest` |
| 词表对非技术职位覆盖薄 | 这类职位主要靠向量相似度 | M2 评测后决定是否扩充 |
| CI 没在 GitHub 上跑过；Docker 镜像不含模型 | 部署前要补 | M2 起处理 |

## 5. 动手验证（5 分钟）

先 `make up`（没下载过模型再 `make model`）。

**1. 试跑一家公司**，看 `fetched`、`kept`、`rejected`：

```bash
make sync-check ONLY=greenhouse:figma
```

**2. 验证幂等**：下面这条连跑两次，第二次应该全是 `unchanged`，`embedded` 为 0。

```bash
make sync ONLY=greenhouse:figma
```

**3. 试技能规则**，第一行输出 3 个技能，第二行是空列表：

```bash
uv run python -c "from app.matching.skills import Vocabulary; v = Vocabulary.load(); print(v.names(v.extract('Skills: Python, Go, R'))); print(v.names(v.extract('We go to market in spring.')))"
```

**4. 进数据库看**：

```bash
docker compose -f deploy/compose.yaml exec postgres psql -U talent -d talent
```

先找一个职位 id：

```sql
SELECT id, title, company FROM jobs WHERE title ILIKE '%data engineer%' ORDER BY id LIMIT 5;
```

把它填进第一行，查向量最接近的 5 条（这就是 M2 召回的基础）：

```sql
\set id 512
SELECT title, company,
       round((1 - (embedding <=> (SELECT embedding FROM jobs WHERE id = :id)))::numeric, 3) AS similarity
FROM jobs WHERE id <> :id AND status = 'open'
ORDER BY embedding <=> (SELECT embedding FROM jobs WHERE id = :id)
LIMIT 5;
```

再试全文检索，多半会看到同名职位重复出现（地点不同）：

```sql
SELECT title, company, location FROM jobs
WHERE search @@ websearch_to_tsquery('english', 'kubernetes golang') AND status = 'open'
ORDER BY title LIMIT 8;
```

输入 `\q` 退出。

## 下一步：M2

全文检索基线、向量召回、重排、鉴权和评测集。M1 的取舍见 [ADR 0001](adr/0001-m1-data-layer.md) 和 [ADR 0002](adr/0002-daily-job-sync.md)。
