# STRATA 文件系统快照存储：内容寻址与增量快照性能优化（专家）

## 背景

`/app` 里是一个可以正确运行的目录快照存储 **STRATA**：它把源目录树拍成快照（普通文件、符号链接、空目录），按内容哈希去重保存对象，支持快照间 `diff`、按快照 `restore`、删除快照与 `gc`、完整性 `verify`。当前实现为了直观正确，每个操作都做了大量重复工作：每次快照都重新读取并哈希全部文件、逐个文件重扫对象目录；`diff` 两两配对清单条目（`O(N²)`）；`gc` 对每个对象线性扫描全部清单引用；`restore` 逐文件建目录并小块拷贝。在 5,000 文件规模下，一次全量快照约 4 s、增量快照约 7 s，`diff` 约 1.2 s——完全不像一个可用的快照存储。

你的任务：**在不改变外部可观察行为（`docs/SPEC.md`）、公开 API、清单格式与存储布局的前提下，把全量快照、增量快照、`diff`、`gc` 优化到可用性能，并保持去重、增量一致性与恢复正确**。

## 工作区

工作目录 `/app`（本仓库根）：

- `docs/SPEC.md` —— **行为契约的唯一权威定义**：存储布局、清单与快照 id 公式、快照/增量缓存许可、diff、restore、delete/gc/verify/stats、错误契约。
- `strata/` —— 实现（`config.py`、`errors.py`、`manifest.py`、`tree.py`、`store.py`、`__init__.py`）。这是你**唯一可以改代码**的地方；可重写、拆分或新增模块。
- `tests/test_public.py` —— 23 项公开验收（**受保护，不得修改**）；`tests/reference_oracle.py` 是契约的独立可执行参考（扫真实目录算 id / diff / 恢复核对），可用于任意对拍。
- `bench/workload.py`、`bench/bench.py` —— 确定性合成负载与五阶段基准（受保护，不得修改）。隐藏验收使用隐藏种子、更大规模（5,000 文件）与额外变更。
- `README.md`、`pyproject.toml` —— 运行方式与基线现状（受保护，不得修改）。

## 交付物

1. **优化后的 `strata/`**：保持 `SnapshotStore`、`StoreConfig` 与 6 个异常类的导出；`snapshot` / `restore` / `diff` / `delete_snapshot` / `gc` / `verify` / `stats` / `list_snapshots` 的签名、参数名、默认值与返回结构不变；清单 JSON 格式、`objects/<sha256>` / `snapshots/<id>.json` 布局与错误契约不变。只允许使用 Python 标准库。
2. **新增 `tests/test_optimized.py`**：你为本次优化补充的回归测试（唯一允许新增的文件；不得修改既有测试）。测试须能独立通过，并真正覆盖你改动涉及的语义边界：同大小改写、仅 mtime 变化、权限变化、跨源隔离、增删改名与目录变化、去重与 `gc` 安全性、恢复的 mode/mtime/符号链接、`verify` 损坏检测等。隐藏验收会用 3 个注入缺陷检查你的测试能否至少捕获 2 个。

## 硬性验收（任一不满足即 0 分；`reward=0`）

| 编号 | 闸门 | 要求（在隐藏负载上；基线在同一台机器、同一轮内实测） |
| --- | --- | --- |
| BC-1 | 正确性 | 公开测试全绿；隐藏手写/随机用例与独立 oracle 逐项一致；计时负载的输出（id、manifest、diff、restore、gc 计数）全部一致 |
| BC-2 | 性能 | 全量快照 ≥ **4.0×** 且 ≤ 2.5 s；增量快照 ≥ **10.0×**、≤ 0.8 s 且 ≤ 0.35 × 本次全量快照；`diff` ≥ **8.0×** 且 ≤ 0.8 s；`gc` ≥ **5.0×** 且 ≤ 0.8 s；`restore` ≤ 2.5 s；六阶段合计 ≥ **6.0×** 且 ≤ 6.0 s；扩展性：2,000→6,000 文件全量快照耗时比 ≤ **5.0**（基线约 7×） |
| BC-3 | 增量与去重一致性 | 同大小改写、仅 mtime 变化、权限变化、跨源同 size/mtime 不同内容、增删改名/目录变化、幂等快照、restore→再快照同 id、删除+gc 后剩余快照可恢复且共享对象保留、对象数与去重计数精确 |
| BC-4 | 修改范围与依赖 | 受保护文件 SHA-256 不变；只改 `strata/**`（仅 `.py`）并新增 `tests/test_optimized.py`；导入白名单与禁用调用合规；无越界文件 |
| BC-5 | 测试质量 | `tests/test_optimized.py` 存在、在提交上通过，并能捕获 3 个注入缺陷中的至少 2 个 |

隐藏负载规模 5,000 文件（约 5 MB 合成内容，固定种子、无真实数据）；阈值在 Linux（ext4、Python 3.12）上校准，实际验收在 Docker 容器内运行，绝对耗时上限留有约 3–5 倍余量。相对加速比与扩展性比是主要判据，不依赖特定 CPU。

## 评分 Rubric（100 分；BC 全过且总分 ≥ 85 才 `resolved`）

| 维度 | 分值 | 执行方式 | 要点 |
| --- | --- | --- | --- |
| A 正确性（BC-1） | 35 | 全过得分，否则 0 | API 契约 + 15 组手写/随机隐藏用例 + 23 项公开测试 + 计时负载输出比对 |
| B 性能（BC-2） | 25 | 闸门全过才计分 | 闸门 12 分；全量 ≥5×/≥7× 加 3/2 分，增量 ≥20× 加 3 分，`diff` ≥15× 加 2 分，合计 ≥8× 加 3 分 |
| C 增量与去重一致性（BC-3） | 10 | 全过得分，否则 0 | 8 组针对性隐藏用例 |
| D 代码质量 | 10 | AST + 运行时探测 | 函数 ≤80 行、模块 ≤900 行、嵌套 ≤4、无 print/eval/TODO/pdb、异常卫生、公开 API 文档+类型注解+不可变配置、无全局可变状态 |
| E 测试质量（BC-5） | 10 | 通过 + 捕获缺陷 | 通过 4 分；≥4 个测试函数且 ≥10 个断言 +2；捕获 ≥2/3 缺陷 +4（捕获 1 个 +2）；BC-5 要求通过且捕获 ≥2 |
| F 修改范围（BC-4） | 5 | 哈希 + AST | 受保护文件、允许路径、导入白名单、禁用调用 |
| G 代码规范 | 5 | AST/文本 | 行宽 ≤100、无 tab/行尾空格/缺末尾换行、模块 docstring、命名、import 置顶无通配 |

## 自检命令（在 `/app` 下）

```bash
python -m pytest -q                                  # 公开验收：23 passed（Linux）
python -m ruff check strata tests                    # 代码规范（可选）
python bench/bench.py --files 2000 --seed 23256      # 当前实现五阶段耗时
python bench/bench.py --files 5000 --seed 23256      # 接近隐藏负载规模
python -m pytest -q tests/test_optimized.py          # 你自己的回归测试
```

隐藏验收（`tests/test.sh`）会先校验范围，再跑 API/隐藏用例/公开测试/性能/质量/测试质量，写出 `reward.txt` 与 `rubric.json`。

## 约束

- **只允许标准库**。可导入：`__future__`、`abc`、`array`、`bisect`、`collections`、`concurrent`、`contextlib`、`copy`、`dataclasses`、`datetime`、`errno`、`functools`、`hashlib`、`heapq`、`io`、`itertools`、`json`、`math`、`numbers`、`operator`、`os`、`pathlib`、`re`、`shutil`、`sqlite3`、`stat`、`string`、`strata`、`tempfile`、`threading`、`time`、`types`、`typing`、`uuid`、`warnings`、`weakref`。其它导入（含 `sys`、`subprocess`、`socket`、`ctypes`、`importlib`、`pickle`、`multiprocessing`）一律禁止。
- **禁止调用**：`eval`、`exec`、`compile`、`__import__`、`input`、`breakpoint`；`os.system`、`os.popen`、`os.fork`、`os.exec*`、`os.spawn*`、`os.kill`、`os.chdir`。
- 运行期不得联网、不得启动子进程；除源目录、store 根目录与系统临时目录外不得读写其它路径。不得修改受保护文件；不得在工作区新增除 `tests/test_optimized.py` 与 `strata/**.py` 之外的文件。
- `index/`（store 根下）可放实现私有缓存，规格工具会忽略它；删除 `index/` 后实现仍须正确工作。
- 验收环境：Python 3.12、pytest 9.2.0、ruff 0.17.6，无外网，1 CPU / 2 GB 内存；agent 限时 60 分钟，verifier 限时 15 分钟。
