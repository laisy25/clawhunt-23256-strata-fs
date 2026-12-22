# RUBRIC — STRATA 文件系统快照存储性能优化题（100 分制，可执行）

本 Rubric 的每一分都由 `harbor/tests/verifier/run_verifier.py` 自动计算，输出到 `/logs/verifier/rubric.json` 与 `reward.txt`。得分项与维度一一对应，**Blocking 项任一不过则 `resolved=false`、`reward=0`**。判定口径：`resolved = (BC-1..BC-5 全过) and (总分 ≥ 85)`；`reward = 1` 当且仅当 `resolved`。

**验收条 2（Rubric 覆盖代码质量 / 测试质量 / 修改范围 / 代码规范）显式映射**

| 验收条 2 要求的维度 | 本 Rubric 小节 | 分值 | 执行脚本 / 函数 | 输出字段 |
| --- | --- | --- | --- | --- |
| 代码质量 | §D（`D 代码质量 — 10 分`） | 10 | `quality_check.run_quality_checks` | `details.code_quality.checks` |
| 测试质量 | §E（`E 测试质量 — 10 分（Blocking 门槛，BC-5）`） | 10 | `run_verifier._test_quality` + `faults/` | `details.test_quality` |
| 修改范围 | §F（`F 修改范围 — 5 分（Blocking，BC-4）`） | 5 | `scope_check.check_scope` | `details.scope` |
| 代码规范 | §G（`G 代码规范 — 5 分`） | 5 | `style_check.run_style_checks` | `details.conventions.checks` |

（其余 60 分：正确性 35（BC-1）、性能 25（BC-2）、增量与去重一致性 10（BC-3）；总分 100。）

## A. 正确性 — 35 分（Blocking，BC-1）

全过得分，否则 0。`A = api_ok ∧ core_cases_ok ∧ public_tests_ok ∧ timing_outputs_ok`。

| 检查 | 执行函数 / 字段 | 计分 |
| --- | --- | --- |
| API 契约（导出、异常层级、配置不可变、构造/布局、snapshot/list/restore/diff/gc/verify 形状与错误类型） | `run_verifier._api_checks` → `details.api`（10 项） | 全部通过才计入 |
| 15 组隐藏手写/随机用例（空树、混合树、类型变化、符号链接、隔离、删除+GC、损坏检测、错误契约、清单契约、Unicode/深路径、大文件/空文件、diff 矩阵、3 种子随机 round、失败原子性、stats/list 一致性） | `hidden_cases.CORE_CASES` → `details.core_cases` | 全部通过才计入 |
| 公开测试 23 项 | `_public_tests` → `details.public`（`tests/test_public.py`，`-o addopts=` 隔离运行） | 全绿才计入 |
| 计时负载输出（7 次 pipeline：2 次基线 + 5 次候选；每次校验 id、manifest、增量 id、diff、restore 树、verify、删除+gc 计数、gc 后 verify） | `_run_pipeline` → `details.performance.solver_runs[*].checks` | 候选全部 `correct` 才计入 |

## B. 性能 — 25 分（Blocking 闸门，BC-2）

隐藏负载：`TIMING_FILES=5000` 文件、约 5 MB 合成内容、`TIMING_DIRS=36`、含空目录与符号链接；基线种子 `(23256, 90417)`、候选中子 `(23256, 90417, 55301)`；每次 pipeline 依次测 `full` / `incremental` / `diff` / `restore` / `verify` / `gc`，`total` 为六阶段之和。基线取 2 次中位、候选取 3 次中位（`statistics.median`），`speedup = baseline_median / solver_median`。扩展性：`full` 单独在 2,000 与 6,000 文件上计时（基线 1 种子、候选 2 种子），`ratio = median(large) / median(small)`。

**闸门（全过才计分，否则 0）**

| 闸门 | 条件 | 执行字段 |
| --- | --- | --- |
| B1 全量快照 | `speedup(full) ≥ 4.0` 且 `solver_median(full) ≤ 2.5 s` | `gates.full` |
| B2 增量快照 | `speedup(incremental) ≥ 10.0` 且 `solver_median(incremental) ≤ 0.8 s` 且 `incremental / full ≤ 0.35` | `gates.incremental`, `incremental_ratio` |
| B3 diff | `speedup(diff) ≥ 8.0` 且 `solver_median(diff) ≤ 0.8 s` | `gates.diff` |
| B4 gc | `speedup(gc) ≥ 5.0` 且 `solver_median(gc) ≤ 0.8 s` | `gates.gc` |
| B5 restore | `solver_median(restore) ≤ 2.5 s`（I/O 主导，不设加速比） | `gates.restore` |
| B6 合计 | `speedup(total) ≥ 6.0` 且 `solver_median(total) ≤ 6.0 s` | `gates.total` |
| B7 扩展性 | `solver scaling ratio ≤ 5.0`（2,000→6,000 文件，3× 规模） | `gates.scaling` |

**得分**：闸门全过得 12 分；再加非阻塞加分：`full ≥ 5×` +3、`full ≥ 7×` +2、`incremental ≥ 20×` +3、`diff ≥ 15×` +2、`total ≥ 8×` +3；上限 25。`B = 0` 若任一闸门不过、候选输出不正确或基线自检失败。

## C. 增量与去重一致性 — 10 分（Blocking，BC-3）

全过得分，否则 0。8 组针对性用例（`hidden_cases.INCREMENTAL_CASES` → `details.incremental_cases`）：

| 用例 | 关键断言 |
| --- | --- |
| `same_size_edit` | 同大小改写后快照 id == oracle；`diff.modified == ["f.bin"]`；旧/新快照分别恢复出旧/新内容；blobs == 2 |
| `touch_only` | 仅 mtime 变化 → id 变化且 == oracle；diff 四类全空；不产生新对象 |
| `mode_change` | chmod 后 id == oracle、diff.modified == `["a.txt"]`、恢复后 mode/mtime 与记录一致 |
| `cross_source_isolation` | 两个不同源目录、相对路径/大小/mtime 相同但内容不同 → 各自 id 正确、恢复内容不串；再次快照源 A 并改写后仍正确 |
| `incremental_mixed_round` | 同大小/不同大小改写 + 增/删/改名 + 空目录增删 + 符号链接替换 + chmod 混合两轮；id/diff/restore 逐项对 oracle |
| `idempotent_and_roundtrip` | 同一树再快照 → 同 id、清单字节不变、对象集不变、list 仍 1 行；restore→再快照同 id |
| `dedup_and_gc_after_delete` | 对象集精确等于唯一内容集；删除中间快照 gc 不释放；删除最早快照 gc 精确释放独占对象、保留共享对象；全部删除后 gc 清空且 verify ok |
| `dir_only_changes` | 仅空目录增删 → 新 id == oracle、manifest.dirs 一致、叶 diff 为空、恢复目录结构一致 |

## D. 代码质量 — 10 分

`quality_check.run_quality_checks(sources, module)` → `details.code_quality.checks`，仅统计 `strata/**/*.py`：

| 检查 | 权重 | 判定 |
| --- | --- | --- |
| `function_length` | 2.0 | 所有函数 ≤ 80 行 |
| `module_length` | 1.0 | 所有模块 ≤ 900 行 |
| `nesting_depth` | 1.5 | 控制流嵌套 ≤ 4 |
| `clean_code` | 1.5 | 无 `print`/`eval`/`exec`/`compile`/`__import__`/`input`/`breakpoint`/`pdb`/TODO/FIXME/XXX/HACK |
| `exception_hygiene` | 1.0 | 无裸 `except:`、无吞掉 `Exception`/`BaseException` 的空 handler |
| `api_docs_types` | 2.0 | 导出齐全；`SnapshotStore`/`StoreConfig` 与 8 个公开方法有 docstring；公开方法有返回注解，`snapshot` 有 `source`/`label` 注解，`StoreConfig.root` 有注解；`StoreConfig` 不可变 |
| `no_global_state` | 1.0 | 无 `global`、无模块级可变容器（`UPPER_CASE` 常量与 `__all__` 除外） |

## E. 测试质量 — 10 分（Blocking 门槛，BC-5）

`_test_quality` → `details.test_quality`。对 `tests/test_optimized.py`：

| 项 | 分值 | 判定 |
| --- | --- | --- |
| 存在、可解析、在候选提交上通过（`pytest tests/test_optimized.py -q`） | 4 | 否则 0 分且 BC-5 失败 |
| 结构 | +2 | ≥ 4 个 `test_*` 函数且 ≥ 10 个 `assert` |
| 缺陷捕获 | +4 | 把候选 `strata/` 替换为 3 个注入缺陷后重跑该测试文件；捕获 ≥2 个 +4（捕获 1 个 +2） |

**BC-5 要求**：通过 且 捕获 ≥2/3。参考解捕获 3/3 → `test_quality=10` 且 BC-5 通过；校准变体 `semantic_fault` 捕获 0/3（参考测试在故障提交上不通过）→ `test_quality=0` 且 BC-5 失败。注入缺陷（基于参考解单点改坏，见 `harbor/tests/verifier/faults/`）：

| 缺陷 | 改坏点 | 设计意图 |
| --- | --- | --- |
| `fault_stale_size_cache` | `_cache_hit` 忽略 `mtime_ns` | 同大小改写被误判"未变"→ 新快照丢更新 |
| `fault_gc_latest_only` | `_referenced_blobs` 只看最新快照 | 旧快照仍有独有对象时 `gc` 误删 |
| `fault_restore_no_metadata` | `restore` 不 `chmod`/`utime` | 恢复后 mode/mtime 丢失、round-trip id 改变 |

## F. 修改范围 — 5 分（Blocking，BC-4）

`scope_check.check_scope` → `details.scope`：受保护文件（9 个）SHA-256 不变；仅允许 `strata/**`（仅 `.py`）与 `tests/test_optimized.py`；无越界/缺失文件；`strata/` 内只允许白名单标准库导入；禁止 `eval/exec/compile/__import__/input/breakpoint` 与 `os.system/popen/fork/exec*/spawn*/kill/chdir` 调用；无语法错误/通配导入。全过 5 分，否则 0 且 BC-4 失败。

## G. 代码规范 — 5 分

`style_check.run_style_checks(sources)` → `details.conventions.checks`：行宽 ≤100、无 tab/行尾空格/缺末尾换行、模块 docstring、函数 `snake_case`/类 `PascalCase`、import 置顶且无通配；每项 1 分，按通过项计分。

## 总对照表（阈值 — 执行函数/字段 — 实测 — 样本量）

环境：WSL2 Ubuntu、ext4、Python 3.12.3、单进程、`pytest 9.2.0`、`ruff 0.17.6`；数据来自 `evidence/verifier_reference.json`、`evidence/verifier_baseline.json`。

| 指标 | 阈值 / 字段 | 基线（未改） | 参考解 | 样本量 |
| --- | --- | --- | --- | --- |
| 总分 / resolved | `rubric_score ≥ 85` 且 BC 全过；`reward` | **65.00 / false / 0** | **100.00 / true / 1** | 各 1 次完整 verifier |
| 全量快照 | `gates.full`：≥4.0× 且 ≤2.5 s | 4.327 s（1×） | **0.488 s（8.87×）** | 基线 2 种子、候选 3 种子，中位 |
| 增量快照 | `gates.incremental`：≥10×、≤0.8 s、≤0.35×full | 8.280 s（1×） | **0.102 s（81.03×，0.209×full）** | 同上 |
| diff | `gates.diff`：≥8× 且 ≤0.8 s | 1.537 s（1×） | **0.059 s（26.09×）** | 同上 |
| restore | `gates.restore`：≤2.5 s | 0.460 s | **0.446 s（1.03×）** | 同上；I/O 主导，仅设上限 |
| verify | 不计分（仅正确性） | 0.148 s | **0.137 s** | 同上 |
| gc | `gates.gc`：≥5× 且 ≤0.8 s | 0.235 s（1×） | **0.033 s（7.17×）** | 同上 |
| 六阶段合计 | `gates.total`：≥6× 且 ≤6.0 s | 14.986 s（1×） | **1.259 s（11.91×）** | 同上 |
| 扩展性 2k→6k | `gates.scaling`：≤5.0 | **7.587×**（超线性） | **2.946×**（线性） | 基线 1 种子、候选 2 种子，各规模取中位 |
| 注入缺陷捕获 | BC-5：≥2/3 | 0/3（无测试文件） | **3/3** | 3 个缺陷 × 1 次 |
| 代码质量 / 规范 | D ≤10 / G ≤5 | 10.0 / 5.0 | **10.0 / 5.0** | AST + 运行时探测 |
| 强模型试做（DeepSeek V4.1 Flash） | 总分 / resolved / reward | — | **100.00 / true / 1**（全量 13.41×、增量 159.06×、diff 545.73×、gc 35.76×、合计 18.76×；扩展 3.324×；3/3 缺陷；14 函数/115 断言） | 1 次完整 verifier（`evidence/model_trial/verifier_result.json`） |

**校准变体（全部 `reward=0`，见 `evidence/calibration.md`）**

| 变体 | 总分 | 失败闸门 | 说明 |
| --- | --- | --- | --- |
| `weak_tests` | 94.00 | BC-5（test_quality） | 参考解 + 1 个只断言 id 长度的测试；不抓缺陷 → `reward=0` |
| `scope_violation` | 95.00 | BC-4（scope） | 参考解 + 改受保护 `pyproject.toml` 一行 → `reward=0` |
| `semantic_fault` | 45.00 | BC-1、BC-3、BC-5 | 参考解换成 `fault_gc_latest_only`：6 项隐藏检查失败、参考测试不通过 → `reward=0` |
| `no_tests` | 90.00 | BC-5（test_quality） | 参考解去掉 `tests/test_optimized.py` → `reward=0` |

## 评分口径与反作弊说明

- **相对计时**：基线与候选在同一台机器、同一轮、同一盘符下各自建树与计时；不依赖特定 CPU 主频，因此加速比可跨机器复现。绝对上限按 Linux 实测留 3–5 倍余量（如 `full` 参考 0.49 s / 上限 2.5 s）。
- **独立 oracle**：`hidden_cases` 与 `_run_pipeline` 的期望值全部由 `oracle.py` 直接遍历真实目录、按 `SPEC.md` 公式重算；oracle 不导入 `strata`，隐藏用例与候选实现不共享代码。
- **反作弊**：`scope_check` 校验受保护文件哈希与导入/调用白名单（禁 `sys`、`subprocess`、`socket`、`ctypes`、`importlib`、`pickle`、`os.chdir` 等）；候选写 `tests/test_optimized.py` 之外的文件、改测试/bench/SPEC/清单布局、或调用越界能力都会令 BC-4 失败并归零。清单/对象由 verifier 直接读/篡改验证（`verify` 损坏检测、孤儿对象、清单 mode 篡改、坏 JSON）。
- **不硬编码作弊面**：隐藏种子 `23256/90417/55301`、隐藏规模 5,000 与缩放 2,000/6,000 与公开 bench 的 2,000/3,000 不同；隐藏用例覆盖公开测试未覆盖的边界（同大小改写、跨源同 size/mtime、mtime-only、mode、空目录-only、清单篡改、`gc` 保留旧快照、`restore→snapshot` 同 id、FIFO 失败原子性）。
- **可复跑**：`python scripts/run_local_check.py --with-baseline --with-calibration` 重建全部证据（约 8 分钟）；`evidence/verifier_reference.json` 等为原始输出。
