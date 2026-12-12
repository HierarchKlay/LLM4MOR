# 从 MIP 恢复 CP 结构的建模依据

主实验比较原始 MIP 交给 HiGHS 的 A 组，与 Agent 重构后交给 CP-SAT 的 C 组。线性翻译 B 组帮助解释收益来自哪里。如果 B 和 C 都比 A 快，仍应检查 C 相对 B 是否改进了首解、限时质量或最优证明时间。下列经验用于产生有数学依据的候选，速度由配对实验衡量。

生成和修复共用一份[英文建模指南](../mip_to_cp/modeling_guide.txt)。具体输入、输出和查询格式由[生成器](../mip_to_cp/generate.py)定义。这里列出的论文和工具提供了可借鉴的方法，适用范围各不相同。没有一份材料能推断大部分 MIPLIB 纯整数实例经过重构后都会提速。

## 为何程序还要做精确整数化

**使用者直接提供原 MPS 即可。** CP-SAT 的原生线性约束中，系数和活动域端点使用整数。OR-Tools 另设浮点目标字段，也提供从 MPModelProto 到 CpModelProto 的转换路径。该转换会使用精度参数、有限界和防溢出策略，允许引入缩放误差。本项目走 MiniZinc → FlatZinc 路线，B 和 C 共用已经整数化的 DZN。[CP-SAT 建模说明](https://developers.google.com/optimization/cp/cp_solver) · [OR-Tools 9.15 线性约束定义](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model.proto#L99) · [自动转换实现](https://github.com/google/or-tools/blob/v9.15/ortools/sat/lp_utils.cc#L929) · [自动缩放的容差与活动界](https://github.com/google/or-tools/blob/v9.15/ortools/sat/sat_parameters.proto#L1868-L1892)

例如 $0.75\le 0.25x+0.5y\le1.25$ 可以准确写成 $3\le x+2y\le 5$。程序将 MPS 中的十进制文本作为有理数解析，逐行对系数和有限行界取分母最小公倍数，再约去公共整数因子。目标系数与常数采用统一比例，报告中恢复原始单位。若某侧没有界，会由有限变量域计算该侧的安全活动界。超出支持范围会被标为不支持。精确性以输入文件记录的数值为准，例如文件中的 `0.333333` 按该有限小数处理。[整数化与原行回验](../mip_to_cp/mps.py)

## 怎样从行和列识别候选结构

模型源码、变量名、几行系数样本有助于提出假设。删行之前，必须核对覆盖范围内所有列的域、上下界、系数、其他关联行和目标。大矩阵可以先读按族摘要，再查询存在歧义的原行和原列。完整验证条件可写成对 DZN 中稀疏行的参数判断。原始 MPS 查询结果和整数化数组的数值尺度可能不同。若条件只对部分原行成立，其余原行继续生效。

MiniZinc Globalizer 将模型结构与实例数据结合，寻找可能的全局约束。论文用解空间采样帮助评估建议。对本实验，采样只用于发现候选，替换是否成立仍需给出逻辑依据。Savile Row 的研究还展示了如何通过提取公共子表达式等方式改写模型。[Globalizing Constraint Models](https://doi.org/10.1016/j.artint.2021.103599) · [Globalizer 手册](https://docs.minizinc.org/en/2.11.0/globalizer.html) · [Automatically Improving Constraint Models in Savile Row](https://pure.york.ac.uk/portal/en/publications/automatically-improving-constraint-models-in-savile-row/)

| 发现的模式 | 候选做法及成立条件 | 容易漏掉的反例 |
|---|---|---|
| 相同线性活动量受多条行限制 | 按列对齐并统一符号后取行界交集。相反数行要交换并取反上下界。若交集为单点，可写等式。 | 两行的列集合相同，但有一个系数不同，直接合并可能丢约束。 |
| 二元分配或互斥 | 互异二元指示量和恰为 1 时，引入取值为合法选项的变量。和至多为 1 时，另设空闲值。每个原列可由选项相等判断恢复。 | 至多一个若漏掉空闲值，会删除整组为 0 的原解。若该列还出现在别组，重建值须保持一致。 |
| 多个分配组争用同一资源 | 当所有组的同一真实标签都互斥时，可考虑 `all_different`。若 0 专门表示空闲且可重复，可用 `all_different_except_0`。 | 部分时段有冲突，另一些时段可共用。仅凭少量冲突边扩大为全局互异，可能使合法解消失。 |
| 排课或时间索引排程 | 先证实存在性、不可中断、持续时间、合法起点和日历。独占资源可考虑 `disjunctive`，固定容量的可加占用可考虑 `cumulative`。 | 课时总数为 2 允许第 1 和第 3 节，中间可空。只有总量约束时不能直接换成长度为 2 的连续区间。 |
| Big-M 激活行 | 代入控制变量的 0 和 1 两个分支，保留各自实际限制，确认需要单向蕴含还是双向等价。 | $x\le My$ 在 $x=0$ 时通常允许 $y=1$。附加 $x=0\Rightarrow y=0$ 需要额外论证。 |
| 路径、环路、状态转移 | 已经要求单一回路才考虑 `circuit`。有明确的初态、转移、终态和序列长度时可考虑 `regular`。 | 每点一入一出允许两个不相连的环。禁掉子环会改动可行域。 |

以上是从约束定义推导的建模检查项。SCIP 在识别集合划分、装箱与覆盖行时还会考虑对负系数的二元变量取补。每把 $-b$ 换成 $1-b$，两个有限行界都应加 1。MiniZinc 与 OR-Tools 的接口文档提供了用于核对具体语义的定义。[SCIP 集合约束升级](https://github.com/scipopt/scip/blob/master/src/scip/cons_setppc.c#L7242) · [互异](https://docs.minizinc.dev/en/stable/lib-globals-alldifferent.html) · [排程](https://docs.minizinc.dev/en/stable/lib-globals-scheduling.html) · [图](https://docs.minizinc.dev/en/stable/lib-globals-graph.html) · [自动机](https://docs.minizinc.dev/en/stable/lib-globals-extensional.html) · [通道约束](https://developers.google.com/optimization/cp/channeling)

## 怎样说明解映射与保最优性

记原始可行集合为 $F$，候选可行集合为 $G$，原目标为 $f$，候选目标换回原单位后为 $g$。从候选变量 $y$ 恢复原列的映射记为 $P$。两个类别都要求每个 $y\in G$ 满足 $P(y)\in F$ 且 $g(y)=f(P(y))$。所有原始列必须按 MPS 顺序重建，包括目标中出现的罚项和辅助量。多个候选解可以对应同一个原解。

- **保留可行域 `feasible_set`** 还要证明每个原始可行解都有候选扩展，即 $P(G)=F$。原解的扩展允许有多个。
- **保留最优值 `optimality_only`** 允许删去原始可行解。一种充分证明是对每个被删去的原解构造一个保留下来的可行代表，最小化时代表的目标不大于原解，最大化时反向。若通过一串支配替换得到代表，要说明其终止性。所有对称性破除条件共同作用后也必须留下代表。默认分类本身无法替代这个论证。

以两个可互换资源为例，若交换列后全部变量域、行限制和目标保持不变，就可以按固定顺序选代表。若两个资源的单位成本不同，原来的置换论证会失效。再如两条对称性约束各自保留一个最优排法，但各自选了不同的唯一代表，合起来可能删光最优解。[Certified Dominance and Symmetry Breaking for Combinatorial Optimisation](https://doi.org/10.1613/JAIR.1.14296) · [Exploiting Functional Constraints in Automatic Dominance Breaking](https://doi.org/10.4230/LIPIcs.CP.2022.31)

原始 LLM4MOR 给出重构模型与解映射，生成过程中的模型检查和映射检查可以各自触发修复。此处的 MIP → CP 流程通过 MiniZinc 中公开的 `x` 表达式实现映射。验解失败时，应循着被违反的原始行追查对应变量的定义，并修正或恢复该约束块。一个返回解验过，只能说明这个原始赋值有效。小型实例可以进一步枚举原始整数盒。外部研究还探索了把映射与 SMT 认证分离的方法，当前实验中的原解回验与小域审计各有明确的验证范围。[原仓介绍](https://llm4mor.github.io/index.html) · [原仓修复逻辑](../llm_analyze.py) · [Improving Constraint Models with LLM Agents，预印本](https://arxiv.org/abs/2608.08127) · [SOVER](https://aclanthology.org/2026.findings-emnlp.1886/) · [小域审计](../mip_to_cp/audit.py)

## 怎样判断改写是否值得

CP-SAT 自带预处理，会识别部分互斥、恰选一个以及线性约束中的编码结构，也能利用线性松弛。把一个二元和改成计数可能在预处理后回到相近的结构。一个聚合线性不等式即使逻辑上冗余，也可能有利于收紧松弛。反过来，引入选择变量并为每个旧指示量建立通道，可能增加展平开销。建议记录改写的决策块、额外通道、预计帮助首解还是界，再查看展平规模、搜索日志和限时轨迹。[CP-SAT-LP 求解器介绍](https://doi.org/10.4230/LIPIcs.CP.2023.3) · [OR-Tools 9.15 编码提取](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model_presolve.cc#L12660) · [MiniZinc 高效建模手册](https://docs.minizinc.dev/en/stable/efficient.html)

若要评价模型能否在更多实例上泛化，先冻结提示版本、测试清单和种子。用同一候选进行多种子复测，并同时报告 A/C 达到首解、同一时点的可行解质量、证明最优用时以及包含生成与修复的总成本。拿某个算例反复微调过提示后，可将它列为开发样例，另选未参与调试的算例评价泛化。[实验使用说明](mip-to-cp.md)
