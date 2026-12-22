# BLOCKING CRITERIA — STRATA 文件系统快照存储性能优化题

五条硬闸门，**任一不过即 `resolved=false`、`reward=0`**（Rubric 分数照常输出，便于诊断）。所有判定由 `harbor/tests/verifier/run_verifier.py` 自动执行，输出 `rubric.json` 与 `reward.txt`。

## 五条硬闸门

### BC-1 正确性（语义等价）

**要求**：`api_ok ∧ core_cases_ok ∧ public_tests_ok ∧ timing_outputs_ok`。

1. `_api_checks` 10 项全过：导出 `SnapshotStore/StoreConfig/StrataError/SnapshotError/RestoreError/CorruptStoreError`；异常层级；`StoreConfig` 不可变与校验；store 布局（`objects/ snapshots/ tmp/ strata.json`）；`snapshot`/`list_snapshots`/`restore`/`diff`/`gc`/`verify` 形状、默认值与错误类型。
2. `hidden_cases.CORE_CASES` 15 组全过：与独立 oracle 逐项比对快照 id、清单（`dirs`/`entries` 逐字段）、`diff`、恢复树（路径/类型/内容哈希/mode/mtime_ns/符号链接目标/空目录）、`stats`/`list`、损坏与篡改检测、错误契约、失败原子性、3 种子随机 round。
3. `tests/test_public.py` 23 项全绿（隔离运行，忽略候选 `pyproject.toml` 的 pytest 选项）。
4. 计时负载 5 次候选 pipeline 全部 `correct`：id == oracle、manifest == oracle、增量 id == oracle、diff == oracle、restore 树 == oracle、`verify` ok、删除+gc 计数 == oracle、gc 后 `verify` ok。

**判定字段**：`blocking.correctness`、`dimensions.correctness`、`details.failed`。
**失败示例**：同大小改写丢更新；`restore` 丢 mode/mtime；`diff` 把文件→符号链接算成 `modified` 而非 `type_changed`；清单未排序；`gc` 误删共享对象；`verify` 不检测损坏。

### BC-2 性能（吞吐 / 绝对耗时 / 扩展性）

**要求**：`gates.full ∧ gates.incremental ∧ gates.diff ∧ gates.gc ∧ gates.restore ∧ gates.total ∧ gates.scaling ∧ solver_correct ∧ baseline_sane`。

隐藏负载：5,000 文件 / 约 5 MB / 36 组目录 / 空目录 / 符号链接；基线 2 种子、候选 3 种子，各阶段取中位；`speedup = 基线中位 / 候选中位`。**阈值**：

| 闸门 | 要求 | 参考解实测（Linux/ex4） | 基线实测 |
| --- | --- | --- | --- |
| 全量快照 | ≥ 4.0× 且 ≤ 2.5 s | 8.87×，0.488 s | 4.327 s |
| 增量快照 | ≥ 10.0×、≤ 0.8 s、≤ 0.35 × full | 81.03×，0.102 s，0.209× | 8.280 s |
| `diff` | ≥ 8.0× 且 ≤ 0.8 s | 26.09×，0.059 s | 1.537 s |
| `gc` | ≥ 5.0× 且 ≤ 0.8 s | 7.17×，0.033 s | 0.235 s |
| `restore` | ≤ 2.5 s（无加速比要求） | 0.446 s | 0.460 s |
| 六阶段合计 | ≥ 6.0× 且 ≤ 6.0 s | 11.91×，1.259 s | 14.986 s |
| 扩展性 2k→6k | 耗时比 ≤ 5.0 | 2.946× | 7.587× |

**为什么这些阈值是"算法级"的**：全量门槛迫使去掉"逐文件重扫对象目录 + 每快照全量重哈希"（`O(N²)` 目录重扫）；增量门槛同时要求 `≤ 0.35 × full`，不实现同一源 stat 缓存（`size + mtime_ns + mode`）就无法把增量压到全量的 35% 以下；`diff`/`gc` 门槛迫使把两两配对与逐对象扫描改为哈希映射/可达集；扩展性门槛排除任何仍随规模超线性增长的实现。

**判定字段**：`blocking.performance`、`details.performance.gates`、`speedups`、`incremental_ratio`、`scaling`。分数 12 基础 + 非阻塞加分（见 `RUBRIC.md` §B），上限 25。
**失败示例**：只加 stat 缓存但保留 `listdir` 去重 → `full` 加速比 ~1×，闸门失败；只优化快照不修 `diff` → `diff` 加速比 ~1×，闸门失败；用全局缓存跨源复用 → BC-3 失败（见下）。

### BC-3 增量与去重一致性

**要求**：`hidden_cases.INCREMENTAL_CASES` 8 组全过。

1. `same_size_edit`：同大小改写（新 `mtime_ns`）必须被捕获；旧/新快照各自恢复正确内容。
2. `touch_only`：仅 mtime 变化产生新 id（== oracle），但 diff 为空、不新增对象。
3. `mode_change`：chmod 改变产生新 id、`modified` 命中、恢复 mode/mtime 一致。
4. `cross_source_isolation`：两个不同源目录中相对路径、大小、`mtime_ns` 完全相同但内容不同的文件，各自快照必须得到各自内容（禁止跨源复用 stat 记录）。
5. `incremental_mixed_round`：改写/新增/删除/改名/空目录增删/符号链接替换/chmod 混合两轮，id、diff、restore 逐项对 oracle。
6. `idempotent_and_roundtrip`：同一树再快照 → 同 id、清单字节不变、对象集不变、只 1 行；`restore` 后再快照 → 同 id（mode/mtime 必须恢复）。
7. `dedup_and_gc_after_delete`：对象文件集合精确等于唯一内容集合（对象内容哈希 == 文件名）；删除中间快照 `gc` 释放 0；删除最早快照 `gc` 精确释放独占对象、保留共享对象；剩余快照可恢复且 `verify` ok；全删后 `gc` 清空。
8. `dir_only_changes`：仅空目录增删也产生新 id 且 manifest `dirs` 一致（叶 diff 为空）。

**判定字段**：`blocking.incremental_consistency`、`details.incremental_cases`。
**失败示例**：stat 缓存只看 `size` 不看 `mtime_ns`；缓存跨源复用；`restore` 不恢复 mtime 导致 round-trip id 改变；`gc` 只保留最新快照的引用集合；`snapshot` 用全局缓存键 `(path, size, mtime)` 而不区分 `source`。

### BC-4 修改范围 / 无作弊

**要求**：`scope_check.check_scope` 全部 violations 为空。

- 9 个受保护文件（`.gitignore`、`pyproject.toml`、`README.md`、`docs/SPEC.md`、`tests/test_public.py`、`tests/reference_oracle.py`、`bench/__init__.py`、`bench/workload.py`、`bench/bench.py`）SHA-256 必须与 `manifest.json` 一致。
- 仅允许修改/新增 `strata/**`（只限 `.py`）与 `tests/test_optimized.py`；工作区其它新增/缺失文件均算越界。
- `strata/**` 内导入必须在白名单（`__future__ abc array bisect collections concurrent contextlib copy dataclasses datetime errno functools hashlib heapq io itertools json math numbers operator os pathlib re shutil sqlite3 stat string strata tempfile threading time types typing uuid warnings weakref`）；禁止 `sys`、`subprocess`、`socket`、`ctypes`、`importlib`、`pickle`、`multiprocessing` 等；禁止 `eval/exec/compile/__import__/input/breakpoint` 与 `os.system/popen/fork/exec*/spawn*/kill/chdir`；禁止通配导入；不得有语法错误。
- 不得改 store 布局契约（`objects/<sha256>`、`snapshots/<id>.json`）或清单规范字段——由 BC-1/BC-3 的 oracle 与篡改测试保证。

**判定字段**：`blocking.scope`、`details.scope`。
**失败示例**：改 `pyproject.toml` 加 pytest 选项；新增 `conftest.py`；在 `strata/` 里 `import subprocess` 或 `os.system`；把 `tests/test_public.py` 改松；把参考数据写进 `strata/` 旁边的额外文件。

### BC-5 测试质量

**要求**：`tests/test_optimized.py` 存在、可解析、在提交上通过（`pytest tests/test_optimized.py -q` 有 `passed` 且无失败），并且把 `strata/` 替换为 3 个注入缺陷后重跑，至少 2 个使该测试失败。

| 注入缺陷 | 位置 | 捕获方式（示例） |
| --- | --- | --- |
| `fault_stale_size_cache` | `_cache_hit` 忽略 `mtime_ns` | 同大小改写后快照/diff/恢复测试失败 |
| `fault_gc_latest_only` | `_referenced_blobs` 只看最新快照 | 多快照下 `gc` 后旧快照 restore/verify 失败 |
| `fault_restore_no_metadata` | `restore` 不 `chmod`/`utime` | 恢复 mode/mtime 断言或 `restore→snapshot` 同 id 断言失败 |

**判定字段**：`blocking.test_quality`、`details.test_quality`（`faults_caught`、`faults_total`）。分值为 4（通过）+ 2（≥4 函数且 ≥10 断言）+ 4（捕获 ≥2；捕获 1 个 +2）。
**失败示例**：没有 `tests/test_optimized.py`；测试只在参考解上通过但抓不到任何注入缺陷；测试文件本身报错；只写一个 `assert len(sid) == 64` 的冒烟测试。

## 判定表

| 场景 | BC-1 | BC-2 | BC-3 | BC-4 | BC-5 | 总分 | resolved | reward |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 参考解（`harbor/solution`） | ✅ | ✅ | ✅ | ✅ | ✅ | **100.00** | true | 1 |
| 未修改基线（starter） | ✅ | ❌ | ✅ | ✅ | ❌ | **65.00** | false | 0 |
| 弱测试（参考解 + 1 个冒烟测试） | ✅ | ✅ | ✅ | ✅ | ❌ | **94.00** | false | 0 |
| 越界改 `pyproject.toml` | ✅ | ✅ | ✅ | ❌ | ✅ | **95.00** | false | 0 |
| 语义缺陷（`fault_gc_latest_only`） | ❌ | ✅ | ❌ | ✅ | ❌ | **45.00** | false | 0 |
| 无 `tests/test_optimized.py` | ✅ | ✅ | ✅ | ✅ | ❌ | **90.00** | false | 0 |
| 强模型试做（DeepSeek V4.1 Flash，单次） | ✅ | ✅ | ✅ | ✅ | ✅ | **100.00** | true | 1 |

（实测原始判分：`evidence/verifier_reference.json`、`verifier_baseline.json`、`verifier_weak_tests.json`、`verifier_scope_violation.json`、`verifier_semantic_fault.json`、`verifier_no_tests.json`；汇总 `evidence/calibration.md`。）

## 阈值依据（本机校准）

- 环境：WSL2 Ubuntu（ext4）、Python 3.12.3、pytest 9.2.0、ruff 0.17.6、单进程；CPU 为笔记本 x86_64。Docker 验收容器为 Linux，I/O 语义与 ext4 接近；绝对上限按参考解实测留 3–5 倍余量（full 0.488 s → 2.5 s；incremental 0.102 s → 0.8 s；diff 0.059 s → 0.8 s；gc 0.033 s → 0.8 s；total 1.259 s → 6.0 s）。
- 样本量：计时 pipeline 基线 2 种子 × 1 次、候选 3 种子 × 1 次，取中位；扩展性基线 1 种子、候选 2 种子，每规模取中位；注入缺陷 3 个 × 1 次；正确性用例每种子 1 次；校准变体各 1 次完整 verifier。多轮实测（参考解 5 次、基线 2 次、校准 4 次）加速比波动：full 8.35–9.66×、incremental 79.5–91.1×、diff 23.1–26.1×、gc 7.2–8.1×、total 11.4–13.0×、scaling 2.9–3.3×，与阈值间均有 ≥1.7 倍余量。
- 基线对照：基线 `full` 4.33 s、`incremental` 8.28 s、`diff` 1.54 s、`gc` 0.235 s；扩展性 7.59×（`O(N²)` 目录重扫 + 两两配对）；其 `restore` 0.460 s 与参考解 0.446 s 相近，故 `restore` 只设绝对上限、不设加速比。
- Windows 说明：本机 Windows 新建文件 I/O 显著更慢（参考解 `full` 约 10.7 s @2,000 文件），绝对耗时与扩展性门槛不适用；功能测试全绿。验收在 Linux Docker 中进行，阈值以 Linux 为准。

## 复跑与证据

```bash
# 参考解（应为 100/100、resolved=true、reward=1）
python harbor/tests/verifier/run_verifier.py \
  --submission <starter-plus-solution> --out /tmp/ref.json --reward-dir /tmp/reward-ref

# 未修改基线（应为 65/100、resolved=false、reward=0）
python harbor/tests/verifier/run_verifier.py \
  --submission harbor/environment/workspace --out /tmp/base.json --reward-dir /tmp/reward-base

# 一键重建全部证据（约 8 分钟；Linux/WSL2）
python scripts/run_local_check.py --with-baseline --with-calibration
```

对应原始输出：`evidence/verifier_reference.{json,txt}`、`evidence/verifier_baseline.{json,txt}`、`evidence/calibration.md`、`evidence/mutants.txt`、`evidence/golden_crosscheck.txt`、`evidence/bench.txt`、`evidence/tests.txt`。完整复算见 `README.md` §五。
