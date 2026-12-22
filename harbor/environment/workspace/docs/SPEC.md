# STRATA 语义契约（Specification Contract）

本文是 STRATA 快照存储**外部可观察行为的唯一权威定义**。`tests/reference_oracle.py` 是本契约的独立可执行参考实现（直接遍历真实目录，不依赖 `strata` 内部实现）；隐藏验收用同一契约在隐藏用例与隐藏负载上逐项比对。任何优化都必须保持本契约逐条、逐字段一致。

## 1. 公开 API

```python
from strata import (
    SnapshotStore,
    StoreConfig,
    StrataError,
    SnapshotError,
    RestoreError,
    CorruptStoreError,
)

store = SnapshotStore(StoreConfig("/path/to/store"))  # 也接受 str / Path
store = SnapshotStore("/path/to/store")

sid = store.snapshot("/path/to/source", label="v1")  # -> 64 位小写十六进制 id
rows = store.list_snapshots()  # -> list[dict]
diff = store.diff(sid_a, sid_b)  # -> dict[str, list[str]]
cnt = store.restore(sid, "/path/to/target")  # -> {"files": int, "symlinks": int, "dirs": int}
ok = store.delete_snapshot(sid)  # -> bool
gc = store.gc()  # -> {"removed_blobs": int, "freed_bytes": int, "kept_blobs": int}
ver = store.verify()  # -> {"ok": bool, "snapshots": int, "blobs": int, "problems": list[str]}
st = store.stats()  # -> {"snapshots", "blobs", "blob_bytes", "logical_bytes", "metadata_bytes"}
store.root  # -> Path（存储根目录）
```

- 异常层级：`StrataError(Exception)`；`SnapshotError`、`RestoreError`、`CorruptStoreError` 均继承 `StrataError`。
- `StoreConfig(root)` 为**不可变**配置；`root` 接受 `str` 或 `Path`，空字符串/纯空白抛 `ValueError`，其它类型抛 `TypeError`。`SnapshotStore(config)` 同时接受 `StoreConfig`、`str`、`Path`。
- 公开方法签名、参数名、默认值、返回结构必须保持不变；可以新增内部模块与私有函数。

## 2. 存储布局（硬约束）

```
<root>/
  strata.json            {"version": 1}，store 标记
  objects/<sha256>       对象内容（原始字节，一个唯一内容一个文件）
  snapshots/<id>.json    每份快照一个清单
  tmp/                   临时文件；成功操作后应为空；gc 负责清理
  index/                 可选：实现私有缓存（规格工具忽略；删除后实现仍须正确工作）
```

- `objects/<sha256>` 的文件内容就是原始字节，其 SHA-256 必须等于文件名；**不得**压缩或封装。
- `snapshots/<id>.json` 文件名必须是 `<id>.json`；`id` 为 64 位小写十六进制。
- 打开已存在的 store 时校验 `strata.json`：缺省则创建；`version != 1` 或不可解析 → `CorruptStoreError`；`root` 存在但不是目录 → `SnapshotError`。
- 只允许在 `objects/`、`snapshots/`、`tmp/`、`index/` 下写文件；`objects/` 中只放对象文件，`snapshots/` 中只放清单文件。
- 隐藏验收会直接检查/篡改 `objects/` 与 `snapshots/` 下的文件（例如翻转对象字节、改清单字段、删对象），实现不得依赖其它未声明的持久化位置。

## 3. 清单与快照 id

清单是 JSON 对象，顶层字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `version` | `int` | 固定为 `1` |
| `id` | `str` | 64 位小写十六进制；等于下方规范文档的 SHA-256 |
| `label` | `str` | 标签；缺省 `""`；不参与 id |
| `created_at` | `str` | UTC ISO-8601，含微秒与时区，如 `2026-12-22T13:00:00.123456+00:00`；不参与 id |
| `source` | `str`，可选 | 解析后的源目录绝对路径；不参与 id；供增量缓存判断"同一源"，见 §4.4 |
| `dirs` | `list[str]` | 源树下**全部**目录的相对路径（不含源根自身），升序、去重 |
| `entries` | `list[dict]` | 叶条目（普通文件与符号链接），按 `path` 升序、去重 |

叶条目字段（规范字段；实现可附加私有字段，读取方忽略）：

- 普通文件：`{"path": str, "kind": "file", "mode": int, "size": int, "mtime_ns": int, "blob": str}`
  - `mode = stat.S_IMODE(st_mode)`（即 `st_mode & 0o777`）；`size = st_size`；`mtime_ns = st_mtime_ns`；`blob` 为内容原字节的 SHA-256（64 位小写十六进制）。
- 符号链接：`{"path": str, "kind": "symlink", "target": str}`（`target = os.readlink(path)`，原样记录，不解析、不跟随）。

路径规则：相对 POSIX 路径，`/` 分隔；不得以 `/` 开头或结尾；每段不得为空、`.` 或 `..`；不得含反斜杠 `\`；文件名须为合法 UTF-8（非 UTF-8 名称不在支持范围）。

**规范文档与 id**：取 `version=1`、`dirs`、`entries`（每个条目只取上列规范字段，`ensure_ascii=False`），按以下公式计算：

```python
payload = json.dumps(
    {"version": 1, "dirs": dirs, "entries": entries},
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
).encode("utf-8")
snapshot_id = hashlib.sha256(payload).hexdigest()
```

即：`sort_keys` 对顶层与每个条目都生效；`entries` 中文件条目键为 `blob, kind, mtime_ns, mode, path, size`，符号链接条目键为 `kind, path, target`。标签、时间、`source` 与私有字段不进入 id。

清单校验（读取时）：JSON 可解析；`version == 1`；`id` 合法且等于重算摘要；`label`/`created_at` 类型正确；`dirs` 升序去重且路径合法；`entries` 按 `path` 升序去重且字段合法（`size`/`mtime_ns` 为非负 `int`，`mode` 在 `0..0o777`，`blob` 为 64 位小写十六进制，`target` 为 `str`）；同一路径不得同时出现在 `dirs` 与 `entries`。任何违反 → `CorruptStoreError`。

## 4. 快照 `snapshot(source, label="")`

### 4.1 内容

- 快照捕获 `source` 目录树：全部普通文件、符号链接、全部目录（含空目录）。
- 符号链接记录 `target` 字符串，**不跟随**；指向目录、不存在的目标或形成环的符号链接都按普通符号链接处理。
- 普通文件记录内容、`mode`、`size`、`mtime_ns`；目录只记录路径。
- 不记录：目录的 mode/mtime、文件 atime/ctime、属主、xattr/ACL、硬链接身份（每个路径独立成条，内容由对象去重）。
- 特殊文件（FIFO、socket、设备等）→ `SnapshotError`。
- `source` 不存在或不是目录 → `SnapshotError`。
- `source` 与 store 根目录重叠（相等、互为祖先/后代）→ `SnapshotError`，且不得改动 store。
- `label` 非 `str` → `SnapshotError`。

### 4.2 去重与对象

- 相同内容只存一个对象（`objects/<sha256>`）；相同内容出现在不同路径、不同快照都只占一份空间。
- 新对象必须先写临时文件再原子重命名；已有对象不得重复写入。
- 快照失败（扫描/读取/权限等错误）时：不得产生新清单，既有快照与对象保持不变；已写入但未被引用的对象允许残留，`gc` 会清理。

### 4.3 幂等与原子性

- 若规范文档与已有快照完全相同（id 相同），`snapshot` 直接返回该 id：不新增快照、不修改既有清单的 `label`/`created_at`、不新增对象。
- 清单必须原子落盘（临时文件 + 重命名）；任何时刻读取 `snapshots/*.json` 都只能看到完整清单。
- 新快照一旦可见，其引用的对象必须都已存在。

### 4.4 增量优化许可（重要）

允许（且性能验收要求）实现利用"上一份**同一源目录**快照"记录的 `(size, mtime_ns, mode)` 判断文件未变，从而跳过重新读取与哈希。约束：

1. **同一源**：只能复用 `source`（解析后绝对路径）相同的快照记录；不得把源 A 的 stat 记录用于源 B。源 A、源 B 若相对路径、大小、`mtime_ns` 都相同但内容不同，两次快照都必须得到各自正确的内容。
2. **目录也须完整**：目录与符号链接的变化（新增/删除/改名/类型变化）不能因文件缓存而漏掉。
3. **不得伪造内容**：缓存命中时该路径内容必须确实等于父快照记录的 `blob`；若该对象缺失，不得产出引用缺失对象的快照（应重新读取或报错）。
4. 验收负载通过正常写入修改文件（`mtime_ns` 会变化）；不考察"改内容后人为把 `mtime_ns`/`size` 改回原值"的伪造场景。

> 提示：`source` 字段正是为满足约束 1 而设；也可用 `index/` 下的私有缓存，但删除 `index/` 后必须仍能正确工作。

## 5. 差异 `diff(before, after)`

只比较**叶条目**（普通文件、符号链接）；目录增删不单独报告。

返回四个键，值均为升序 `list[str]`：

| 键 | 含义 |
| --- | --- |
| `added` | 只在 `after` 中出现的路径 |
| `removed` | 只在 `before` 中出现的路径 |
| `type_changed` | 两边都有、但 `kind` 不同（文件 ↔ 符号链接） |
| `modified` | 两边都有、`kind` 相同且：文件 `blob` 或 `mode` 不同；符号链接 `target` 不同 |

- 仅 `mtime_ns` 变化（内容、模式不变）**不计入** `modified`。
- 同一快照 id 互 diff → 四个列表均为空。
- 未知/非法 id → `SnapshotError`；清单损坏 → `CorruptStoreError`。
- 文件变目录：该路径在 `before` 是叶、在 `after` 不是叶 → 计入 `removed`；其下新增叶条目计入 `added`。目录变文件反之。

## 6. 恢复 `restore(snapshot_id, target)`

- `target` 与 store 根重叠 → `RestoreError`。
- `target` 已存在：必须是目录且为空；否则 `RestoreError`。不存在则连同父目录一并创建。
- 按清单重建：全部 `dirs`（含空目录）、全部文件（内容逐字节一致、`mode` 恢复为记录值、`mtime_ns` 恢复为记录值，使用 `os.utime(..., ns=(mtime_ns, mtime_ns))`）、全部符号链接（`target` 字符串原样重建，不跟随）。
- POSIX 上恢复后的 `st_mode & 0o777` 必须等于记录值；Windows 上只保证只读位（`mode & 0o222 == 0` ⇔ 只读）。
- 返回 `{"files": 文件条目数, "symlinks": 符号链接条目数, "dirs": 清单 dirs 数}`。
- 未知/非法 id → `SnapshotError`；清单损坏或对象缺失 → `CorruptStoreError`；创建符号链接失败等 I/O 错误 → `RestoreError`。失败时 `target` 可能残留部分内容，验收只要求在干净的 `target` 上成功恢复。

## 7. 删除、GC、verify、stats、list

### 7.1 `delete_snapshot(snapshot_id)`

- 非法 id 或不存在 → 返回 `False`；存在则删除对应清单并返回 `True`。对象保留到下次 `gc`。

### 7.2 `gc()`

- 删除 `objects/` 中**未被任何现存快照引用**的普通文件；清理 `tmp/` 下的普通文件；不删除任何快照清单。
- 引用集合 = 所有现存快照清单中 `kind == "file"` 条目的 `blob` 之并集。
- 返回 `{"removed_blobs": 删除的对象数, "freed_bytes": 删除对象字节数之和, "kept_blobs": 剩余对象文件数}`。
- 幂等：连续两次 `gc()`，第二次 `removed_blobs == 0`、`freed_bytes == 0`。
- `gc()` 后 `verify()` 必须为 `ok`；删除某快照后 `gc()` 不得删掉仍被其它快照引用的对象。

### 7.3 `verify()`

- 对损坏**不抛异常**，而是写入 `problems` 并令 `ok = False`。检查：
  1. `snapshots/*.json`：可解析、结构合法、重算摘要等于 `id`、文件名等于 `<id>.json`；
  2. 每个被引用的对象：存在，且内容 SHA-256 等于其 `blob`。
- 未被引用的对象不算问题（`gc` 可清理）。
- 返回 `{"ok": problems == [], "snapshots": 成功校验的清单数, "blobs": objects/ 下普通文件数, "problems": list[str]}`。
- 空 store → `ok=True`、`snapshots=0`、`blobs=0`、`problems=[]`。

### 7.4 `stats()`

- `snapshots`：清单文件数；`blobs`：`objects/` 下普通文件数（含未引用对象）；`blob_bytes`：对象文件字节数之和；`logical_bytes`：所有快照中文件条目 `size` 之和；`metadata_bytes`：`snapshots/*.json` 字节数之和。
- 清单损坏 → `CorruptStoreError`。
- 去重不变量（健康 store）：`blobs == 不同内容数（含尚未 gc 的孤儿）`；`gc` 后 `blob_bytes == 所有快照引用到的不同内容字节数之和`。

### 7.5 `list_snapshots()`

- 返回每份快照的摘要：`{"id", "label", "created_at", "entries", "dirs", "logical_bytes"}`；`entries = len(entries)`，`dirs = len(dirs)`，`logical_bytes` 为该快照文件条目 `size` 之和。
- 排序：`(created_at, id)` 升序。清单损坏 → `CorruptStoreError`。

## 8. 验收基线不变量（摘要）

1. 对任意合法源树：`snapshot` 的 `id` 等于参考实现按 §3 计算的摘要；`dirs`/`entries` 与真实树一致。
2. `restore(sid, t)` 后，`t` 的树状态（相对路径、类型、文件内容 SHA-256、`mode`、`mtime_ns`、符号链接 `target`、空目录）与快照时源树完全一致；对 `t` 再 `snapshot` 得到同一 `id`。
3. `diff` 与独立集合运算结果逐路径一致。
4. `delete_snapshot` + `gc` 后，其余快照仍可 `restore`/`verify`；被删除快照独占的对象被清理；共享对象保留。
5. 快照后修改源树不影响已拍快照的 `restore`/`diff`。
6. 公开 API 签名与异常契约不变；`tests/test_public.py` 全绿。

## 9. 实现自由度

- 可自由重写 `strata/` 下的实现、新增内部模块；不得修改 `tests/test_public.py`、`tests/reference_oracle.py`、`bench/`、`docs/`、`pyproject.toml`、`README.md` 等受保护文件。
- 只允许使用 Python 标准库；导入白名单与禁用调用见 `TASK.md`「约束」。
- 运行期不得访问网络、不得启动子进程、不得读写源树/store 之外的文件（临时目录除外，且应清理）。
- 性能验收在同一台机器上对比**基线实现**与**提交实现**的耗时；允许的加速手段不限于本文提示。
