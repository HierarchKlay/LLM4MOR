# 比较两种 LLM 改写路线

从已有的纯整数 MPS 批次中冻结历史 C 组，在相同的算例上运行 D 组。工作台单独启动，旧版 A/B/C 工作台和历史目录保持原样。

| 组 | 模型路径 | 来源 |
|---|---|---|
| C | LLM 改写 CP，MiniZinc 展平，CP-SAT | 同一批次已完成、非继承的历史运行 |
| D | LLM 改写线性 MIP，MiniZinc 展平，导出 MPS，HiGHS | 本页唯一可提交的组 |
| A | 原始 MPS，HiGHS | 详情中的历史参照 |

原先的 D0 会将直译模型展平并重新导出 MPS。它和 A 对应同一数学基线，行列顺序、缩放和准备时间可能不同。这里保留直译的合成测试，实验入口不再排队执行 D0。

## 启动

已拿到含清单的离线包时，在已有运行环境的 x86_64 Ubuntu 上直接运行下列命令，浏览器打开 [本机工作台](http://127.0.0.1:8766/)。

```bash
python3 llm4mor-cd.pyz
```

运行环境沿用 `~/Work/tools/mipcp-linux-x64` 中的独立 Python、HiGHS 1.16.1、MiniZinc 及 MIPLIB checker。原始输入放在 `~/Work/data/miplib2017/instances/`，支持递归查找 .mps 和 .mps.gz，保留原文件字节。可选索引为 `index/MIPLIB2017_index.csv`、`index/MIPLIB2017_coverage.csv` 或 `MIPLIB2017_offline_index.zip`。补充材料来自同级的 models 目录或 models.zip。

```bash
python3 llm4mor-cd.pyz doctor
python3 llm4mor-cd.pyz test
python3 llm4mor-cd.pyz --work ~/Work --data ~/Work/data/miplib2017 --tag matched-01 --port 8766
```

1. 点击算例的「预览」检查首轮材料。此操作只在本机解析、校验和采样，不会调用 API。
2. 填写上轮的服务前缀、接口协议、模型标识和密钥。也可设置 LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY。仅同地址自动读取环境密钥。连通测试会向所填地址发送固定的 JSON 测试，不附带算例。
3. 默认使用「对齐历史 C」。从四档试跑、仅勾选的待运行项或全部待运行项中选择范围。筛选与勾选相互独立，勾选后会自动切换到所选范围。试跑生成的结果保留在当前批次。另建试跑批次可避免混用。
4. 选「本例后停止」后等待当前结果落盘。再次启动同一个批次即可继续，已返回项自动跳过。API 异常自动暂停。失败项从「只重试失败项」入口重新提交，人工重试次数另计，原目录保留。切换取材方式或已有有效结果后更换模型、协议、服务地址时请另用 `--tag`。
5. 导出配对 CSV 或 JSON 摘要。前者每例每个截点一行，后者含清单、两组结果、历史 A、各次自动候选、指纹和统计。导出不含密钥、接口地址、模型正文、调用文本、路径或解向量，仍包含算例名和性能记录。

## 输入、改写与核对

基于 r2-select 的输入处理代码在 impl/mip_to_cp 中单独固定，避免历史协议随主工作台更新。两个模式均以原始 MPS 生成完整规范模型和有理数无损转换后的 DZN，核对 MPS 与 DZN 的 SHA-256。选择和生成过程不接收参考答案、历史成绩、C 改写源码或模型复盘。历史 C 的知识与提示不直接搬进 D 的线性优化任务。

- 默认模式沿用 C 的采样方式。先给规范 MiniZinc 主模型、结构摘要和有界资料摘录。DZN 不超过 12,000 字节时给全文，更大时给稀疏结构样本。模型可按行列名称前缀、原始序号和非零元偏移补查原矩阵。每个候选最多 4 次查询，单次最多 12 个行或列记录。
- 增强模式允许在同样的 4 次额度内，通过受控资料编号、字符偏移和字面关键词查阅描述、AMPL、LP 或配套数据。每个合规附件最多载入 100 万字符，超出部分标明截断。首轮最多 12 份、每份至多 12,000 字符、合计至多 24,000 字符。历史盲评保留的专家 MiniZinc、求解日志与答案材料不会主动提供。LP 属于辅助材料，主输入须有 MPS。
- 生成线性 MiniZinc 后，程序校验原始列 x 与目标声明，按白名单翻译 FlatZinc JSON，出现未支持的关系则拒绝。候选解投影到原列后按原始有理数约束、整数域和目标逐项回验，再运行 checker。无效 JSON、模型或解至多修复 1 次。单次 API 超时 180 秒，瞬时网络错误最多重试 3 次。参考答案与历史结果仅在最终候选冻结后核对，禁止根据表现挑选候选。
- 每次尝试单线程、种子 0、相对和绝对 Gap 均为 0。记录 60、300 秒截点。各候选独立计入建模语言展平、导出、读入和求解，原始 MPS 规范化、LLM 和回验各自另记。单方证毕不计算虚拟速度。两组都证毕且时间为正时才计算 D / C 几何平均时间比，大于 1 表示 C 更快。
- 固定样本覆盖情况和有效配对分开报告。失败、矛盾、待运行及缺少输入均单列。相同目标或回验通过不能证明整个重构等价。按保持可行集、仅保持最优解、未改写、未知拆分，并另报主模型指纹、结构摘要指纹和材料数均吻合的子集。该子集无法保证每份附件的字节一致。比较两条路线时，求解器差异也包含在效果中。

输出保存在 `~/Work/mip-rewrite-runs/<tag>/D/<instance>/`。逐例查看最新记录 current.json、各次提交的 report.json、input/llm、trial-*/model.mzn、model.mps、highs.log、original.sol、checker.log。网页显示本次提交的原始请求与回复，较长内容可能截断。本地记录和工作包按私有资料处理。

## 构建与回归测试

进入本目录后执行。公开代码不附带任何办公机清单和模型结果。可以使用合成样例构建可测试版本，或从可信的已有工作包中只提取数据并用本目录的源代码重建。输出路径必须尚不存在。

```bash
python3 build.py --demo -o fixture.pyz
python3 fixture.pyz test
python3 qa/test_office.py fixture.pyz --kit ~/Work/tools/mipcp-linux-x64
python3 build.py --from-pyz /path/to/llm4mor-cd.pyz -o rebuilt.pyz
```

有 Node 和 jsdom 的开发机还可用 `python3 qa/test_dom.py fixture.pyz ~/Work/tools/mipcp-linux-x64` 检查页面交互。日常使用不依赖 Node。HTTP 集成测试只启用回环模拟接口，清空模型环境变量，并在临时目录运行合成样例。

也可用 `python3 build.py --cases /private/cases.json --review /private/review.json --exclusions /private/excluded_material.sha256`。cases.json 是经校验的历史数组，可从 fixture.pyz 解出同名文件查看字段。保留 id、instance、tier、subtier、matrix、source_sha256、dzn_sha256、A、C、reference 与 evidence_count。每组须有 60、300 秒截点、求解及回验记录，可设 pilot 指定每档试跑项。可选 review.json 以算例名索引，含历史 C 的 model、sha256、source_sha256、claim、queries、main_sha256、summary_sha256 和 files。可选的排除列表每行一个已知复盘材料 SHA-256。切勿把本地数据、工作包或密钥提交到仓库。
