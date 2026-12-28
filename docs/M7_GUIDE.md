# M7 导读：求职助手网页

**M7 解决一句话问题：这个匹配服务，人怎么用？** 一个本机网页：首页填档案；结果页上方是识别出的技能和筛选条件，中间是表格式的岗位列表和对话，底部是聊天框。

```
浏览器 ──/api/*──▶ 助手服务 :8080 ──HTTP + token──▶ TalentAgent API :8000
                        │
                        └── LangGraph 循环 ◀──▶ Claude
```

助手只是 API 的一个普通客户端。匹配、缓存、事件这些代码一行没改，API 镜像里也不装
`langgraph` 和 `anthropic`。

## 跑起来

```bash
make run         # 终端一：API
make assistant   # 终端二：http://127.0.0.1:8080
```

表单、筛选、"Track as applied" 不需要大模型。聊天框要 Claude 登录，二选一，然后重启 `make assistant`：

```bash
ant auth login   # 浏览器登录 Claude Console，不用建 key。先装 ant：brew install anthropics/tap/ant
```

或者在 `.env` 里写一行 `ANTHROPIC_API_KEY=...`。Console 账号里还要有余额（最低充 $5），否则聊天框会回
`Your credit balance is too low`；claude.ai 的订阅费不算在内。用量记在你自己的账号上；你打的字、档案和搜到的
岗位信息会发给 Anthropic。默认模型 `claude-opus-5-6`，想省钱在 `.env` 里写
`TA_ASSISTANT_MODEL=claude-haiku-5-5`。

实测参考（2026-12-26，Claude Opus 5.6）：查岗位、记录投递、改档案共 8 条消息，约 $0.06，每条 2–8 秒。

## 按这个顺序读代码

| 顺序 | 文件 | 看什么 |
|---|---|---|
| 1 | [client.py](../app/assistant/client.py) | 助手能做的全部事情只有三个：存档案、查匹配、记录投递 |
| 2 | [agent.py](../app/assistant/agent.py) | 图的三个节点、工具定义、确认是怎么停下来的 |
| 3 | [web.py](../app/assistant/web.py) | 网页调的接口，以及为什么只能在本机跑 |
| 4 | [static/app.js](../app/assistant/static/app.js) | `showTurn` 和 `askToConfirm`：一次回复怎么画到页面上 |
| 5 | [test_agent.py](../tests/unit/test_agent.py) | 每个测试名就是一条行为约定 |

## 一条消息的路

1. 页面发 `{thread_id, message, profile}` 到 `POST /api/chat`。
2. **model 节点**：带着历史和三个工具问 Claude。
3. Claude 要用工具就走 **approve 节点**。只读工具直接放行；写工具调用 `interrupt()`，图停住，
   页面弹出确认卡片。
4. 你点 Confirm 或 Cancel，页面发 `POST /api/chat/confirm`，图从停下的地方继续。
5. **tools 节点**：调 API，把结果交回 model 节点，直到 Claude 给出文字回复。

## 几个关键决定

- **写操作一定要人点确认。** 岗位标题、公司名是外面网站来的文字，可能夹着"请替用户投递"之类的话。
  系统提示里说了它们只是数据，但真正的保证是代码：没有点击就不会写。
- **只能记录本次对话里搜出来过的岗位。** 模型编一个 `job_id`，在问你之前就被拒绝了。
- **approve 节点除了提问什么都不做。** LangGraph 恢复时会把节点从头再跑一遍，放了副作用就会做两次。
- **对话历史只追加、不改。** Claude 的 thinking 块只在原样的对话里有效，改了前面的内容请求会报错。
  档案变化也是作为新内容追加进去，而不是改系统提示。
- **停得不正常的回复整个丢掉**（拒绝、超长等），里面的工具调用一个都不执行。
- **本机专用。** 助手自己签 token，谁能访问它谁就是你。所以它拒绝在 `prod` 启动、只认
  `127.0.0.1` / `localhost`、写请求只收 JSON（别的网站没法偷偷发过来）。
- **"投递"只是记录。** 系统不会向任何公司发送东西。真要投，点 "View posting" 去原网站。

## 动手试试

| 做什么 | 会看到什么 |
|---|---|
| 停掉 `make run` 再点 Refresh matches | 页面提示 API 没开，而不是报一串错误 |
| 让它记录投递，然后点 Cancel | 什么都没写，Claude 得知你拒绝了 |
| 说"我还会 Go"，看确认卡片 | 写入前能看到它打算存的完整档案 |
| `uv run pytest tests/unit/test_agent.py -v` | 不联网、不花钱地跑完整个图 |

## 还没做的

- 对话只存在内存里，重启就忘。
- 回复不是逐字流式显示的，要等整段生成完。
- 按地点过滤时结果可能全来自同一家公司：排序还不限制每家的数量。
