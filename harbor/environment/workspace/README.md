# STRATA — 内容寻址快照存储（性能优化题）

STRATA 是一个小型**内容寻址快照存储**：把目录树拍成快照（普通文件 / 符号链接 / 空目录），按内容哈希去重存对象，支持快照间 `diff`、按快照 `restore`、删除快照与 `gc`、完整性 `verify`。本仓库是**待优化的基线**：功能正确、公开测试齐全，但多个热路径反复重扫目录/清单、重复读取全部文件、逐块拷贝，在几千文件的树上耗时随规模超线性增长。

> 题目要求、硬性验收与评分规则见任务下发时的 `instruction.md`；本文件说明仓库结构、运行方式与基线现状。**行为语义以 `docs/SPEC.md` 为唯一权威**，`tests/reference_oracle.py` 是它的独立可执行参考。

## 目录

```
strata/                  实现（可修改的唯一目录）
  config.py              StoreConfig：不可变配置（root 校验）
  errors.py              StrataError / SnapshotError / RestoreError / CorruptStoreError
  manifest.py            清单规范文档、校验与快照 id 公式
  tree.py                源目录扫描（文件 / 符号链接 / 目录）
  store.py               SnapshotStore：snapshot / restore / diff / gc / verify / stats / list
  __init__.py            公开导出
docs/SPEC.md             行为契约：布局、清单与 id、快照/增量、diff、restore、gc、verify、错误
tests/
  test_public.py         23 项公开验收（必须保持全绿；其中 2 项符号链接用例在无 symlink 权限的平台自动跳过）
  reference_oracle.py    独立参考实现（扫真实目录算 id / diff / 恢复核对；不依赖 strata）
bench/
  workload.py            确定性合成负载生成器（固定种子，无真实数据）
  bench.py               五阶段基准脚本（snapshot 全量/增量、diff、restore、verify、gc）
pyproject.toml           pytest 与 ruff 配置
```

## 快速开始

```bash
python -m pytest -q                                   # 公开验收（25 项）
python -m ruff check strata tests                     # 代码规范（可选）
python bench/bench.py --files 2000 --seed 23256       # 当前实现的阶段耗时
python bench/bench.py --files 4000 --seed 23256       # 规模翻倍，观察超线性
```

参考解在本机（Python 3.14 / Windows 11 / 单核；以及 Python 3.12 / WSL2 ext4）的实测与隐藏阈值见题面
`instruction.md` 的「性能验收」一节；隐藏验收在同一台机器上用更大的隐藏负载和不同种子对比基线耗时。

## 基线现状（本机量级参考）

- `snapshot`：每个文件都重新读取并哈希（无增量缓存）；判断对象是否存在时每次重新 `listdir(objects/)`；
  清单以缩进 JSON 落盘。
- `diff`：两份清单的条目两两配对（`O(N²)`）。
- `gc`：每个对象都对全部快照的条目做线性查找（`O(对象数 × 引用数)`）。
- `restore`：逐文件 `makedirs` + 1 KiB 循环拷贝，再 `chmod`/`utime`。
- `verify`：按去重后的对象逐个重算 SHA-256（不计入性能门槛）。

基线在 4,000–5,000 文件树上各阶段为秒级；参考解把全量快照压到约 0.2–0.5 s、增量快照约 0.05–0.15 s，其余阶段毫秒级。
具体数字以 `bench/bench.py` 在你机器上的输出为准。

## 约束（摘要）

- 只改 `strata/**` 里的 `.py` 文件，并新增 `tests/test_optimized.py`；其它文件受保护（SHA-256 校验）。
- 只用 Python 标准库；允许的导入白名单与禁用调用见 `instruction.md`；不得联网、起子进程、读写源树/store 之外的文件。
- 公开 API、清单格式、存储布局（`objects/`、`snapshots/`、`tmp/`，可选 `index/`）与错误契约不得改变。
