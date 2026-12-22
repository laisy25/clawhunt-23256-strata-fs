# STRATA 性能优化试做报告（trial 23256）

- 角色：solver（单次独立试做）
- 工作目录：`C:/Users/36315/Documents/deepseek-harness/default-workspace/tmp/model-trial-23256`
- 开始时间：2026-12-22 22:06:31（Asia/Shanghai）
- 结束时间：2026-12-22 22:20（Asia/Shanghai），约 14 分钟
- 环境：Windows 11 / Python 3.14.0 / pytest 9.2.0 / ruff 0.17.6（验收环境为 Linux + Python 3.12）
- 修改范围：仅 `workspace/strata/{manifest,tree,store}.py`（重写）、新增 `workspace/strata/cache.py`、新增 `workspace/tests/test_optimized.py`；受保护文件未改动；工作区无越界文件（`.pytest_cache`/`.ruff_cache`/`__pycache__` 已清理）。

## 1. 改动摘要

保持公开 API、清单 JSON 字段、`objects/<sha256>` / `snapshots/<id>.json` 布局、`strata.json` 标记、错误契约与 `StoreConfig` 不变。

| 文件 | 改动 |
| --- | --- |
| `strata/store.py`（644 行） | 重写 `SnapshotStore` 热路径：`snapshot` 每次仅 `scandir` 一次 `objects/`（取代每文件 `os.listdir`），每文件最多读/哈希一次；`diff` 改为两份已排序清单的单趟归并（O(N)）；`gc` 先由全部清单构建引用 `set` 再单趟扫 `objects/`；`restore` 按 `dirs` 顺序直接 `os.mkdir`（仅异常时回退 `makedirs`）、对象整块读出/写入（不再 1 KiB 循环）、先 `utime` 后 `chmod`；`verify` 始终从磁盘重读并校验清单（不信任缓存），按 `set` 查缺失对象，未引用对象不算问题；`stats`/`list_snapshots` 使用清单缓存；`_clean_scratch` 修复 `DirEntry` 无 `unlink` 的用法（`os.unlink(item.path)`）。 |
| `strata/cache.py`（新增，143 行） | `ManifestCache`：有界（8 份）已校验清单缓存，键为 `(st_size, st_mtime_ns, st_ctime_ns, st_ino)`，外部改写清单即失效；`SourceIndex`：`index/sources.json` 私有提示，记录 `resolved source -> (created_at, snapshot_id)`，读取失败/删除/陈旧时自动回退扫描 `snapshots/`，删除 `index/` 后仍完全正确。 |
| `strata/manifest.py`（249 行） | 规范文档序列化改为直接拼接（`dirs`/`entries` 按 `sort_keys` 的键序，字符串用与 `json.dumps(ensure_ascii=False)` 逐字节一致的编码），5000 条时约 2× 快且与 oracle 逐字节一致；校验合并为单趟（`dirs`/`entries` 严格递增即排序去重、字段与路径合法性、目录/叶冲突、摘要、文件名）；`load_manifest` 将非 UTF-8 也映射为 `CorruptStoreError`；清单落盘改为紧凑 JSON（`ensure_ascii=False`、无缩进），字段不变、体积更小。 |
| `strata/tree.py`（102 行） | `scan_tree` 改为迭代式 `os.scandir` + `DirEntry.stat(follow_symlinks=False)`，不在每层排序，最后统一排序；符号链接仍 `readlink` 不跟随；错误消息与 `SnapshotError` 语义保持。 |
| `strata/__init__.py` / `config.py` / `errors.py` | 未改动。 |

增量快照策略（符合 SPEC §4.4）：

1. 只复用 `source` 解析后绝对路径**相同**的**有效**快照（先查内存 `latest_by_source`，再查 `index/` 提示，最后回退扫描 `snapshots/` 中 `source` 相同且 `(created_at, id)` 最大者；候选清单会重新校验并核对 `source`，损坏/源不符/文件缺失即跳过）。
2. 文件缓存键为 `(path, kind=file, size, mtime_ns, mode)` 且要求缓存 `blob` 对应对象确实存在；否则重新读取并哈希。
3. 目录、符号链接、增删改名始终由完整扫描决定，不经过文件缓存。
4. 缓存对象缺失时会重新读取并补写对象，不会产出引用缺失对象的快照。
5. 幂等：id 已存在时直接返回，不改写既有清单/`label`/`created_at`/对象；若既有清单同源，仅更新内存/`index` 提示。

## 2. Bench 数据（`python bench/bench.py --files 2000 --seed 23256`）

基线（未修改代码，22:06 左右首次运行）：

| 阶段 | 基线 (s) |
| --- | ---: |
| snapshot_full_s | 17.4833 |
| snapshot_incremental_s | 4.1821 |
| diff_s | 0.3443 |
| restore_s | 9.3286 |
| verify_s | 0.7448 |
| gc_s | 0.1333 |
| total_s | 32.2163 |

优化后最终代码（22:19 运行；`verify_ok=true`，`logical_bytes=2495570`，`blobs before/after gc=1655/1606`，与基线一致）：

| 阶段 | 优化后 (s) | 相对基线 | 备注 |
| --- | ---: | ---: | --- |
| snapshot_full_s | 10.6326 | 1.64× | 三次运行 9.58 / 10.78 / 10.63 s，波动来自本机文件打开/创建耗时 |
| snapshot_incremental_s | 0.6531 | 6.40× | 三次 0.54 / 0.59 / 0.65 s；仅扫描 + 重读约 2% 变更文件 + 写新对象 |
| diff_s | 0.0014 | ~246× | 同实例命中清单缓存 + 单趟归并 |
| restore_s | 9.4290 | 0.99× | 三次 8.81 / 9.37 / 9.43 s；本机每文件建文件/写元数据约 4–5 ms，噪声内与基线持平 |
| verify_s | 0.8106 | 0.92× | 不被性能闸门单独约束；本机 1655 个对象逐文件打开哈希主导，噪声内 |
| gc_s | 0.0311 | 4.29× | 三次 0.027 / 0.021 / 0.031 s；基线 0.1333 s（Linux 上基线为 O(对象×引用)，差距会大得多） |
| total_s | 21.5579 | 1.49× | 六阶段合计 |

**Windows 说明**：本机每次文件 open 约 2–4 ms（cProfile：800 文件快照中 `_io.open` 3.4 s、`nt.replace` 0.5 s、`mkstemp` 0.3 s），全量快照和 restore 的时间几乎全部是 SPEC 不可省略的 I/O 计数（5000 次源文件读、~3900 次临时对象写+rename、5000 次恢复写入），因此本机 full/restore 加速比被压缩；算法性收益体现在增量（不再重读未变文件、不再每文件 listdir）、`diff`（O(N²)→O(N)）与 `gc`。Linux/ext4 上基线的每文件 `os.listdir(objects/)`、缩进清单、逐文件 `makedirs` 与 1 KiB 拷贝开销远大于本机，预计可达到题面参考解量级（全量约 0.2–0.5 s、增量约 0.05–0.15 s，其余毫秒级）。

**5000 文件 bench**：按协作提醒（时间预算 + Windows 极慢 I/O）未在本机运行；2,000→6,000 扩展性也未实测。实现中所有随文件数增长的环节均为线性：单次 `scandir` 扫描、单次 `objects/` 扫描、每文件一次哈希、规范序列化 O(N)、`diff` 归并 O(N)、`gc` 引用 set + 单趟对象扫描 O(N)，不存在随对象数二次增长的循环，预期 2000→6000 全量比接近 3×（≤5.0 闸门）。

## 3. `tests/test_optimized.py`（14 个测试函数，1 个在无 symlink 权限平台跳过）

1. `test_same_size_rewrite_is_captured` — 同大小改写（mtime 前进）必须换 blob、改 id、diff=modified、blobs=2、恢复新内容。
2. `test_mode_change_is_captured_and_restored` — 仅 chmod（mtime/内容不变）：id 变化、diff=modified、blob 复用（blobs=1）、恢复 mode（POSIX 精确 / Windows 只读位等价）。
3. `test_touch_only_updates_manifest_but_not_diff` — 仅 mtime 变化：id 变化且等于 oracle、manifest 记录新 mtime、diff 四列表为空、blob 复用。
4. `test_cross_source_same_stat_isolation` — A/B 两源同相对路径/大小/mtime/不同内容：各自 id、blob、恢复内容正确；随后再拍 A 仍命中 A 的缓存（不串源）。
5. `test_add_delete_rename_and_directory_changes` — 增/删/改名/改内容/删空目录/新增空目录/新嵌套目录：dirs/entries 与 oracle 完全一致，diff 四键精确。
6. `test_file_directory_transitions_are_add_remove` — 文件↔目录互换：`x`→`removed`、`y`→`added`、`x/inner.txt`→`added`、`y/inner.txt`→`removed`，`type_changed` 为空。
7. `test_gc_removes_only_unreferenced_objects_and_is_idempotent` — 共享/独占/重复对象 + 手工孤儿对象 + `tmp/` 残留：删一份快照后 gc 精确删除 2 个对象、字节数正确、保留 3 个（含共享），二次 gc 全 0，tmp 清空，verify ok，剩余快照可恢复。
8. `test_gc_keeps_objects_shared_with_older_snapshots` — 三份快照删中间一份：只清理仅被中间快照引用的对象，v1/v3 都可恢复，共享对象保留。
9. `test_restore_preserves_mode_mtime_dirs_and_symlinks` — 恢复 mode、精确 `mtime_ns`、空目录、文件/目录/悬空/成环符号链接、Unicode 名称；`compare_tree` 全等；restore→再快照同 id。
10. `test_verify_detects_corruption_and_gc_cleans_orphans` — 翻转对象字节/删除对象/改清单字段：verify 报问题且含 blob，diff/list/stats/restore 对坏清单抛 `CorruptStoreError`；孤儿对象（含内容与名不符者）不算问题、gc 清理；对象缺失时 restore 抛 `CorruptStoreError`。
11. `test_idempotent_snapshot_preserves_manifest_objects_and_label` — 重复快照：id 不变、清单字节不变、objects 不变、label 保持首次值、快照数=1。
12. `test_incremental_survives_index_removal_and_reopen` — 删除 `index/` 后重开 store 做增量（同大小改写）：仍与 oracle 一致、diff 正确、恢复新内容。
13. `test_incremental_snapshot_does_not_reference_deleted_object` — 缓存命中路径的对象被删：再次快照必须补写对象或报错，不得产出“看似成功但 verify 失败”的快照（容忍 SPEC 允许的报错路径）。
14. `test_restore_rejects_overlap_and_nonempty_target` — restore 目标与 store 重叠（store 内/祖先）、非空目录、已存在文件 → `RestoreError` 且不破坏既有文件；非法 source → `SnapshotError`。

（编号 1–14 含 14 个函数；实际 pytest 收集 14 个，其中 symlink 用例本机跳过。）

自检结果：

- `python -m pytest -q`：**34 passed, 3 skipped**（23 公开：21 passed + 2 symlink 跳过；新增 14：13 passed + 1 symlink 跳过）。
- `python -m pytest -q tests/test_optimized.py`：13 passed, 1 skipped。
- `ruff check strata tests/test_optimized.py`：**All checks passed**。
- `ruff check strata tests`：仅 `tests/test_public.py:8 I001`（受保护的既有文件 import 分组问题，基线即存在，未修改；`strata/` 与新增测试均无告警）。
- 额外离线对拍（临时脚本，已删除）：6 组随机树（Unicode/引号/制表符文件名、空文件、重复内容）全量/增量/`diff`/`restore`/`gc`/`index/` 删除后增量/对象删除后修复，逐项与 `reference_oracle` 一致；符号链接规范字节用合成 entries 与 oracle 比对一致；11 类非法清单全部抛 `CorruptStoreError`；非法 UTF-8/截断 JSON/文件名不符均被 `verify` 报出，私有扩展字段被忽略。
- AST 自检：`strata/**` 与新增测试所有函数 ≤80 行、模块 ≤900 行、控制流嵌套 ≤3、无 `print`/`eval`/`exec`/`pdb`/TODO、行宽 ≤100、无 tab/行尾空格、模块 docstring 齐全。

## 4. 未完成项与风险点

1. **5000 文件 bench 与 2,000→6,000 扩展性未实测**（Windows I/O 极慢且时间预算有限）；由复杂度论证为线性，但缺少本机数字。
2. **本机无法创建符号链接**，2 个公开 symlink 用例与新增 symlink 恢复用例被跳过；符号链接的规范字节已用合成数据与 oracle 对拍，`scan_tree`/`restore` 的 symlink 分支代码路径较简单，隐藏 Linux 环境应可覆盖。
3. **清单缓存的失效依据是 stat 签名**：若外部篡改清单同时伪造 `size/mtime_ns/ctime_ns/ino` 全部不变，`diff`/`list`/`stats`/`restore` 可能读到旧缓存；`verify` 始终从磁盘重读，能发现该类篡改。常规改写（内容/大小/mtime 变化）均会失效（公开与新增篡改用例已验证）。
4. **增量 `≤0.35 × 全量` 依赖隐藏负载仍以未变文件为主**（SPEC §4.4 与参考解目标暗示如此）；若隐藏增量改写比例很高，增量/全量比会上升。未变文件只做 stat + 集合查重，不改写比例下预计远低于 0.35。
5. **`index/` 为可选提示**：缺失/损坏/陈旧时回退扫描全部清单（已在测试中覆盖删除后重开）；若隐藏性能测试在每次快照前都删除 `index/` 且重开 store，增量会多出一次清单读取/校验（Linux 上约 20–40 ms），仍应满足 ≤0.8 s，但相对全量的比例余量会缩小。
6. **Windows 上 restore 与全量快照绝对值/加速比不具代表性**（受文件创建/打开耗时主导）；restore 在 Linux 上应显著快于基线的逐文件 `makedirs` + 1 KiB 块拷贝 + 逐文件 `chmod`/`utime`，但本机无法验证该加速比。
7. 若隐藏验收把 `list_snapshots`/`stats` 在多快照（>8 份）场景下反复调用，`ManifestCache` 上限为 8，超出后按插入顺序淘汰，可能重新读盘校验；正确性不受影响，仅是性能余量。
