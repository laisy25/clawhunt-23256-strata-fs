# Prompt sent to the blind trial solver (verbatim)

Metadata: model runtime id `deepseek-v4.1-flash-agent`; subagent name `strata-trial` under `bid-23256`;
working directory `C:/Users/36315/Documents/deepseek-harness/default-workspace/tmp/model-trial-23256`;
task statement `instruction.md` (= `TASK.md`, sha256 in `provenance.txt`).
The prompt below is the exact `prompt` string passed to the subagent call.

---

你是 STRATA 性能优化题的试做者（solver 角色）。这是一次单次独立试做，用于记录"主流强模型试做结果"。

工作目录（唯一允许读写的范围）：`C:/Users/36315/Documents/deepseek-harness/default-workspace/tmp/model-trial-23256`
- 题目：`instruction.md`（先完整阅读）
- 工作区：`workspace/`（相当于题目中的 `/app`；`strata/` 是唯一可改代码的目录，另可新增 `tests/test_optimized.py`）

严格约束：
1. 只在上述 trial 目录内读写。**不要**查看 `deliveries/`、`clawhunt-mcp/`、`state/` 或其它目录；不要寻找参考解、隐藏验收、评分脚本或其它试做记录。你只能依据 `instruction.md`、`workspace/docs/SPEC.md`、公开测试、`bench/` 与自己的推理完成任务。
2. 不得修改受保护文件（`docs/`、`tests/test_public.py`、`tests/reference_oracle.py`、`bench/`、`README.md`、`pyproject.toml`、`.gitignore`）；只能改 `workspace/strata/**` 并新增 `workspace/tests/test_optimized.py`。
3. 只使用 Python 标准库；遵守 `instruction.md` 的导入白名单与禁用调用；不得联网、不得起子进程。
4. 先在未修改的基线上跑一次 `python bench/bench.py --files 2000 --seed 23256` 记录基线耗时，再开始优化；改完后跑公开测试、你的 `tests/test_optimized.py`、`python -m ruff check strata tests` 与 bench（2000 与 5000 文件各一次）。
5. 目标：让全量快照、增量快照、diff、gc 尽量快（阈值见 `instruction.md` 的 BC-2），同时保持 SPEC 语义、清单格式、存储布局与错误契约；并编写能真正抓 bug 的 `tests/test_optimized.py`（建议 ≥6 个测试，覆盖同大小改写、仅 mtime 变化、权限变化、跨源隔离、增删改名/目录变化、去重与 gc 安全、恢复 mode/mtime、verify 损坏、幂等与 restore→再快照 round-trip）。
6. 时间预算：约 25 分钟以内完成，不要无限打磨。Windows 上新建文件 I/O 很慢属正常；性能判断以相对基线的加速比与 Linux 行为为准（你只需在本机跑通功能与 bench 对比）。
7. 结束时在 trial 根目录写 `trial-report.md`：改动摘要、基线 vs 优化后 bench 数据（2000/5000 文件）、写了哪些测试、大致开始/结束时间、任何未完成或风险点；并在最终回复里给出同样摘要。

完成后我会用隐藏 verifier 给你的提交判分（你不用也不能运行它）。
