# M0 导读：开发流程与代码

**M0 只打地基**：服务能启动、能检查依赖、能测试、能打包。匹配、缓存、事件都还没做。

## 1. 开发流程

### 搭建顺序

| 步骤 | 产物 | 解决什么问题 |
|------|------|--------------|
| 1. 独立 git 仓库 | `.gitignore` | 不把 `Downloads/` 里的其他文件带进来 |
| 2. 锁定依赖 | `pyproject.toml`、`uv.lock` | 每台机器装到同样的版本 |
| 3. 配置和日志 | `app/core/` | 后面所有模块都要用 |
| 4. 连接与健康检查 | `app/db/`、`app/cache/`、`app/api/` | 先确认 Postgres 和 Redis 连得上 |
| 5. 数据库迁移 | `migrations/` | 表结构用代码管理，可回滚 |
| 6. 测试 | `tests/` | 改代码后知道有没有改坏 |
| 7. 容器化 | `deploy/`、`Dockerfile` | 环境一键起停 |
| 8. 自动化 | `Makefile`、`.github/workflows/` | 本地和 CI 做同样的检查 |

### 日常循环

```bash
make up      # 启动 Postgres、Redis，并执行迁移
make run     # 启动 API（改代码自动重载），Ctrl+C 退出
make check   # 提交前：lint + 类型检查 + 全部测试
make down    # 停容器，数据保留
```

`make check` 不包含 CI 里的“迁移回滚”和“镜像构建”两项。

### 开发中踩过的坑

| 问题 | 处理 |
|------|------|
| 本机已有 Postgres/Redis 占用 5432/6379 | 容器改用 5433/6380 |
| ruff 会改 Markdown 里的代码块 | `pyproject.toml` 里排除 `*.md` |
| mypy 认为 redis 的 `execute_command` 没有类型 | 改用 `redis.ping()`，依赖下限提到 8.0 |

## 2. 代码

建议按下面的顺序读。

### ① 启动：[app/main.py](../app/main.py)

```
create_app()
 ├─ 读配置 Settings()
 ├─ 配置日志
 ├─ lifespan：启动时建 engine 和 redis 客户端，退出时关闭
 ├─ 挂中间件 RequestContextMiddleware
 └─ 挂路由 health
```

- 用工厂函数而不是全局 `app`：测试可以传入自己的配置。
- 建客户端时**并不真正连接**，第一次使用才连。所以数据库挂了服务也能启动，由 `/readyz` 报告问题。

### ② 配置：[app/core/config.py](../app/core/config.py)

读取顺序：环境变量（`TA_` 前缀） > `.env` 文件 > 代码默认值。

`prod` 环境如果还在用本地默认数据库地址，启动直接报错。

### ③ 一个请求怎么走

```
请求
 → middleware.py   分配 request_id，开始计时
 → health.py       处理路由
 → middleware.py   响应头写入 x-request-id，打一条访问日志（生产环境里成功且快的 GET 只抽样记 1%，出错、写请求和超过 100 ms 的全记）
 → logging.py      输出成一行 JSON
```

- [middleware.py](../app/core/middleware.py)：客户端传来的 `x-request-id` 只有格式合法才沿用，防止往日志里注入内容。
- [logging.py](../app/core/logging.py)：`extra=` 里只有白名单字段会输出，避免以后把简历原文打进日志。

### ④ 健康检查：[app/api/health.py](../app/api/health.py)

`/livez` 只回答“进程活着吗”。`/readyz` 回答“能接流量吗”，它**并发**检查两个依赖，各自超时 1 秒。

| Postgres | Redis | HTTP | status |
|----------|-------|------|--------|
| 正常 | 正常 | 200 | `ok` |
| 正常 | 故障 | 200 | `degraded` |
| 故障 | 任意 | 503 | `unavailable` |

**为什么 Redis 挂了还算就绪？** 它只是缓存，以后读请求可以直接查数据库。如果因此返回 503，所有实例会一起被摘掉。

### ⑤ 连接设置

| 文件 | 设置 | 作用 |
|------|------|------|
| [db/session.py](../app/db/session.py) | 连接池 10，不允许超出 | 保护数据库 |
| | `statement_timeout` 500 ms | 慢查询不拖垮服务 |
| | `hide_parameters=True` | 异常信息里不带查询参数 |
| [cache/client.py](../app/cache/client.py) | 操作超时 500 ms，连接超时 250 ms | 缓存慢了就放弃 |

### ⑥ 迁移：[migrations/](../migrations/env.py)

目前只有一个：[0001](../migrations/versions/0001_enable_pgvector.py) 启用 pgvector 扩展。建表放在 M1。

`env.py` 单独建连接：迁移不受 500 ms 限制；等锁超过 2 秒就失败，避免阻塞线上请求。

## 3. 测试（11 个）

| 文件 | 数量 | 需要服务 | 测什么 |
|------|------|----------|--------|
| [unit/test_health.py](../tests/unit/test_health.py) | 6 | 否 | 三种就绪状态、request_id |
| [unit/test_core.py](../tests/unit/test_core.py) | 2 | 否 | 日志字段白名单、prod 配置保护 |
| [integration/test_dependencies.py](../tests/integration/test_dependencies.py) | 3 | 是 | 真实连接、Redis 不可达、pgvector 版本 ≥ 0.8 |

单元测试用 `monkeypatch` 把“ping 数据库”换成假函数，所以不需要任何服务。

## 4. 打包与 CI

- [compose.yaml](../deploy/compose.yaml)：端口只绑定 `127.0.0.1`。`make stack` 会连 API 一起放进容器（和 `make run` 都用 8000 端口，二选一）。Redis 的 `volatile-lru` 是为 M3 的缓存版本号准备的。
- [Dockerfile](../Dockerfile)：两阶段构建，最终镜像用非 root 用户运行。
- [ci.yml](../.github/workflows/ci.yml)：三个任务并行，`lint`（含单元测试）、`integration`（真实 Postgres/Redis）、`image`（构建镜像）。**还没在 GitHub 上跑过。**

## 5. 动手验证（5 分钟）

先 `make up`，一个终端跑 `make run`，另一个终端执行：

```bash
curl -i -H 'x-request-id: demo-123' localhost:8000/livez
```

看响应头，再到 `make run` 的终端找带 `demo-123` 的那行日志。

```bash
docker compose -f deploy/compose.yaml stop redis
```

```bash
curl -i localhost:8000/readyz
```

应该看到 200 和 `degraded`。恢复：

```bash
docker compose -f deploy/compose.yaml start redis
```

## 下一步：M1

建职位和候选人表，导入 2 万条职位，生成向量。
