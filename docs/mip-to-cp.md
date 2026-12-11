# 用 MIPLIB 测试 MIP → CP 重构

这条实验入口要回答两个问题。同一个原始模型交给 MIP 和 CP-SAT 后表现如何？在同一个 CP-SAT 后端上，Agent 恢复出的结构能否缩短时间、改善可行解或收紧界？

| 组别 | 输入及求解器 | 用途 |
|---|---|---|
| A | 原始 `.mps[.gz]` → HiGHS | MIP 基线，直接读原始文件 |
| B | 逐行精确整数化 → `model.mzn + instance.dzn` → OR-Tools CP-SAT | CP 线性基线 |
| C | 同一份 DZN + 高层资料 → Agent 生成新 `model.mzn` → 同一 CP-SAT | 与 B 配对衡量建模本身的收益 |

## 1. 在远程机上跑通小例子

下文从 Ubuntu 办公机的仓库根目录执行。离线包里的 `mipcp` 已经配置 MiniZinc、HiGHS 和官方 checker。通用安装需要 Python 3.10+、`highspy` 和带 OR-Tools CP-SAT 的 MiniZinc，可把命令开头的 `mipcp` 换成 `python3 -m mip_to_cp`。测试版本为 MiniZinc 2.11.0、OR-Tools 9.15 和 HiGHS 1.16.1。

```bash
cd ~/Work/LLM4MOR-feat-mip-to-cp-minizinc
alias mipcp='../tools/mipcp-deps-py314-amd64/mipcp'

mipcp run example/mip_to_cp/choice.mps \
  --evidence example/mip_to_cp/problem.txt \
  --candidate example/mip_to_cp/optimality_only.json \
  --audit-limit 8 --seconds 20 --workers 1 --output runs/choice-opt

mipcp run example/mip_to_cp/choice.mps \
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

先查看算例和优先级。从仓库根目录访问同级目录 `../data/miplib2017/` 下的索引、实例以及模型资料。

```bash
mipcp catalog ../data/miplib2017/index/MIPLIB2017_index.csv --scope benchmark --limit 10
```

已配置 `LLM_BASE_URL` 和 `LLM_MODEL` 时，可直接生成首个候选。有鉴权的服务通过 `LLM_API_KEY` 或 `OPENAI_API_KEY` 读取密钥；Responses API 使用 `--wire-api responses`。

```bash
mipcp run ../data/miplib2017/instances/academictimetablesmall.mps.gz \
  --index ../data/miplib2017/index/MIPLIB2017_index.csv \
  --evidence ../data/miplib2017/models/Joshua_Friedman/models/academicTimeTableSmall.mod \
             ../data/miplib2017/models/Joshua_Friedman/models/academicTimeTableSmall.dat \
  --solu ../data/miplib2017/index/official/miplib2017-v38.solu \
  --live --workers 1 --seed 0 --seconds 600 --output runs/academic-live
```

批量运行从索引排名取前 N 个算例，实例目录可含子目录。例如以下命令对前 10 例运行 A/B。增加 `--live` 启动 C。提供 `--models-zip` 和本地官方模型压缩包可按索引配对读取资料，或以 `--evidence-dir` 指定按实例名建立子目录的资料目录。`--scope collection` 扩展到全库，缺失的 MPS 计为 `MISSING_INPUT`。`--solu` 是可选的赛后对照。

```bash
mipcp batch ../data/miplib2017/index/MIPLIB2017_index.csv ../data/miplib2017/instances \
  --scope benchmark --limit 10 --workers 1 --seed 0 --seconds 600 \
  --solu ../data/miplib2017/index/official/miplib2017-v38.solu --output runs/linear-first-10
```

按随附离线索引，Benchmark 240 例中有 89 个纯整数实例，Collection 1,065 例中有 339 个。目录优先考虑有 AMPL 可读模型和匹配数据的实例，其次是其他可用的建模源码或模型模板，再次是问题描述或独立实例数据，最后是仅有矩阵的实例。目录表示可获得的资料。实际命中的本地资料可以在每次运行的 `evidence` 中核对，最终送入 LLM 的内容见保存的请求。索引可直接使用之前交付的 `MIPLIB2017_offline_index.zip`、其中的 `MIPLIB2017_index.csv` 或 `MIPLIB2017_coverage.csv`。

对应这版索引，P1 到 P4 在 Benchmark 分别为 **3、5、47、34**，在 Collection 分别为 **3、20、169、147**。已匹配的独立 `.dzn` 计入 P3；单独存在的专家模型只用于显式开启的辅助实验。

首例 `academictimetablesmall` 有 28,926 个二元变量和 23,294 行。程序会从官方模型包中按索引提取排课的 `.mod` 和 `.dat`。也可给 `run` 显式传 `--evidence problem.txt formulation.lp model.mod instance.dat`，或在批量模式下用 `--evidence-dir 目录` 提供按实例名建子目录的补充文件。归档只读取已匹配的源文件和数据。较长附件取有限预览，提示中标出省略内容。专家 `.mzn` 默认隐藏；`--allow-reference-mzn` 运行会标记为有参考模型辅助。公开的 `.solu`、解文件和常见的答案文本不作为生成资料；人工整理描述时也应移除已知答案。

第一次想直接观察真实 MIPLIB 实例的重构时，可复现 `example/mip_to_cp/academictimetablesmall.json`。这个已给定的候选从 AMPL 的 `c11` 恢复了“教学组为所需课程选择一个班次”的整数决策。它在 100 条原始行、320 个二元列上核对系数和上下界，逐个通道约束把班次选择映回 MPS。其他 23,194 行继续使用原始线性形式。这里的改写范围仅涉及选班。

```bash
mipcp run ../data/miplib2017/instances/academictimetablesmall.mps.gz \
  --candidate example/mip_to_cp/academictimetablesmall.json \
  --seconds 60 --workers 1 --output runs/academic-replay
```

## 3. Agent 能改哪些内容

程序从原始 MPS 生成 `instance.dzn`，包含精确转换的稀疏矩阵、每列有限整数界和目标常数。模型和数据分开，Agent 可以重建决策变量、引入全局约束、重构行组，并在新 `.mzn` 中从原始数组计算派生参数。CP 模型必须输出按原 MPS 列顺序排列的整数数组 `x`，以便回验。小模型可直接阅读完整 DZN，大模型提供结构摘要、有限预览和按编号或名称前缀查询原始行列的接口。剩余行可直接复用稀疏矩阵中的原始约束。

Agent 每次提交完整的 `model`、`kind` 与 `justification`。选择 `optimality_only` 时需说明被删除的解以及保留最优解的理由。返回格式、MiniZinc 编译、原解回验或对照出现矛盾时，可以在限定轮数内修复。候选返回 `UNKNOWN` 是一次正常的限时结果。模型论证与独立验证的结论分开保存。对大实例，一组合法解与相同的已知目标值均不能证明可行域等价。

支持范围为单目标、线性、具有可证明有限域的纯整数 MPS。二元变量包含在内。有理约束逐行精确缩放，目标方向和常数保留。可由单变量行推出的缺失界会被补全；其余无有限界变量、连续变量、未支持的特殊段（如 SOS 或 INDICATORS）以及超出安全算术范围的输入返回 `UNSUPPORTED` 并给出原因。目录的“纯整数”与本版可编译求解的实例数是两种统计口径。

## 4. 性能对照的配置与复测

| 参数或开销 | 默认值与含义 |
|---|---|
| `--seconds` | 单次求解墙钟预算，默认 60 秒供快速试跑。正式初测建议 600 秒。各组独立启动，框架不会将 A 的解或官方参考目标交给 B/C。 |
| `--workers` | 默认 1，分别设置 HiGHS 的线程上限与 CP-SAT 的 worker 数。两种实现每时刻实际占用的 CPU 可能不同。 |
| `--seed` | 默认 0，范围 0 到 2147483647。同一数字交给各求解器自己的随机数生成器。 |
| `--cp-search free` | 新默认，对 B/C 都传 MiniZinc `-f`，允许后端选择搜索策略。`--cp-search default` 不传 `-f`，仍使用本协议指定的种子和间隙设置。 |
| 最优性停止 | 两端的相对和绝对最优间隙均设为 0。两端保留自身的预处理和启发式。HiGHS 浮点数值容差与 CP-SAT 整数计算机制各自起作用，最终都将解回验到原 MPS。 |
| 计时起点 | A 从读取求解输入计时，含压缩 MPS 解压和 HiGHS 读入。B/C 从运行 MiniZinc 计时，含展平和搜索。`solve_seconds` 在后端有报告时单列。 |
| `--checkpoints` | 在同一次求解内提取多个秒数截点。省略时取 60、300、600 秒中不超过此次预算的截点，并纳入预算终点。自定义截点须为预算内的正数。预算终点始终纳入，提前完成的最优结果可延续到之后的截点。 |

A/B 比较两条求解路线。B/C 在同一后端、同一搜索设置下对比建模。数据整理、生成候选和事后回验均在上述求解时钟之外。在线 C 可有多轮生成或纠错，每次求解都能使用设定时限。衡量一次性端到端成本时另看原始生成运行的 `candidate_total_seconds`、各轮耗时和公共前处理。对重复使用同一候选的实验，把其首次生成成本单列。

HiGHS 的原生读入有些阶段和求解器的收尾只能在调用返回后计时，实际墙钟可能略超预算。按截点统计时只采用在该时刻已经有证据的解或证明。日志也有开销，例如 CP 会输出中间解的完整向量。比较结果时可以同时查看后端耗时和整条命令的墙钟。

**复用此前生成的模型。** 以下示例使用原运行目录 `runs/academic-live-01`。复测会从冻结候选重新求解并回验，不需要 LLM 配置。输入沿用同一份 MPS，每次指定新输出目录。将求解器、线程、预算和种子保持一致，再单独改变搜索配置。

```bash
mipcp run ../data/miplib2017/instances/academictimetablesmall.mps.gz \
  --replay-from runs/academic-live-01 --cp-search free \
  --workers 1 --seed 0 --seconds 600 --checkpoints 60 300 600 \
  --solu ../data/miplib2017/index/official/miplib2017-v38.solu --output runs/academic-free-s0

mipcp run ../data/miplib2017/instances/academictimetablesmall.mps.gz \
  --replay-from runs/academic-live-01 --cp-search default \
  --workers 1 --seed 0 --seconds 600 --checkpoints 60 300 600 \
  --solu ../data/miplib2017/index/official/miplib2017-v38.solu --output runs/academic-default-s0
```

批量复测时，`batch --replay-from` 接受以前有 C 候选的 **batch 输出根目录**，`run --replay-from` 接受 **单个实例运行目录**。`--replay-from`、`--live` 和单例的 `--candidate` 互斥。多种子实验固定先前候选并采用一组预先选定的种子，例如 0、1、2。按每个实例的配对结果统计，分别汇总模型等价声明、输入资料档位和求解配置。同一批次在同一机器上串行运行，并保持 CPU 亲和性、其他负载和可用内存一致。框架目前设置墙钟与 worker 上限，没有给两个进程强制施加相同的 CPU 时间或内存配额。

旧版的 `results/results.tar.gz` 包含 646 份 Gurobi 求解结果记录，配置为 1 线程、seed 1、3600 秒和相对间隙 0。它们对应原有 AMPL/MiniZinc 重构实验。`llm_analyze.py` 与 `verify_solution.py` 的检查或映射超时服务于验证流程。上述性能参数用于 `mip_to_cp run` 和 `batch`。

## 5. 怎样读实验结果

- `A-native/`、`B-linear/` 和 `C-structured/run-001/` 等目录保存各组产物。CP 运行留存 `.mzn`、`.dzn`、生成的 FlatZinc（编译成功时）、原始 JSON 事件与 stderr。有可行解时写出 `original.sol`。FlatZinc 的 SHA-256 是完整文件的字节指纹。MiniZinc 的头部注释可含安装路径与命令，同一模型在不同机器上的 FZN 指纹可能不同。在线生成的每轮提示、查询、响应和候选在 `C-structured/llm/`。
- `report.json` 保留各轮生成与求解状态、原始单位目标、界及回验结果。C 的界针对候选模型，只有其保最优性成立时才能用作原问题的界。冻结重跑的 `replay` 保留原生成输入模式、证据摘要和可获得的历史生成耗时；重复试验的求解时间单独计量。`COMPLETED` 代表流程正常结束，下面的各组仍可能是 `UNKNOWN`。`UNSUPPORTED`、`INFEASIBLE` 和执行错误各自独立。
- `--audit-limit N` 用于小整数盒，枚举规模超过 N 时跳过。审计先搜索原列越界或目标值不一致的反例，再逐个固定原始整数向量检查可行性；`optimality_only` 允许删点，但要保留原最优值。审计有独立时间预算和适用范围，超时返回 `INCONCLUSIVE`。每一份审计都显式列出检验范围。
- `report.json` 的 `protocol` 记录本次比较的配置和计时约定。`groups.A/B/C` 各自的 `performance.checkpoints` 给出每个截止时刻的 `original_objective`、`original_bound` 和证明状态。原始单位便于跨求解器比较。`first_solution_timing` 区分实际观测、只能给出上界、预算内未返回解与缺失观测，时间字段的空值不能当作 0 秒。
- `batch.json` 同时保存逐例结果和汇总。`performance.selected_cases` 是本批所选算例数；每个截点按组累计回验解数、仅有求解器记录的解数和缺失/排除数。截点的 `pairs` 为 A/B、A/C、B/C 比较已回验目标；`reported_pairs` 还计入求解器报告过的中间目标，便于观察中途领先者，可回到单例检查验证程度。B、C 同时证明并回验相同目标时才解读求最优耗时比；`UNKNOWN` 本身不代表模型不可行。

运行测试时可指定同一套 CP-SAT：

```bash
MIPCP_MINIZINC=../tools/mipcp-deps-py314-amd64/minizinc/bin/minizinc python3 -m unittest discover -s tests -v
```
