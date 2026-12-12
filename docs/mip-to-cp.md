# 用 MIPLIB 测试 MIP → CP 重构

**主实验比较 A 和 C。** 在预先选定的纯整数 MIP 中，有多少算例能让 LLM 生成可回验的 CP 模型，并比 HiGHS 直接求解更快？分别看求解阶段和计入建模开销后的表现。B 用于解释收益来自求解器还是模型改写。

| 组别 | 输入与求解路径 | 用途 |
|---|---|---|
| A | 原始 MPS → HiGHS | 原始 MIP 基准 |
| C | 规范数据和辅助资料 → LLM 重构 MiniZinc → CP-SAT | 主实验，与 A 配对 |
| B | 逐行翻译为线性 MiniZinc → CP-SAT | 诊断基线，与 C 共享同一后端与搜索设置 |

## 1. 打开本地实验页面

个人 MacBook 可先用 [Mac 试跑指南](mac-setup.md) 和内置示例测试，无需准备完整数据集。按 Ubuntu 办公机的目录布局，在终端执行以下命令。

```bash
cd ~/Work/LLM4MOR-feat-mip-to-cp-minizinc
alias mipcp='../tools/mipcp-deps-py314-amd64/mipcp'
mipcp web
```

保持终端运行，浏览器打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。端口被占用时可改用 `mipcp web --port 8766`，并把网址中的端口改成 8766。

1. **新建实验**。核对索引和实例目录，选 Benchmark 或 Collection。可按优先级缩小范围，再勾选任意多个算例。
2. **设置实验**。首次测试可选 `academictimetablesmall`，配置内部模型服务并运行 LLM 重构。已有历史候选时可以复用模型。默认每组 600 秒、一个 worker、种子 0。只关心 A/C 时可跳过 B 的求解。
3. **实验记录**。查看进度、逐例状态和统计。展开单例，对照首解时间、各时点目标值、回验与修复记录。实验文件保存在仓库的 `runs/` 下。
4. **经验库**。完成含 C 组的实验后，按主题、算例或错误信息查看和导出[赛后经验](#lessons)。

| 本地内容 | 默认位置 |
|---|---|
| 算例索引 | `../data/miplib2017/index/MIPLIB2017_index.csv` |
| 原始模型 | `../data/miplib2017/instances/` 下的 `.mps` 或 `.mps.gz`，可含子目录 |
| 附加资料 | `../data/miplib2017/models/`，保留官方包内的相对路径 |
| 可选的赛后参考值 | `../data/miplib2017/index/official/miplib2017-v38.solu` |

离线包可用 `mipcp doctor` 自检。通用安装需要 Python 3.10+、`highspy` 和带 OR-Tools CP-SAT 后端的 MiniZinc，此时将下文的 `mipcp` 换为 `python3 -m mip_to_cp`。测试版本为 MiniZinc 2.11.0、OR-Tools 9.15、HiGHS 1.16.1。可通过 `MIPLIB_SOLCHECKER` 或 `--checker` 配置官方验解程序，离线包已包含该配置。[MIPLIB 官方工具](https://miplib.zib.de/download.html)

## 2. 从原始 MPS 到验解与修复

```mermaid
flowchart TD
    src["选定纯整数 MPS"] --> native["A · HiGHS"]
    src --> canonical["精确整数化并生成规范 MZN 与 DZN"]
    canonical --> linear["B · 可选的线性 CP 基线"]
    canonical --> agent["LLM 分析结构并重构模型"]
    evidence["模型资料、结构摘要与行列查询"] --> agent
    agent --> cp["C · 编译 MiniZinc 并调用 CP-SAT"]
    cp --> check{"检查候选与原解映射"}
    check -->|"编译或验解失败、结果矛盾"| repair{"在线生成且还有修复次数？"}
    repair -->|"有，反馈错误和当前模型"| agent
    repair -->|"无"| failed["记录失败原因"]
    check -->|"回验通过或限时未出解"| reference["赛后核对官方参考值"]
    native --> verify["回验原 MPS"]
    linear --> verify
    verify --> reference
    failed --> reference
    reference --> metrics["按预算统计 A/C，另列 B"]
    metrics --> report["写入实验报告并结束计时"]
    report --> notes["离线整理经验，待人工复核"]
```

在线重构包含反馈循环。候选格式、编译、原始变量投影、原行可行性或目标重算出错，以及与已验证基线相矛盾、小域审计失败时，程序向 LLM 反馈诊断，要求重新提交完整模型。默认 `--repairs 1`，即首次生成后最多再修复一次。`--repairs 0` 保留验证，只记录错误。每轮的错误信息可在 `report.json` 的 `attempts` 里查看 `failure_reason` 和 `repair_requested`。单纯限时返回 `UNKNOWN` 不触发改写。固定候选和冻结复跑均无需调用模型服务。鉴权、限额和网络错误不会作为建模错误发给 LLM 修复。

参考值只参与事后评价。若配置了官方 checker，各组最终提交的解还要通过原 MPS 的整数性、行约束和目标检查。一次成功回验能确认对应赋值合法。判断模型整体的等价性还需核对论证或审计证据。

### 为什么保留整数化

这条路径使用 MiniZinc → FlatZinc → CP-SAT。CP-SAT 的线性约束要求整数。OR-Tools 另有支持自动缩放的 MIP 转换入口，缩放会考虑数值精度和溢出限制。本实验由 `mps.py` 自动按原文件中的有理数逐行清分母、约公因数，再检查活动值范围，无需修改 MPS。例如 `0.5x + 0.25y ≤ 1.25` 等价为 `2x + y ≤ 5`。目标含常数项单独缩放，报告的 `original_objective`、`original_bound` 使用原单位。[CP-SAT 对整数约束的要求](https://developers.google.com/optimization/cp/cp_solver) · [OR-Tools 的 MIP 缩放参数](https://or-tools.github.io/docs/cpp/sat__parameters_8proto_source.html)

支持单目标、线性、可证明有限整数域的 MPS。缺失变量界时可从单变量行推导。仍然无界的变量、连续变量、特殊段（如 SOS、INDICATORS）以及超出安全算术范围的输入会标为 `UNSUPPORTED`。筛选到的纯整数算例数只表示索引范围。

## 3. 算例优先级与手选测试集

按项目离线索引，Benchmark 的 240 例中有 89 个纯整数实例。Collection 的 1,065 例中有 339 个，包含前者。先按辅助资料分档，同一子档内再按资料种类、变量数、约束数和实例名排序。

| 子档 | 索引中的可用信息 | Benchmark | Collection |
|---|---|---:|---:|
| P1a | AMPL 可读模型、实例数据、问题描述 | 1 | 1 |
| P1b | AMPL 可读模型、实例数据 | 2 | 2 |
| P2a | 可直接匹配实例的模型，缺配套数据 | 1 | 1 |
| P2b | AMPL 或 MathProg 同族模板 | 2 | 6 |
| P2c | 其他建模源码及问题描述 | 2 | 6 |
| P2d | 其他建模源码 | 0 | 3 |
| P2e | 只能定位到源码压缩包 | 0 | 4 |
| P3a | 问题描述及独立数据 | 0 | 0 |
| P3b | 较长描述 | 24 | 92 |
| P3c | 简短描述 | 16 | 58 |
| P3d | 仅独立数据 | 7 | 19 |
| P4 | 仅有 MPS 矩阵 | 34 | 147 |
| 合计 | 纯整数 | 89 | 339 |

P3b 的长度门槛为整理后的描述至少含 12 个英文单词或 24 个汉字，用于排序，语义质量仍需查看正文。单独的专家 MiniZinc 模型默认隐藏，配套的 `.dzn` 可以独立计入数据。索引说明哪里可能有资料。实际读入内容见 `report.json` 的 `evidence`，送给 LLM 的文本见对应的 `prompt.json`。

**查看指定档位**。以下例子列出所有 P1 和 P2a。索引也可换成 `MIPLIB2017_coverage.csv` 或 `MIPLIB2017_offline_index.zip`。

```bash
mipcp catalog ../data/miplib2017/index/MIPLIB2017_index.csv --tiers P1 P2a
```

**运行单例**。已配置 `LLM_BASE_URL` 和 `LLM_MODEL` 时可直接运行。内网服务使用 `LLM_API_KEY`。原生 OpenAI 接口使用 `OPENAI_API_KEY`，地址为 `https://api.openai.com/v1`，使用 Responses 时加 `--wire-api responses`。

```bash
mipcp run ../data/miplib2017/instances/academictimetablesmall.mps.gz \
  --index ../data/miplib2017/index/MIPLIB2017_index.csv \
  --models-dir ../data/miplib2017/models \
  --solu ../data/miplib2017/index/official/miplib2017-v38.solu \
  --live --output runs/academic-live-01
```

**批量选例**。下例指定两个实例，运行 A/C 并跳过 B 的求解。程序仍会创建规范 MZN 和 DZN，供 C 读取和重构。

```bash
mipcp batch ../data/miplib2017/index/MIPLIB2017_index.csv ../data/miplib2017/instances \
  --names academictimetablesmall neos-3988577-wolgan \
  --models-dir ../data/miplib2017/models \
  --solu ../data/miplib2017/index/official/miplib2017-v38.solu \
  --live --skip-linear --output runs/selected-ac
```

- 只测试某个档位时，把整行 `--names ...` 换成 `--tiers P3b`。多个档位取并集。默认范围为 `benchmark`，用 `--scope collection` 扩至全库。
- 同时设置档位和名称时，所有手选名称都必须符合范围和档位。名称按输入顺序去重，最后才应用 `--limit N`。缺少已选实例的本地文件记为 `MISSING_INPUT`。
- 可用 `--models-zip` 读取官方模型压缩包，或以 `--evidence-dir` 指定按实例名建立子目录的补充文件。单例 `run` 可用 `--evidence` 传入指定的 LP、AMPL 或说明文件。用 `run` 自动配对 `--models-dir` 或 `--models-zip` 时，须同时提供 `--index`。
- 只跑 A/B 时省去 `--live` 和 `--skip-linear`。每次实验选择新的输出目录。

## 4. 控制 LLM 输入与解映射

默认 `--matrix-context summary` 提供变量族、约束族、稀疏行和非零目标摘要。小型 DZN 可完整展示，超过 12,000 字节时改用摘要。每次生成可追加最多四次原始行列查询，每次最多 12 条，每条可分页查看非零元。CP 求解始终读取完整的 `instance.dzn`。

| 在线输入选项 | 附加文本 |
|---|---|
| `--matrix-context mps` | 原始 MPS 摘录 |
| `--matrix-context fzn` | B 编译出的 FlatZinc 摘录，需要运行 B |
| `--matrix-context both` | 同时加入两种摘录，需要运行 B |
| `--evidence formulation.lp` | 手动提供 LP 建模资料，原始 MPS 仍为验解依据 |
| `--allow-reference-mzn` | 允许使用专家模型，标记为参考模型辅助实验 |

附件最多取 12 项，单项上限 12,000 字符，合计上限 24,000 字符。矩阵摘录也占用该预算。模型选择重构某类约束后，仍需用完整的数据检查替换条件。提示中的建模建议涵盖结构识别、替换条件、映射和保优论证。可查看 [建模依据与例子](mip-to-cp-research.md) 和 [实际使用的专家提示](../mip_to_cp/modeling_guide.txt)。

候选 JSON 的 `model` 给出完整 MiniZinc 模型，`mapping` 说明怎样恢复原始变量，`justification` 解释改写为何成立，`kind` 表示保证范围。旧版三字段候选可继续运行。

| 声明 | 数学要求 |
|---|---|
| `optimality_only`（默认） | 每个候选可行解均能映回原模型并保持目标。若原问题可行，至少保留一个原最优解。需说明删去了哪些解、为何最优值保留。 |
| `feasible_set` | 满足上述投影条件，且每个原可行解都能扩展为候选的可行解。 |

实际映射由模型中的输出数组 `x` 执行，按原 MPS 的列顺序排列，允许多个 CP 赋值对应同一个原解。以一个整数选择变量代替独热变量时，可以写成下式。

```minizinc
var 1..n: choice;
array[1..n] of var 0..1: x :: add_to_output =
    [bool2int(choice = j) | j in 1..n];
```

每个实际送求解的候选都有 `mapping.json`，其中保留模型文件指纹、原列名顺序、索引起点、目标尺度和投影说明。文本说明可辅助审查，具体计算由 `model.mzn` 中的 `x` 实现。

以下两个小例子都可离线复现。三家承包商的成本分别为 2.50、2.50、3.75。保优版删去第二个等价选项，保全可行域版保留三个选项。两者的原始最优值均为 `5/2`。

```bash
mipcp run example/mip_to_cp/choice.mps \
  --candidate example/mip_to_cp/optimality_only.json \
  --audit-limit 8 --seconds 20 --output runs/choice-opt

mipcp run example/mip_to_cp/choice.mps \
  --candidate example/mip_to_cp/feasible_set.json \
  --audit-limit 8 --seconds 20 --output runs/choice-full
```

`--audit-limit N` 仅在原整数盒的赋值总数不超过 N 时枚举并核对候选投影与目标。审计有独立时间预算，超时返回 `INCONCLUSIVE`。大规模实例可先试仓库自带的 [排课候选](../example/mip_to_cp/academictimetablesmall.json)，它把所选班次映回原始二元变量。

## 5. 复测与结果判读

已有 `runs/academic-live-01` 时，可以冻结当时的重构模型，重新运行 A/B/C 并回验。

```bash
mipcp run ../data/miplib2017/instances/academictimetablesmall.mps.gz \
  --replay-from runs/academic-live-01 \
  --solu ../data/miplib2017/index/official/miplib2017-v38.solu \
  --output runs/academic-free-s0
```

`batch --replay-from` 接收此前批量实验的输出根目录，`run --replay-from` 接收单个实例目录。冻结时核对原始 MPS、规范 DZN 和 B 的线性模型。保留首次生成成本供参考，复测本身的生成成本记为零。

| 参数 | 默认值与计时约定 |
|---|---|
| `--seconds 600` | 每次求解独立计墙钟。A 包含准备与读取 MPS，B/C 包含 MiniZinc 展平与 CP-SAT 搜索。每轮修复后重新求解，计入 C 的累计成本。 |
| `--workers 1` | 设置 HiGHS 线程和 CP-SAT worker 上限。实际 CPU 占用和峰值内存可能不同。 |
| `--seed 0` | 两端采用同一数值，随机过程各自由求解器控制。正式实验可预先指定 0、1、2 等种子分别运行，同一实例使用相同候选。 |
| `--cp-search free` | 允许 CP-SAT 自选搜索。用 `--cp-search default` 对照原有搜索模式。两端的相对和绝对最优间隙均设为 0，各自使用自身的数值容差。 |
| `--checkpoints 60 300 600` | 同一次运行内提取多个时间点的结果。默认仅保留不超过预算的截点，始终纳入预算终点。 |

### 如何回答“多数算例是否变快”

在测试前确定完整清单，先看 `batch.json` 中的 `primary_comparison`。分母选错会让难以求解或改写失败的算例被忽略。

| 字段 | 含义 |
|---|---|
| `C_faster_fraction_of_selected` | C 已确认更快的例数除以全部所选算例数，包含缺失和不支持的算例 |
| `C_faster_fraction_of_matched` | C 已确认更快的例数除以双方在预算内均证明且回验同一最优值的例数 |
| `C_route_faster_fraction_of_selected` | 将建模、生成、修复和各轮 C 求解计入后，C 仍更快的例数除以全部所选算例数 |
| `C_route_faster_fraction_of_matched` | 同上，分母限于同值证优且可计算路线耗时的配对数。冻结复测的生成时间为零，应和在线实验分开解读 |
| `C_unchanged_models` | C 组提交的模型与线性基线逐字节相同的例数。模型文本不同也可能只改了注释，分析结构改写时仍需查看模型 |
| `outcome_counts` | 同目标配对分为 `C_faster`、`A_faster`、`tie`。单方证明最优分别为 `C_only_optimal` 和 `A_only_optimal`，其余有 `neither_optimal`、`excluded` 和 `unavailable` |

例如选定 100 例，只有 20 例双方都证到同一最优值，其中 15 例 C 更快。全体确认提速比例为 15%，可配对样本中为 75%。只获得单边最优证明时，另看哪一组在限时内解决了更多实例。

- **单例**。看 `report.json` 中的 `primary_comparison`，以及 `groups.A`、`groups.C` 的首解时间、原单位目标、界、验证状态和 `performance.checkpoints`。当 A/C 均在预算内证明相同最优值且通过回验时，`A_over_C_wall_time` 大于 1 表示 C 的求解阶段更快。`A_over_C_route_time` 的分母 `candidate_route_seconds` 加上了本次 MPS 规范化、数据转换、生成修复与所有 C 求解轮次，排除验解和审计。采用 FZN 摘录时另计 B 的展平耗时，缺少该耗时则不计算路线比。另有 `candidate_total_seconds` 记录整个候选阶段的墙钟，含回验和可选的审计。
- **批量**。看 `batch.json` 中的 `primary_comparison` 以及 `performance.selected_cases`。各截点的 `pairs.A_C` 比较已回验的目标，`reported_pairs.A_C` 还包括求解器报告的中间目标。缺失观测的时间或界保留为空。C 的界只针对候选模型，应用于原问题还需确认保优论证成立。
- **追踪模型和错误**。每轮在线请求与响应在 `C-structured/llm/`。候选的 `model.mzn`、`instance.dzn`、映射说明 `mapping.json` 和求解记录在对应的 `C-structured/run-NNN/`。恢复后的原始列写入 `original.sol`。原始 B 和 C 编译出的 `.fzn` 文件可能带路径与命令注释，跨机器比较时应核对模型正文。
- **区分状态**。`COMPLETED` 表示流程结束，组内仍可能达到时限并返回 `UNKNOWN`。模型不支持、数据缺失、运行错误和验证失败分别记录。原仓 `results/results.tar.gz` 中的 646 份历史记录采用 Gurobi、单线程、种子 1 和 3,600 秒预算，适用于原有实验。

可指定同一套 CP-SAT 运行自动测试。

```bash
MIPCP_MINIZINC=../tools/mipcp-deps-py314-amd64/minizinc/bin/minizinc python3 -m unittest discover -s tests -v
```

<a id="lessons"></a>

## 6. 经验归档与实验隔离

**同一次改写可以用自己的验解反馈。其他算例和之前的实验不会为当前生成提供经验。** 同一个算例的新一轮独立实验也会从空白的对话开始。选择「复用模型」时，程序核对指定旧候选和数据的指纹，直接复测，不请求 LLM。

含 C 组的单例保存 `report.json` 后，本地程序从各轮的建模理由、映射说明、错误和计时结果整理复核建议。这个步骤不调用模型、不读取旧经验，不计入求解时间或生成时间。只运行 A/B、读入失败和未产生 C 组记录的实例不会生成经验。旧版实验不会自动补写。

| 内容 | 存放位置 |
|---|---|
| 每次单例的可读记录 | `runs/<实验目录>/lessons/README.md` |
| 批量实验中每个算例的可读记录 | `runs/<实验目录>/<算例名>/lessons/README.md` |
| 结构化记录 | 同一目录的 `lessons.json` |
| 统一查看 | 网页「经验库」支持搜索、主题筛选、打开原实验和导出筛选后的 JSON |

例如选择变量的投影将等号写成了不等号，原 MPS 的恰选一行可能收到两个 1。修复后，经验页会列出前后投影说明、违反的原始行、回验结果以及后续应核对的条件。只有已记录的信息会显示。主题由本地规则从错误及模型说明中提取，可能漏标或误标。所有条目均为待复核草稿，一次通过的回验不足以证明模型等价。

**防止跨实验使用。** 附件读取器过滤实验输出目录、经验目录和归档标记，包含文件改名、符号链接和建模压缩包的常见情况。在线请求只使用固定提示词、本例的输入资料及当前尝试链的查询和错误。系统提示词的 SHA-256 记录在 `protocol.system_prompt_sha256`，原始请求留在当前算例的 `C-structured/llm/`。网页的经验检索与模型请求互相独立。原生 Responses 请求关闭响应存储，不传旧会话 ID。程序无法辨认人工摘录后去掉归档标记的经验，请勿将它们放入描述或建模资料。

**下一轮研究。** 本轮冻结提示词和测试集。后续若采用人工复核后的经验，可在独立分支建立有版本号的提示词，划分独立测试集并重新跑对照。不要把经验来自的算例或同族变体当成未见测试数据。导出资料可能含有问题描述或模型片段，分享前请复核。
