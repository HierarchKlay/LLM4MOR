# 用 U 盘部署 Ubuntu 实验台

适用环境为 Ubuntu 26.04、x86_64、普通用户和本机浏览器。系统 Python 3.12 及以上版本负责解包。实验使用独立的 Linux 运行环境。首次安装建议预留至少 1 GB，MIPLIB 数据和实验记录另计。

## 第一次安装

用批准的方式把完整包 `mipcp-ubuntu.pyz` 复制到 Ubuntu 的**主目录**，与 `Work` 文件夹同级。保留文件原名，直接执行下面一行。

```bash
python3 ~/mipcp-ubuntu.pyz
```

程序会核对安装内容，在临时目录测试求解器，通过后安装并开启网页。看到地址后，在本机浏览器打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。保持终端开启。按 `Ctrl+C` 停止服务。

自检中 `choice` 的 A、B、C 应全部显示 `OPTIMAL 5/2 PASS checker=True`，还会额外测试 B 组原生导入 MPS。网页显示同一目标值 2.5。自检、网页、基线、固定模型和冻结复测均可断网使用。安装时不需要 Git、pip、sudo、venv 或系统编译器。

| 用途 | 默认目录 |
|---|---|
| 程序和启动脚本 | `~/Work/LLM4MOR/` |
| 新版实验记录 | `~/Work/LLM4MOR/runs/` |
| 独立运行环境 | `~/Work/tools/mipcp-linux-x64/` |
| 原有数据，继续使用 | `~/Work/data/miplib2017/` |

保留旧版 `~/Work/LLM4MOR-feat-mip-to-cp-minizinc/` 与 `~/Work/tools/mipcp-deps-py314-amd64/`。旧版和 Mac 的历史记录不会自动导入。需要在网页查看时，先关闭服务，再把所需的完整批次目录复制到新版 `runs/`，避免重名。批次可能包含提示词、模型回复和题目数据，请先核对可迁移范围。安装器遇到已有的非托管 `~/Work/LLM4MOR/` 会停止，保留原文件。

## 日常启动与验收

```bash
bash ~/Work/LLM4MOR/scripts/ubuntu.sh
```

在这一行末尾可按需附加以下参数。

| 参数 | 作用 |
|---|---|
| `doctor` | 仅做自检，完成退出 |
| `demo` | 运行 12 个合成算例并开启网页。查看「实验记录 → Ubuntu-demo-12 → 性能分析」，重复启动保留已有结果 |
| `prepare` | 检查已有算例，必要时从本地压缩包提取纯整数 MPS，打印本地可用数量并退出 |
| `--port 8766` | 改用 [http://127.0.0.1:8766/](http://127.0.0.1:8766/) |

首次安装时也可以运行 `python3 ~/mipcp-ubuntu.pyz doctor`，仅安装并自检。运行脚本内部会切换到程序目录，支持 `catalog`、`run`、`batch` 等原有命令。无须设置别名。

## 接入 MIPLIB 和内网模型

已有 `index/`、`instances/` 和 `models/` 时，沿用原目录即可。新机器的完整包附带索引 CSV 和参考目标值。若已有索引目录或索引 ZIP，安装器保留原内容。正式 MPS 和建模附件体积较大，单独传输一次。

1. 保留已有的 `instances/`，或把 `collection.zip` 放进 `~/Work/data/miplib2017/`。
2. 保留已解压的 `models/`，或放入 `models.zip`。网页优先读取非空的 `models/`，也可以通过「数据路径」手动指定压缩包。
3. 若已有 `MIPLIB2017_offline_index.zip` 且没有索引 CSV，可放在同一数据目录。运行下面的命令检查文件。

```bash
bash ~/Work/LLM4MOR/scripts/ubuntu.sh prepare
```

按配套索引，全部就绪时显示 Benchmark 89/89、Collection 339/339。这里只核对索引和本地 MPS 的匹配情况，建模资料是否匹配在实验中逐例检查。遇到同名不同内容的文件会停止，保留已有文件。只准备了部分 MPS 也可启动网页测试。

4. 日常启动后先用「仅基线」跑一个小算例，测试读取和官方回验。再切换到「LLM 重构 → 模型连接」，输入获准的内网服务地址、模型名及所需密钥。服务支持哪种格式，就选哪种格式，比如 Chat Completions 或 Responses。先选一个允许提交的算例测试。模型服务需从 Ubuntu 可达，安装包没有内置大模型、密钥或个人配置。

提交算例前，可在「模型连接」点「测试连接」。测试只发送固定短消息，可能计费。点「复制脱敏诊断」可以分享状态、耗时与解析位置。详见[连接诊断与排查](architecture.md#10-网页-api-诊断与排查)。

## 在办公机上试跑并行与复用

下列两条命令只用内置数据，无需 API。第一条并行跑 3 个合成算例的 A/B，最多同时跑 2 例。第二条选择同样的题，沿用前一次的基线，使用随库候选求解 C。每次重新试跑都要换新输出目录，并同步调整第二条的 `--reuse-from`。

```bash
bash ~/Work/LLM4MOR/scripts/ubuntu.sh batch example/mip_to_cp/toy/index.csv example/mip_to_cp/toy \
  --scope collection --limit 3 --jobs 2 --workers 1 --output runs/toy-baselines

bash ~/Work/LLM4MOR/scripts/ubuntu.sh batch example/mip_to_cp/toy/index.csv example/mip_to_cp/toy \
  --scope collection --limit 3 --jobs 2 --workers 1 --reuse-from runs/toy-baselines \
  --candidate example/mip_to_cp/feasible_set.json --output runs/toy-reuse
```

打开网页的「实验记录 → toy-reuse」，检查 A、B 是否标记为复用，或查 `runs/toy-reuse/batch.json` 的 `reused_counts`，预期 A、B 各 3 例。

正式在线试跑可先用「并行算例数 2、每例线程数 1」。高级设置中，临时 API 故障默认自动重试 3 次。若故障持续到该例失败，重开批次时只勾选失败项，在「复用历史基线（A / B）」选择上次记录，兼容的 A、B 无需再求解。[操作步骤与计时口径](mip-to-cp.md#batch-controls)

## 后续从 Mac 更新程序

在联网的 Mac 上进入同一分支的 Git 仓库，执行下面三行。

```bash
cd ~/Work/LLM4MOR
git pull --ff-only
python3 scripts/build_usb.py
```

只带走仓库根目录生成的 `mipcp-update.pyz`。打包程序读取当前 Git 提交中指定的源码、网页、文档、测试及示例，跳过未提交改动、个人虚拟环境、实验记录和本地数据。

在 Ubuntu 原终端按 `Ctrl+C` 关闭服务。把更新包复制到主目录，执行下面一行。

```bash
python3 ~/mipcp-update.pyz
```

程序复用现有运行环境，先自检、再切换代码。新版继续使用同一份 `runs/`，旧程序备份在 `~/Work/mipcp-backup-*/`。重复安装同一提交时直接复用已有版本。若后续升级了二进制依赖，请使用对应的完整包。首次部署不能单用更新包。

## 运行环境与排查

此版本包含 CPython 3.14.10、NumPy 2.5.5、HiGHS 1.16.1、MiniZinc 2.11.0、OR-Tools CP-SAT 9.15、Python OR-Tools 9.15.6755 和 MIPLIB solchecker 1.0.4。代码版本见程序目录中的 `mipcp-release.json`，二进制来源、哈希与许可说明见运行环境下的 `provenance/`。

- 本地 Linux 目录需允许执行二进制。U 盘可只用于传输，安装后可以拔出。运行环境仍依赖常规 Ubuntu 系统库，包括 glibc、libstdc++、libgcc_s、zlib 和 GMP。出现缺库提示时请保留终端完整错误。
- 页面仅监听本机。切换内网 HTTPS 证书时，使用组织批准的信任链。如果接口使用自有协议，请先核对是否提供上述兼容入口。
- 用另一个版本测试时保留独立批次。请在同一台 Ubuntu 电脑、相同时间与线程配置下比较性能。内置 12 例 C 组使用固定模型，仅用于验证软件功能。
