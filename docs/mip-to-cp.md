# 用 MIPLIB 测试 MIP → CP 重构

这条实验入口要回答两个问题。同一个原始模型交给 MIP 和 CP-SAT 后表现如何？在同一个 CP-SAT 后端上，Agent 恢复出的结构能否缩短时间、改善可行解或收紧界？

| 组别 | 输入及求解器 | 用途 |
|---|---|---|
| A | 原始 `.mps[.gz]` → HiGHS | MIP 基线，直接读原始文件 |
| B | 逐行精确整数化 → `model.mzn + instance.dzn` → OR-Tools CP-SAT | CP 线性基线 |
| C | 同一份 DZN + 高层资料 → Agent 生成新 `model.mzn` → 同一 CP-SAT | 与 B 配对衡量建模本身的收益 |

## 1. 在远程机上跑通小例子

从仓库根目录执行。需要 Python 3.10+，带 OR-Tools CP-SAT 后端的 MiniZinc，以及运行 A 时需要的 Python 包 `highspy`。在离线服务器上可解包对应平台的 MiniZinc 完整发行包，再从事先准备的本地 wheel 安装 `highspy` 和依赖。用 `minizinc --solvers` 检查后端，实验会按本机注册的 CP-SAT ID 运行。测试使用 MiniZinc 2.11.0、OR-Tools 9.15 和 HiGHS 1.16.1。

```bash
export LLM4MOR_MINIZINC=/opt/minizinc/bin/minizinc
export MIPLIB_SOLCHECKER=/opt/miplib/checker/bin/solchecker
python -m mip_to_cp run example/mip_to_cp/choice.mps \
  --evidence example/mip_to_cp/problem.txt \
  --candidate example/mip_to_cp/optimality_only.json \
  --audit-limit 8 --seconds 20 --workers 1 --output runs/choice-opt

python -m mip_to_cp run example/mip_to_cp/choice.mps \
  --candidate example/mip_to_cp/feasible_set.json \
  --audit-limit 8 --seconds 20 --workers 1 --output runs/choice-full
```

三个承包商中恰选一个，A、B、C 的成本分别为 2.50、2.50、3.75。线性模型有三列二元变量。两个 CP 候选都用单个承包商下标作决策，并把结果还原为三列。两份 JSON 是随库发布的固定候选，运行它们不需要模型服务。

| 声明 | 可行的原始列向量数 | 原单位最优值 | 理由 |
|---|---:|---:|---|
| `feasible_set` | 3 | 2.50 | 选项下标与三个独热向量一一对应 |
| `optimality_only` | 2 | 2.50 | 删去选 B 的解，选 A 满足同一行且成本相同 |

在 `report.json` 中，`objective` 对 B/C 使用缩放单位，这个例子为 10。`original_objective` 是在原系数上重算的精确分数 `"5/2"`。求解状态、原解回验、等价声明、小域审计分别记录。求解器返回 `OPTIMAL` 只针对实际提交给它的模型。运行目录须为新目录。

`MIPLIB_SOLCHECKER` 可以省略。配置后，框架把恢复的**全部原始列**写成 MIPLIB 的 `.sol`，用官方 checker 读原始 MPS，要求整数性、行约束与目标值三项全部通过。没有配置时，仅执行框架内按原始分数系数的检查。测试工具包在 [MIPLIB Downloads](https://miplib.zib.de/download.html) 中提供。A 可以用 `--no-native` 显式关闭。

## 2. 用内部 LLM 运行优先级最高的实例

配置仓库已有的 OpenAI 兼容客户端。API 密钥通过 `LLM_API_KEY` 或 `OPENAI_API_KEY` 环境变量传入。对无鉴权的本地端点可留空。以下目录变量代表转移到远程机上的本地文件。

```bash
export LLM_BASE_URL="http://internal-model.example/v1"
export LLM_MODEL="your-internal-model"
DATA=/data/miplib2017
python -m mip_to_cp catalog "$DATA/MIPLIB2017_offline_index.zip" \
  --scope benchmark --limit 10

python -m mip_to_cp batch "$DATA/MIPLIB2017_offline_index.zip" "$DATA/collection" \
  --models-zip "$DATA/models.zip" --scope benchmark --limit 1 \
  --solu "$DATA/miplib2017-v38.solu" \
  --live --workers 1 --seconds 60 --repairs 1 --output runs/first-rich
```

`collection` 是解压后的实例目录，可含子目录。`models.zip` 可直接读取。`--solu` 是可选的赛后对照，可将离线索引包内 `official/miplib2017-v38.solu` 解出。`--live` 启动 C 组；省略它可以先跑 A/B。若服务采用 Responses API，用 `--wire-api responses`。可将 `--scope` 改为 `collection` 扩展到全库。批量程序按索引排名取前 N 个，每个缺失的 MPS 都会记为 `MISSING_INPUT`。

按随附离线索引，Benchmark 240 例中有 89 个纯整数实例，Collection 1,065 例中有 339 个。目录优先考虑有 AMPL 可读模型和匹配数据的实例，其次是其他可用的建模源码或模型模板，再次是问题描述或独立实例数据，最后是仅有矩阵的实例。目录表示可获得的资料。实际命中的本地资料可以在每次运行的 `evidence` 中核对，最终送入 LLM 的内容见保存的请求。索引可直接使用之前交付的 `MIPLIB2017_offline_index.zip`、其中的 `MIPLIB2017_index.csv` 或 `MIPLIB2017_coverage.csv`。

对应这版索引，P1 到 P4 在 Benchmark 分别为 **3、5、47、34**，在 Collection 分别为 **3、20、169、147**。已匹配的独立 `.dzn` 计入 P3；单独存在的专家模型只用于显式开启的辅助实验。

首例 `academictimetablesmall` 有 28,926 个二元变量和 23,294 行。程序会从官方模型包中按索引提取排课的 `.mod` 和 `.dat`。也可给 `run` 显式传 `--evidence problem.txt formulation.lp model.mod instance.dat`，或在批量模式下用 `--evidence-dir 目录` 提供按实例名建子目录的补充文件。归档只读取已匹配的源文件和数据。较长附件取有限预览，提示中标出省略内容。专家 `.mzn` 默认隐藏；`--allow-reference-mzn` 运行会标记为有参考模型辅助。公开的 `.solu`、解文件和常见的答案文本不作为生成资料；人工整理描述时也应移除已知答案。

第一次想直接观察真实 MIPLIB 实例的重构时，可复现 `example/mip_to_cp/academictimetablesmall.json`。这个已给定的候选从 AMPL 的 `c11` 恢复了“教学组为所需课程选择一个班次”的整数决策。它在 100 条原始行、320 个二元列上核对系数和上下界，逐个通道约束把班次选择映回 MPS。其他 23,194 行继续使用原始线性形式。这里的改写范围仅涉及选班。

```bash
python -m mip_to_cp run "$DATA/collection/academictimetablesmall.mps.gz" \
  --candidate example/mip_to_cp/academictimetablesmall.json \
  --seconds 60 --workers 1 --output runs/academic-replay
```

## 3. Agent 能改哪些内容

程序从原始 MPS 生成 `instance.dzn`，包含精确转换的稀疏矩阵、每列有限整数界和目标常数。模型和数据分开，Agent 可以重建决策变量、引入全局约束、重构行组，并在新 `.mzn` 中从原始数组计算派生参数。CP 模型必须输出按原 MPS 列顺序排列的整数数组 `x`，以便回验。小模型可直接阅读完整 DZN，大模型提供结构摘要、有限预览和按编号或名称前缀查询原始行列的接口。剩余行可直接复用稀疏矩阵中的原始约束。

Agent 每次提交完整的 `model`、`kind` 与 `justification`。选择 `optimality_only` 时需说明被删除的解以及保留最优解的理由。返回格式、MiniZinc 编译、原解回验或对照出现矛盾时，可以在限定轮数内修复。候选返回 `UNKNOWN` 是一次正常的限时结果。模型论证与独立验证的结论分开保存。对大实例，一组合法解与相同的已知目标值均不能证明可行域等价。

支持范围为单目标、线性、具有可证明有限域的纯整数 MPS。二元变量包含在内。有理约束逐行精确缩放，目标方向和常数保留。可由单变量行推出的缺失界会被补全；其余无有限界变量、连续变量、未支持的特殊段（如 SOS 或 INDICATORS）以及超出安全算术范围的输入返回 `UNSUPPORTED` 并给出原因。目录的“纯整数”与本版可编译求解的实例数是两种统计口径。

## 4. 怎样读实验结果

- `A-native/`、`B-linear/` 和 `C-structured/run-001/` 等目录保存各组产物。CP 运行留存 `.mzn`、`.dzn`、生成的 FlatZinc（编译成功时）、原始 JSON 事件与 stderr。有可行解时写出 `original.sol`。在线生成的每轮提示、查询、响应和候选在 `C-structured/llm/`。
- `report.json` 保留各轮生成与求解状态、原始单位目标、界及回验结果。C 的界针对候选模型，只有其保最优性成立时才能用作原问题的界。`COMPLETED` 代表流程正常结束，下面的各组仍可能是 `UNKNOWN`。`UNSUPPORTED`、`INFEASIBLE` 和执行错误各自独立。
- `--audit-limit N` 用于小整数盒，枚举规模超过 N 时跳过。审计先搜索原列越界或目标值不一致的反例，再逐个固定原始整数向量检查可行性；`optimality_only` 允许删点，但要保留原最优值。审计有独立时间预算和适用范围，超时返回 `INCONCLUSIVE`。每一份审计都显式列出检验范围。
- `batch.json` 按两种声明独立计数并保存各实例的指标。B/C 采用相同线程数和限时，`seconds` 包含 MiniZinc 编译和执行；如后端有返回，`flatten_seconds`、`solve_seconds` 单列。A 的 `solve_seconds` 为 HiGHS 原生求解调用时间。候选的生成、修复及回验开销可从 `candidate_total_seconds` 与明细查看。B/C 都达到相同、已回验的最优值时才记配对耗时比。限时案例应比较 incumbent 和 bound，并继续计入总体覆盖率。

```bash
MIPCP_MINIZINC="$LLM4MOR_MINIZINC" python -m unittest discover -s tests -v
```
