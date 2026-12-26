# 留出画像上的结果

由 `scripts/evaluate.py holdout` 生成，不要手改。方案、对照和指标在打分前写在
[eval/holdout.md](../holdout.md) 里。

**主要结论：语义匹配加职级规则比同样加了规则的关键词搜索高 +0.128
（95% CI [+0.063, +0.194]），区间不跨 0。**
评分者是 LLM，未经人工复核前是暂定结果。

| system | NDCG@10 | MRR | P@10 |
|---|---|---|---|
| V0 keyword | 0.521 | 0.673 | 0.390 |
| V0s keyword + level rule | 0.572 | 0.736 | 0.423 |
| V2 semantic, as served before | 0.654 | 0.745 | 0.468 |
| V3 semantic + level rule | 0.699 | 0.763 | 0.493 |

| NDCG@10 之差 | 均值 | 95% CI | CI 跨 0？ |
|---|---|---|---|
| V3 semantic + level rule − V0s keyword + level rule | +0.128 | [+0.063, +0.194] | 否 |
| V3 semantic + level rule − V0 keyword | +0.178 | [+0.113, +0.248] | 否 |
| V3 semantic + level rule − V2 semantic, as served before | +0.046 | [+0.014, +0.080] | 否 |
| V2 semantic, as served before − V0 keyword | +0.132 | [+0.069, +0.198] | 否 |

## 主要对比按画像看

按画像看：赢 42 份，输 15 份，平 3 份（差 0.02 以内算平）。差值的标准差 0.26。

输得最多的几份（只作说明，没有据此改任何参数）：h49 legal -0.56、h56 trust_safety_policy -0.34、h12 ml_engineering -0.32、h17 security -0.30、h03 distributed_systems -0.23。

如果真实差距就是 +0.128，要有 80% 的把握让区间不跨 0，大约需要 34 份 test 画像。

## 局限

- 画像和评分都出自 LLM（Claude），职级规则也是它写的。画像是合成的，写法比真实简历整齐。
- 评分标准本身把职级差距算进分数（`eval/rubric.md`），职级规则针对的正是这一项；
  所以对照组也加了同一条规则。
- 只 pool 了四个系统各自的 top-10（共 1232 条评分），不报 Recall。
- 语料只有 6 家科技公司。关键词基线是 Postgres `ts_rank`，没有 IDF；没有和 BM25 比。
