# 在 MacBook 上试跑实验台

在个人 Mac 上先验证网页、求解、解映射和 API 通路。内置的 `choice` 只有三个二元变量，最优目标值为 `2.5`。网页悬停可见原分数 `5/2`，终端和报告仍保留分数。正式性能结果请在同一台 Ubuntu 测试机上重新测量。

## 1. 首次克隆和启动

Mac 上有 Git，且已安装 Homebrew 或已有 Python 和 MiniZincIDE 时，在终端运行以下命令。已有旧版 ZIP 的用户可以原样保留旧文件夹。新仓库和旧实验记录相互独立。

```bash
mkdir -p ~/Work
cd ~/Work
git clone -b feat/mip-to-cp-minizinc https://github.com/HierarchKlay/LLM4MOR.git
cd LLM4MOR
bash scripts/mac.sh demo
```

保持终端运行，打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)，进入「实验记录 → Mac-demo-12 → 性能分析」。按 `Ctrl+C` 关闭服务。

**只想启动网页**可以直接用 `bash scripts/mac.sh`。以后在这个仓库里更新并启动即可，代码没有更新时也可以跳过 `git pull`。

```bash
cd ~/Work/LLM4MOR
git pull --ff-only
bash scripts/mac.sh
```

### 脚本会做什么

1. 优先复用已安装的 MiniZincIDE 和 Python。缺少程序时，若有 Homebrew，会安装缺少的 `minizincide` 或 `python@3.14`。首次安装需要网络。
2. 在项目内建立独立的 `.venv-mac`，用 pip 安装 `highspy==1.16.1` 和 NumPy 的二进制包。默认入口无需修改系统 Python、下载 Ubuntu 依赖包或另外安装 Python 版 OR-Tools。
3. 运行 `choice` 的 A/B/C 自检。A 用 HiGHS，B 和 C 用 MiniZinc 调用 CP-SAT。此处 C 使用随仓库提供的固定模型，并执行小域枚举审计。**自检不调用 GPT，无需密钥、MIPLIB 索引和算例包。**
4. A、B、C 均返回 `OPTIMAL 5/2 PASS` 并通过审计后，普通启动会直接开启网页。自检放在临时目录，不计入网页实验记录。
5. 加 `demo` 时，网页启动前会用仓库的 `example/mip_to_cp/toy` 运行 12 个合成的三选一问题。每组限时 30 秒、1 线程，C 共用 `feasible_set.json` 固定模型，逐例回验和枚举。整个过程无需 API 密钥。已有 `runs/Mac-demo-12` 时会保留记录并跳过重复试跑。

「试跑集」与正式 MIPLIB 数据路径独立。可以在「新建实验」中按优先级筛选或勾选部分合成算例。想复测固定 C，打开上述记录点「复用模型」。想测大模型，先按第 3 节配置接口，再选 1 例测试。**合成算例只验证流程，不用于评价 LLM 的改写能力或求解性能。**

### 可选的 OR-Tools 原生 MPS 导入测试

如果已启动网页，先按 `Ctrl+C` 停止服务，再在仓库目录运行以下命令。

```bash
bash scripts/mac.sh native
```

脚本会在项目虚拟环境中补装 `ortools==9.15.6755`，额外测试原生 B 组，然后启动网页。**还需在「高级设置 → B 组求解入口」选择「OR-Tools · 原生导入 MPS」**。选「仅基线」和内置 `choice` 即可对照 A/B，无需 API 密钥。

这个入口由 OR-Tools 自动缩放小数系数。请同时检查原解回验，缩放容差可能影响数值敏感的算例。C 仍走 MiniZinc 精确整数化。若 pip 提示找不到匹配的二进制包，可继续用 `bash scripts/mac.sh` 启动默认版本。详见[两种 B 组入口](mip-to-cp.md#linear-backend)。

## 2. 无 Homebrew 或手动安装

从苹果菜单的「关于本机」确认芯片。Apple M 系列选 Apple Silicon，Intel 选 Intel。建议使用原生架构的终端和安装包。

- 在 [Python macOS 下载页](https://www.python.org/downloads/macos/) 安装标准 CPython 3.14 的 universal2 包。按 [Python 安装说明](https://docs.python.org/3/using/mac.html)，打开「应用程序 → Python 3.14」，双击 `Install Certificates.command`，完成后重新打开终端。脚本也能复用已有 CPython 3.10 至 3.15。
- 在 [MiniZinc 下载页](https://www.minizinc.org/downloads/) 下载对应架构的 Mac **完整安装包**，把 `MiniZincIDE.app` 拖入「应用程序」。手动安装时也可以放在 `~/Applications`。官方完整版包含 OR-Tools CP-SAT。建议采用与 Ubuntu 离线包一致的 MiniZinc 2.11.0。
- 回到第 1 节执行启动命令。脚本会自动查找应用中的命令行程序。

可核对 [Homebrew MiniZincIDE](https://formulae.brew.sh/cask/minizincide)、[Homebrew Python 3.14](https://formulae.brew.sh/formula/python@3.14) 和 [HiGHS 的 macOS 二进制包](https://pypi.org/project/highspy/1.16.1/#files)。若当前 macOS 或 Intel 机型缺少 Homebrew 预编译包，优先使用上面的手动安装方式。

## 3. 测试网页和 OpenAI 接口

第一次打开网页，先通过内置示例测试。只有选择在线重构并启动实验时，才会把相应建模资料发送给选定的模型服务。

1. 选择「内置示例」，点击「勾选示例并设置 30 秒、1 线程、枚举上限 8」选择 `choice`。可以先选「仅基线」验证网页调度、状态刷新和结果页面。
2. 切换到「LLM 重构」，打开「模型连接」，选择「使用 OpenAI 原生 API」。检查接口地址为 `https://api.openai.com/v1`，接口格式为 `Responses`，模型选择账户可用的版本，例如 [gpt-5.4-mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini)。
3. 从 [OpenAI API 控制台](https://platform.openai.com/api-keys) 获取个人 API 密钥，填入网页的密钥框。若已在启动终端配好 `OPENAI_API_KEY`，可按网页提示直接使用。密钥不要写进仓库、脚本或截图。[API 用量单独计费](https://help.openai.com/en/articles/9039756-billing-settings-in-chatgpt-vs-platform)，留意项目额度。修复或额外查询可能产生多次请求。先点「测试连接」验证接口，测试可能计费，不会发送算例。若失败，查看[连接诊断与排查](architecture.md#10-网页-api-诊断与排查)。
4. 保留 B，在「高级设置」确认修复上限为 1。求解时限不含模型请求耗时。推理强度默认由模型决定。如需公开摘要，可选支持推理的 Responses 模型，设置 `medium` 并打开「请求推理摘要」。摘要默认关闭，能否返回取决于接口和模型。
5. 完成后核对三组的目标和回验状态。在「实验记录」打开本例，展开「LLM 输入与输出」，按生成轮次和请求查看资料、查询、改写理由、映射、耗时和 Token 用量。旧记录可展示已有消息，无法补回未记录的统计或摘要。冻结复跑不会再次请求模型。详见[调用日志说明](mip-to-cp.md#llm-trace)。
6. 打开「经验库」，查看本例的建模理由、映射和复核建议。点击「导出 JSON」只导出当前筛选的条目。新实验不会检索这些内容。详见[经验归档与实验隔离](mip-to-cp.md#lessons)。

原生接口使用 [Responses API](https://developers.openai.com/api/docs/guides/migrate-to-responses)，设置 `store: false`，不沿用上一算例的对话。请求仍需传到 OpenAI。公开摘要无法还原完整内部思维链。实验目录会保存输入与返回文本，切勿在算例、附件中写入密码或密钥。分享截图或日志前先排查敏感信息。

## 4. 再试公开算例

按第 1 节克隆到 `~/Work/LLM4MOR` 后，将索引、MPS 和建模附件分别放到 `~/Work/data/miplib2017/` 下的 `index`、`instances` 和 `models`。也可在网页「数据路径」中指定同一工作目录下的其他位置。建议先单测 `academictimetablesmall`，再按[实验手册](mip-to-cp.md)扩大范围。

批量实验先看 A/C 汇总，按结果筛选和排序，再点击算例名看详情。每页显示 10 例，辅助 B 和分时信息默认收起。

在单例中展开「求解器统计」，可以查看 HiGHS 和 CP-SAT 内部计数。批量运行后再展开[「性能分析」](benchmark-analysis.md)查看 SGM 和性能曲线。不需要额外安装绘图库或重新调用模型。保留旧的 `runs/` 目录即可查看原有数据，早期版本未记录的 HiGHS 计数只能在新实验中获取。

Mac 自检默认使用程序内置的精确 MPS 原解回验。若未额外配置 macOS 可执行的 MIPLIB 官方 checker，报告中不会有官方验解结论。Ubuntu 正式实验继续使用离线包中的官方 checker。个人 Mac 上使用外部 API 时，仅提交允许外发的公开资料。将代码带到办公机即可，无需复制 Mac 虚拟环境、密钥或个人实验记录。

## 常见问题

| 现象 | 处理方式 |
|---|---|
| 只想检查本机环境 | 在仓库中运行 `bash scripts/mac.sh doctor`，完成自检后退出 |
| 端口已占用 | 运行 `bash scripts/mac.sh --port 8766`，访问 [http://127.0.0.1:8766/](http://127.0.0.1:8766/) |
| 找不到 CP-SAT | 核对终端打印的 MiniZinc 路径。安装完整版并从「应用程序」正常打开一次，检查 macOS 的首次运行提示 |
| pip 或 API 出现证书校验错误 | 若使用 python.org 安装包，先完成第 2 节的证书安装步骤 |
| Python 更新后虚拟环境失效 | 退出网页服务，将项目内的 `.venv-mac` 改名备份，重新运行脚本 |
| API 报错 | HTTP 401 检查密钥和项目，404 检查模型可用性和接口地址，429 检查额度和请求速率 |
