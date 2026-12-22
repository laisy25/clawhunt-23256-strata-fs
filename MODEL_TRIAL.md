# 强模型试做结果 — STRATA（ClawHunt #23256）

Acceptance 3 要求「附至少一个主流强模型试做结果（输出与判分）」。本文件记录一次**单模型、单次、盲做**的试做：模型只见题面、starter、`docs/SPEC.md`、公开测试与 bench，不见参考解与隐藏 verifier；试做完成后由隐藏 verifier 判分。

## 1. 试做设置

| 项 | 内容 |
| --- | --- |
| 模型 | **DeepSeek V4.1 Flash**（DSH 子代理运行时模型标识 `deepseek-v4.1-flash-agent`） |
| 形式 | 独立子代理、单次试做、无重试、无多模型对比 |
| 时间 | 2026-12-22 22:06:31 – 22:20（Asia/Shanghai），约 **14 分钟**（报告自记；子代理上限给 25 分钟） |
| 工作区 | `tmp/model-trial-23256/workspace`（starter 副本；只有 `strata/**` 与新增 `tests/test_optimized.py` 被改） |
| 题面 | `harbor/instruction.md`（= `TASK.md`）；另给 `docs/SPEC.md`、公开测试、`bench/` |
| 隔离 | 提示层隔离：要求只在 trial 目录读写、不得查看 `deliveries/`/`clawhunt-mcp/`/`state/`。**harness 不提供强制文件系统沙箱**，故不能声称强制隔离；模型报告自述未查看参考解/verifier，且其实现结构与参考解明显独立（新增 `strata/cache.py`、`index/sources.json`、迭代式扫描、快速规范序列化、归并 diff、清单 stat 缓存）。 |
| 试做环境 | Windows 11 x64 / Python 3.14.0 / pytest 9.2.0 / ruff 0.17.6 |
| 判分环境 | WSL2 Ubuntu（ext4）/ Python 3.12.3；用 `harbor/tests/verifier/run_verifier.py` 对提交副本判分；基线与候选同机同轮计时 |
| 原始材料 | `evidence/model_trial/`：`prompt.md`、`report.md`（试做者自写报告）、`provenance.txt`、`submission/`（`strata/`、`test_optimized.py`、`trial.diff`、`MANIFEST.sha256`）、`verifier_result.json`、`verifier_summary.txt`、`reward.txt`、`SHA256SUMS`。验算：`cd evidence/model_trial && sha256sum -c SHA256SUMS`（逐文件 SHA-256；`provenance.txt` 另列关键文件哈希与时间线）。 |

## 2. 试做者做了什么（摘要，详见 `evidence/model_trial/report.md`）

- **`strata/store.py`（重写，644 行）**：`snapshot` 每次只 `scandir(objects/)` 一次（取代每文件 `listdir`）、每文件至多读/哈希一次；`diff` 对两份已排序清单做单趟归并 `O(N)`；`gc` 先由全部清单建引用 `set` 再单趟扫对象；`restore` 按 `dirs` 顺序 `os.mkdir`、整块读写对象、先 `utime` 后 `chmod`；`verify` 始终重读磁盘校验。
- **新增 `strata/cache.py`**：有界（8 份）清单缓存（键 `(size, mtime_ns, ctime_ns, ino)`）+ `index/sources.json` 同源提示；缺失/损坏/陈旧自动回退扫描 `snapshots/`；删除 `index/` 后仍正确。
- **`strata/manifest.py`**：与 `json.dumps(sort_keys, ensure_ascii=False)` 逐字节一致的直接序列化（约 2× 快）；单趟校验；紧凑清单落盘。
- **`strata/tree.py`**：迭代 `os.scandir` + `DirEntry.stat(follow_symlinks=False)`，末尾统一排序。
- **增量策略**：只复用 `source` 解析路径相同的有效快照；命中要求 `(size, mtime_ns, mode)` 一致且对象存在；目录/符号链接始终全量扫描；幂等不改写清单/label/对象。
- **新增 `tests/test_optimized.py`**：14 个测试函数、115 个断言，覆盖同大小改写、mode、mtime-only、跨源同 stat、增删改名/目录、文件↔目录、去重+gc（共享/独占/孤儿/三快照）、恢复 mode/mtime/符号链接/round-trip、verify 对象与清单损坏、幂等、删除 `index/` 后增量、缓存命中对象缺失修复、restore 重叠/非空目标等。

试做者自检（Windows）：`python -m pytest -q` → **34 passed, 3 skipped**（23 公开 + 14 新增；3 个符号链接用例因本机无权限跳过）；`ruff check strata tests/test_optimized.py` 通过。

试做者自测 bench（Windows、2,000 文件，**仅作参考**；Windows 新建/打开文件约 2–4 ms，全量快照与 restore 被 I/O 主导）：全量 17.48→10.63 s（1.64×）、增量 4.18→0.65 s（6.4×）、diff 0.344→0.0014 s（~246×）、gc 0.133→0.031 s（4.3×）；restore 9.33→9.43 s（噪声内）；合计 32.22→21.56 s（1.49×）。其报告如实标注：**5,000 文件 bench 与 2k→6k 扩展性未在 Windows 实测**（由线性复杂度论证预期），最终由 Linux 隐藏 verifier 实测验证。

## 3. 隐藏 verifier 判分（权威）

对试做提交（`evidence/model_trial/submission/`）在 Linux/WSL2 下运行隐藏 verifier，一次通过：

| 维度 / 闸门 | 结果 |
| --- | --- |
| **总分 / resolved / reward** | **100.00 / 100、resolved=true、reward=1** |
| BC-1 正确性 | ✅ API 10 项 + 15 组核心用例 + 23 公开测试 + 计时输出全部通过 |
| BC-2 性能 | ✅ 7 个闸门全过 |
| BC-3 增量与去重一致性 | ✅ 8 组全过 |
| BC-4 修改范围 | ✅ 0 violations（受保护文件哈希不变、无越界、导入/调用合规） |
| BC-5 测试质量 | ✅ 通过、14 函数/115 断言、**3/3 注入缺陷捕获** |
| 代码质量 / 规范 | 10.0 / 10、5.0 / 5 |

**性能实测（5,000 文件隐藏负载；基线 2 种子、候选 3 种子取中位；同一 Linux 轮次）**

| 阶段 | 基线 | 试做提交 | 加速比 | 闸门 |
| --- | --- | --- | --- | --- |
| 全量快照 | 5.193 s | **0.387 s** | **13.41×** | ≥4.0×、≤2.5 s |
| 增量快照 | 9.796 s | **0.062 s** | **159.06×** | ≥10×、≤0.8 s、≤0.35×full（实测 0.159×） |
| diff | 1.475 s | **0.0027 s** | **545.73×** | ≥8×、≤0.8 s |
| restore | 0.520 s | **0.366 s** | 1.42× | ≤2.5 s |
| gc | 0.252 s | **0.0071 s** | **35.76×** | ≥5×、≤0.8 s |
| 六阶段合计 | 17.441 s | **0.930 s** | **18.76×** | ≥6×、≤6.0 s |
| 扩展性 2k→6k | 7.315× | **3.324×** | — | ≤5.0× |

（`evidence/model_trial/verifier_result.json`、`verifier_summary.txt`；判分耗时 59.75 s。）

**观察**：
- 试做解在 `full`（13.41×）与 `diff`（545×）上优于参考解（8.87× / 26.09×）：它把 `diff` 做成已排序清单的归并（参考解用字典映射，两者都是 `O(N)`；归并常数更小、且命中清单缓存），并用 `index/sources.json` 避免每次扫描全部清单；`full` 的额外收益来自快速规范序列化与一次 `scandir(objects/)`。
- 两者都通过了全部 5 条 BC 与 8 组增量一致性用例；说明验收口径可被**不同实现路径**满足，不是照着参考解写的。
- 试做者报告的两条风险（Windows 上 5,000 文件与扩展性未实测、符号链接本地不可测）在 Linux 隐藏 verifier 中均得到实测并通过；`index/` 缓存删除后仍正确（其测试与隐藏用例 `cross_source_isolation` 均覆盖跨源/无缓存路径）。
- 试做者自述的 `tests/test_public.py:8 I001` 告警来自事后以默认配置运行 ruff；交付仓库中 `pyproject.toml` 配置下 `ruff check strata tests` 为 `All checks passed`（该告警不影响评分；`style_check` 只检查 `strata/**`）。

## 4. 局限与如实说明

- **单模型单次**：只做了 DeepSeek V4.1 Flash 一次试做，没有多模型横向对比或重复采样；成功率不能由一次推得。
- **隔离强度**：见 §1；harness 子代理没有强制文件系统沙箱，隔离靠提示与独立目录，属如实声明的弱隔离。
- **时间与硬件**：试做在 Windows（慢 I/O）上开发，未在试做环境跑 5,000 文件 bench；性能判分在 Linux/WSL2 完成（与 Docker 验收同为 Linux/ext4 语义，但非容器内实跑）。
- **无底层 API 锚点**：DSH harness 不向子代理/任务暴露底层模型 API 的 request id 或精确构建号，无法附 API 调用记录/网关截图；以运行时模型标识、试做目录、时间戳与全部提交/判分文件 SHA-256 作可核验锚点（`evidence/model_trial/provenance.txt`）。
- **试做者报告与最终交付的差异**：试做完成后，交付仓库对受保护文件 `tests/test_public.py` 补了一个 import 分组空行（不影响语义/测试）并重建 `manifest.json`；试做提交只含 `strata/**` 与 `tests/test_optimized.py`，与最终 starter 叠加可复现同一判分。
- **原始产物清单**：`prompt.md` 为发送给子代理的 prompt 原文；`report.md` 为试做者自写报告原文；`verifier_result.json` 为隐藏 verifier 的原始 JSON 输出；`verifier_summary.txt` 是从该 JSON 提取的摘要；`submission/trial.diff` 是相对 starter 的完整 diff；完整 CLI stdout 未单独落盘（可用 §5 命令复跑复现）。

## 5. 复现

```bash
# 把试做提交叠加到 starter，再跑隐藏 verifier（Linux/WSL2）
rm -rf /tmp/trial-sub && cp -r harbor/environment/workspace /tmp/trial-sub
cp -r evidence/model_trial/submission/strata/. /tmp/trial-sub/strata/
cp evidence/model_trial/submission/test_optimized.py /tmp/trial-sub/tests/test_optimized.py
python harbor/tests/verifier/run_verifier.py --submission /tmp/trial-sub \
  --out /tmp/trial.json --reward-dir /tmp/trial-reward
# 期望：rubric=100.00/100 resolved=True reward=1，3/3 faults caught
```
