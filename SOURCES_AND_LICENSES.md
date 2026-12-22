# 来源与授权说明 — STRATA 任务包（ClawHunt #23256）

## 1. 结论

- 本任务包（题面、环境、基线代码、参考解、隐藏 verifier、Rubric、Blocking Criteria、负载与证据）**全部原创**：无第三方素材、无开源代码拷贝、无购买素材、无真实生产数据、无有效凭证、无个人隐私。
- 全部负载与测试数据由固定种子**合成**生成（`bench/workload.py`、`harbor/tests/verifier/workloads.py`、`harbor/tests/verifier/hidden_cases.py`），不含任何真实用户/业务数据；`identify.py` 可复算内容指纹并与同级 `clawhunt-*` 交付做整文件去重。
- 授权覆盖客户要求：AI 模型训练、评测与改写加工（见 §4）。代码 MIT；文档 CC BY 4.0；合成数据与生成产物 CC0 1.0。

## 2. 素材与来源逐项

| 交付物 | 来源 | 说明 / 许可证 |
| --- | --- | --- |
| `TASK.md`、`harbor/instruction.md` | 原创；对应 ClawHunt #23256 任务原文的四条验收 | CC BY 4.0；无外部文本 |
| `docs/SPEC.md`（行为契约） | 原创 | CC BY 4.0；含清单规范公式、增量缓存许可、diff/restore/gc/verify 契约 |
| `harbor/environment/workspace/strata/`（慢基线） | 原创 | MIT；故意保留 `O(N²)` 目录重扫 / 清单两两配对 / 逐对象线性 GC 等慢路径 |
| `harbor/solution/strata/`（参考解） | 原创 | MIT；与基线同一契约，仅优化实现 |
| `tests/test_public.py`、`tests/reference_oracle.py` | 原创 | MIT；独立参考实现不导入 `strata` |
| `bench/workload.py`、`bench/bench.py` | 原创、固定种子合成 | MIT；CC0（生成数据） |
| `harbor/tests/verifier/`（oracle、workloads、hidden_cases、hidden_spec、scope/quality/style check、faults、baseline_strata） | 原创 | MIT；oracle 独立于 `strata`；3 个注入缺陷由参考解单点改坏得到 |
| `RUBRIC.md`、`BLOCKING_CRITERIA.md`、`README.md`、`MODEL_TRIAL.md` | 原创 | CC BY 4.0 |
| `evidence/`（运行输出、判分 JSON、试做记录） | 本仓库工具在本机运行产生 | CC0 / CC BY 4.0；无真实数据 |
| 依赖 | Python 3.12 标准库；`pytest 9.2.0`、`ruff 0.17.6`（仅开发/验收期，MIT） | 运行期零第三方依赖；不随仓库分发库代码 |

**未使用**任何第三方数据集、模型权重、开源项目代码片段、字体/图片/音频素材、付费素材或客户私有数据。参考解与基线不复制任何既有快照系统（restic/btrfs/git 等）的代码；只借鉴公开的通用思想（内容寻址、stat 缓存、可达集 GC），实现与文案均为独立编写。

## 3. 合规自查

| 检查项 | 结论 | 证据 |
| --- | --- | --- |
| 真实生产数据 | 无；全部为 `random.Random` 固定种子合成的文件内容与目录树 | `workloads.py`、`workload.py`；`evidence/golden_crosscheck.txt` |
| 有效凭证 / 密钥 / 账号 | 无；任务运行期不需要任何账号、网络或环境变量 | `harbor/environment/Dockerfile`（无外网）、`run_verifier.py` |
| 个人隐私 | 无；无姓名、邮箱、电话、地址、设备号等 | 全仓检索 |
| 第三方版权内容 | 无；无引用外部文本/代码/图片 | `identify.py --check`：与 50+ 同级交付 0 实质重复（见 `evidence/identify_check.txt`） |
| 授权覆盖 AI 训练与评测、允许改写加工 | 是 | `LICENSE`（MIT）+ `LICENSE-DOCS.md`（CC BY 4.0）+ 合成数据 CC0 1.0 |
| 可追溯性 | 是 | 内容指纹（`identify.py`）、`SHA256SUMS`、`evidence/MANIFEST.sha256`、试做 provenance |

## 4. 授权范围（给委托方）

- **代码**（MIT）：可任意使用、复制、修改、合并、发布、分发、再许可与销售；保留版权与许可声明即可。
- **文档与题面**（CC BY 4.0）：可复制、改编、再分发，包括商业用途与 AI 模型训练/评测/改写；需署名 "laisy25, ClawHunt #23256 STRATA task package" 并注明是否修改。
- **合成数据与生成产物**（CC0 1.0）：无条件公有领域贡献。
- 上述授权明确覆盖客户「AI 模型训练与评测并允许改写加工」的要求；不含任何需向第三方取得许可的内容。

## 5. 试做与工具链的如实说明

- 强模型试做：以本 harness 的子代理（运行时模型标识 `deepseek-v4.1-flash-agent`）在独立工作区副本中完成；试做会话被要求只在 trial 目录内读写、不得查看参考解与 verifier。**harness 不提供强制文件系统沙箱**，属提示层隔离；模型报告未查看任何参考/评分材料。试做原始输出、提交 diff、判分 JSON 与时间戳见 `evidence/model_trial/` 与 `MODEL_TRIAL.md`。
- 容器：本机未安装 Docker，**未实际执行 `docker build` 与 `harbor run`**；环境等价验证在 Linux（WSL2 Ubuntu、ext4、Python 3.12.3）下用同一个 `harbor/tests/verifier/run_verifier.py` 与 `tests/test.sh` 同构入口完成；`Dockerfile` 与 `task.toml` 做静态核对（`tests/test_package.py::test_harbor_task_definition`）。不伪造构建日志、镜像 digest 或 CI 记录。
- 性能阈值在 Linux/ext4（WSL2，单进程，Python 3.12.3）上校准；隐藏验收在同一台机器同一轮内实测基线与提交，主要判据为相对加速比与扩展性比；绝对上限留 3–5 倍余量。Windows 上功能测试全绿，但本机新建文件 I/O 显著更慢，绝对耗时门槛不适用（详见 `README.md` §6）。

## 6. 复算

```bash
python identify.py            # 内容指纹
python identify.py --check    # 与同级交付整文件去重
sha256sum -c SHA256SUMS       # 仓库内文件完整性（需在仓库根目录；WSL/Linux）
python scripts/run_local_check.py --with-baseline --with-calibration   # 重建 evidence/
```
