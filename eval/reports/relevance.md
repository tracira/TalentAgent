# 相关性评测（G1）

由 `scripts/evaluate.py report` 生成，不要手改。

## 结论

G1（test 集 NDCG@10 高于 FTS baseline，bootstrap 95% CI 不跨 0）：**未达成**：V2 vector + skill rerank 相对 FTS 的置信区间没有整体高于 0。

纯向量（V1）相对 FTS 的区间没有跨 0，但线上配置是按 dev 选的 V2。看过 test 之后改用 V1 再宣布达标，等于用 test 挑系统，所以结论仍按 V2 记。

线上默认用的是 **V2 vector + skill rerank**（alpha = 0.97），按 dev 的 NDCG@10 选。

## 结果

### test（30 份画像，G1 看这张表）

| system | NDCG@10 | MRR | P@10 | Recall@50 |
|---|---|---|---|---|
| V0 keyword (FTS) | 0.473 | 0.602 | 0.373 | 0.680 |
| V1 vector | 0.566 | 0.827 | 0.450 | 0.817 |
| V2 vector + skill rerank | 0.556 | 0.781 | 0.443 | 0.848 |
| V2b vector + skill RRF | 0.495 | 0.695 | 0.430 | 0.854 |

| NDCG@10 之差（test） | 均值 | 95% CI | CI 跨 0？ |
|---|---|---|---|
| V2 vector + skill rerank − V0 keyword (FTS) | +0.083 | [-0.012, +0.180] | 是 |
| V1 vector − V0 keyword (FTS) | +0.093 | [+0.002, +0.186] | 否 |
| V2 vector + skill rerank − V1 vector | -0.010 | [-0.029, +0.008] | 是 |
| V2b vector + skill RRF − V1 vector | -0.072 | [-0.141, -0.012] | 否 |

按画像看：赢 19 份，输 10 份，平 1 份（差 0.02 以内算平）。差值的标准差 0.28。

输得最多的几份（只作说明，没有据此改任何参数）：p60 program_management -0.40、p28 product_design -0.40、p36 sales_development -0.30、p44 marketing_comms -0.30、p18 security -0.19。

如果真实差距就是 +0.083，要有 80% 的把握让区间不跨 0，大约需要 87 份 test 画像。

### dev（30 份画像，用来选参数，数字偏乐观）

| system | NDCG@10 | MRR | P@10 | Recall@50 |
|---|---|---|---|---|
| V0 keyword (FTS) | 0.525 | 0.753 | 0.543 | 0.688 |
| V1 vector | 0.671 | 0.925 | 0.660 | 0.772 |
| V2 vector + skill rerank | 0.678 | 0.950 | 0.670 | 0.792 |
| V2b vector + skill RRF | 0.604 | 0.756 | 0.647 | 0.782 |

## 怎么测的

- 职位：2837 个在招职位的快照（6 家公司，sha256 `fdbb3294f1ba92ac`），只存在本机 `data/eval/`。
- 画像：60 份合成画像（`eval/profiles.jsonl`），dev / test 各 30。没有真实个人简历。
- 同一公司同一职位名的多地招聘只算一条（所有系统一样处理）。
- Pooling：各系统结果合并后打乱顺序再打分，打分时看不到是哪个系统返回的。test 是各系统 top-20 的并集。
- 评分标准：`eval/rubric.md`。共 2000 条 dev 评分、1279 条 test 评分（`eval/judgments/`）。
- 参数（`eval/config.json`）只在 dev 上选：查询指令 有、技能行 无、alpha = 0.97（消融里的 V2 用 0.97）、FTS 用 `query=profile,norm=1,ts_rank`。FTS 和向量系统一样在 dev 上挑了最好的写法。
- 置信区间：按画像做配对 bootstrap，10000 次，种子固定。
- 相关 = 评分 ≥ 2（MRR、P@10、Recall@50）。NDCG 的增益是 2^分 − 1。

## 人工抽检

还没做。运行 `uv run python -I scripts/evaluate.py spotcheck`，在 `data/eval/spotcheck.csv` 里填 `your_grade`，再运行 `... agreement` 和 `... report`。

## 局限

- 评分者是 LLM（Claude），排序代码也是在 Claude 协助下写的；盲打分只能减少、不能消除这种偏差。
- 打分时只看职位名、公司和年限要求，没有读职位全文。
- 画像是合成的，写法比真实简历整齐。
- 语料只有 6 家科技公司，结论不能推广到 20K 规模的混合职位。
- Recall@50 是下界：top-20 之外的结果没打分，按不相关算。
- FTS baseline 是 Postgres `ts_rank`，没有 IDF；BM25 会是更强的关键词基线，没有比。
- 这批 test 已经看过结果（ANN 的 `ef_search` 从 100 改到 200 后还重跑过一次，依据是召回率，结论没变）。以后改了检索或排序，要用一批新的、事先冻结的画像来验证；在这批 test 上反复调到显著不算数。
