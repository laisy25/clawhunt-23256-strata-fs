# ClawHunt #23256 · STRATA 文件系统快照存储 · Performance Optimization（专家）题包

**一句话**：把一个「每次快照都重读全部文件、逐个文件重扫对象目录、diff 两两配对、GC 逐对象线性扫描、restore 逐块拷贝」的慢速内容寻址快照存储，优化成具备**同一源 stat 缓存 + O(1) 去重 + 哈希索引 diff + 可达集 GC + 批量恢复**的可用实现——契约逐字节不变（快照 id 由规范清单唯一决定），5,000 文件隐藏负载下：全量快照 4.33 s → **0.49 s（8.9×）**、增量快照 8.28 s → **0.10 s（81×）**、diff 1.54 s → **0.059 s（26×）**、gc 0.235 s → **0.033 s（7.2×）**；交付 Harbor 1.4 题包、100 分可执行 Rubric、5 条 Blocking、独立 oracle、3 个注入缺陷、4 个校准变体与强模型试做判分。

- **交付仓库**：https://github.com/laisy25/clawhunt-23256-strata-fs （公开；MIT + CC BY 4.0 + CC0）
- **相关作品**：#23262 CONCORD 共识库性能优化、#23266 EDDY 流处理优化、#23240 Vellum 渲染引擎优化、#23220 EMBER 框架优化、#23100 Kestrel 虚拟机
- **交付时间**：中标后 1 天内（题包/参考解/verifier/证据/试做已就绪，可即时验收；含 1 轮小改）
- **来源授权**：全原创、全合成；无第三方素材/真实数据/凭证/隐私；`identify.py --check` 与同级交付 0 实质重复

## 一、验收对照（客户 4 条）

| 验收原文 | 交付物 | 证据 / 复跑 |
| --- | --- | --- |
| 1. 一道完整的「文件系统·Performance Optimization」题：任务、环境、参考解、Rubric、Blocking Criteria 齐全 | `TASK.md`/`harbor/instruction.md`；`harbor/environment/`（Dockerfile + starter：`strata/` 慢基线、23 公开测试、独立参考实现、`docs/SPEC.md`、bench）；`harbor/solution/`（参考解 + 11 项回归测试 + `solve.sh`）；`RUBRIC.md`；`BLOCKING_CRITERIA.md`；`harbor/tests/`（`test.sh` + 隐藏 verifier） | `python -m pytest -q`（包级验收）；参考解 verifier **100.00/100、resolved=true、reward=1**（`evidence/verifier_reference.json`） |
| 2. Rubric 准确可执行，覆盖代码质量、测试质量、修改范围、代码规范 | 7 维 100 分：正确性 35（BC-1）、性能 25（BC-2）、增量与去重 10（BC-3）、代码质量 10、测试质量 10（BC-5）、修改范围 5（BC-4）、代码规范 5；全部由 `run_verifier.py` 与 `quality_check.py`/`style_check.py`/`scope_check.py` 自动判定 | 基线 **65.00**（BC-2/BC-5 失败）；参考解 **100.00**；4 个校准变体 94/95/45/90 均 `reward=0`（`evidence/calibration.md`） |
| 3. 附至少一个主流强模型试做结果 | `MODEL_TRIAL.md`、`evidence/model_trial/`（提示、provenance、模型报告、提交 diff、隐藏 verifier 判分 JSON 与摘要） | DeepSeek V4.1 Flash 单次独立试做（约 14 分钟）→ 隐藏 verifier **100.00/100、resolved=true、reward=1**（全量 13.41×、增量 159×、diff 546×、gc 35.8×、合计 18.76×；3/3 缺陷；14 函数/115 断言）；详见 `MODEL_TRIAL.md` |
| 4. 附来源与授权说明 | `SOURCES_AND_LICENSES.md`、`LICENSE`（MIT）、`LICENSE-DOCS.md`（CC BY 4.0）、合成数据 CC0 1.0、`identify.py`、`SHA256SUMS`、`evidence/MANIFEST.sha256` | 全原创；`python identify.py --check` → 0 实质重复；全文件校验和 |

## 二、题目设计：难在哪

**契约（`docs/SPEC.md`）**：快照 = 内容寻址对象 + 规范清单。快照 id = `sha256(json.dumps({"version":1,"dirs":dirs,"entries":entries}, sort_keys=True, separators=(",",":"), ensure_ascii=False))`；清单记录每个文件的 `mode/size/mtime_ns/blob` 与符号链接 `target`（不跟随）；`objects/<sha256>` 存原始字节；`snapshots/<id>.json` 存清单。`diff` 只比较叶条目（`added/removed/modified/type_changed`，纯 mtime 变化不计）；`restore` 恢复内容 + mode + mtime + 符号链接 + 空目录，且 `restore→再快照` 必须得到同一 id；`delete_snapshot` + `gc` 只删无引用对象；`verify` 不抛异常、报告清单摘要/对象内容损坏。

**基线（慢但正确）的 5 个慢点**：
1. 每次快照对每个文件重新读取并哈希（无增量缓存），且判断对象是否存在时**逐文件 `os.listdir(objects/)`** → `O(N²)` 目录重扫；
2. `diff` 对两份清单做两两配对（`O(N²)`）；
3. `gc` 对每个对象线性扫描全部快照的引用（`O(对象数 × 引用数)`）；
4. `restore` 逐文件 `makedirs` + 1 KiB 循环拷贝；
5. 清单缩进 JSON、逐文件多次 `lstat`/排序。

**参考解的关键点**：① `os.scandir` 单遍扫描、单次 `stat`、结尾统一排序；② 同一源（`source` 解析路径）最新快照的 stat 缓存（`size + mtime_ns + mode`）跳过未变文件的读取/哈希；③ 一次 `listdir(objects)` 构建对象集合，O(1) 去重；④ `diff` 用 `{path: entry}` 哈希映射；⑤ `gc` 一次性构建可达 blob 集合；⑥ `restore` 一次建目录、`shutil.copyfile` 批量拷贝、最后 `chmod`/`utime`；⑦ `verify` 每个唯一 blob 只哈希一次。**易错点**正是隐藏用例与注入缺陷覆盖的地方：跨源缓存泄漏、同大小改写、仅 mtime 变化、mode 变化、空目录-only 变化、删除后 GC 保留旧快照、restore 元数据与 round-trip id、清单/对象篡改。

**为什么是专家级**：优化面横跨文件系统遍历、元数据缓存一致性、内容寻址去重、垃圾回收可达性、原子落盘与恢复语义；既要拿到 8–80× 的算法级加速，又要逐字段守住规范清单与恢复不变量，还要自己写能抓住注入缺陷的回归测试。

## 三、目录结构

```
TASK.md / harbor/instruction.md      题面（硬性验收 BC-1..BC-5、Rubric、约束、自检命令）
RUBRIC.md                            7 维 100 分可执行评分 + 总对照表 + 校准变体
BLOCKING_CRITERIA.md                 5 条硬闸门、判定表、阈值依据、复跑命令
SOURCES_AND_LICENSES.md              来源、授权、合规、未实跑项如实说明
MODEL_TRIAL.md                       强模型试做：提示、输出、判分、provenance、局限
harbor/task.toml                     Harbor schema 1.4 任务定义
harbor/environment/Dockerfile        python:3.12-slim + pytest 9.2.0 + ruff 0.17.6，/app，无外网
harbor/environment/workspace/        starter：strata/（慢基线）、docs/SPEC.md、tests/（23 公开 + 参考实现）、bench/
harbor/solution/                     参考解 strata/ + tests/test_optimized.py + solve.sh
harbor/tests/test.sh                 Harbor verifier 入口（/tests → /logs/verifier）
harbor/tests/verifier/               run_verifier.py、oracle.py、workloads.py、hidden_cases.py、hidden_spec.py、
                                     scope_check.py、quality_check.py、style_check.py、
                                     baseline_strata/、faults/（3 个注入缺陷）、manifest.json
scripts/                             run_local_check.py、crosscheck.py、check_faults.py、make_faults.py、
                                     make_manifest.py、make_sha256sums.py、make_evidence_manifest.py
tests/test_package.py                包级验收（四部分/Manifest/Rubric/证据/试做/授权/校验和）
evidence/                            原始运行输出、verifier 判分 JSON、校准、试做、指纹、校验和
```

## 四、本机实测（Linux / WSL2 ext4 / Python 3.12.3 / 单进程）

隐藏负载 5,000 文件（约 5 MB 合成内容、固定种子、含空目录与符号链接）；基线 2 种子、候选 3 种子取中位；扩展性 2,000→6,000 文件。原始输出：`evidence/verifier_reference.json`、`evidence/verifier_baseline.json`、`evidence/bench.txt`。

| 阶段 | 基线 | 参考解 | 加速比 | 闸门 |
| --- | --- | --- | --- | --- |
| 全量快照 | 4.327 s | **0.488 s** | **8.87×** | ≥4.0×、≤2.5 s |
| 增量快照 | 8.280 s | **0.102 s** | **81.03×** | ≥10×、≤0.8 s、≤0.35×full（实测 0.209×） |
| diff | 1.537 s | **0.059 s** | **26.09×** | ≥8×、≤0.8 s |
| restore | 0.460 s | **0.446 s** | 1.03× | ≤2.5 s |
| verify | 0.148 s | **0.137 s** | 1.08× | 仅正确性 |
| gc | 0.235 s | **0.033 s** | **7.17×** | ≥5×、≤0.8 s |
| 六阶段合计 | 14.986 s | **1.259 s** | **11.91×** | ≥6×、≤6.0 s |
| 扩展性 2k→6k | 7.587× | **2.946×** | — | ≤5.0× |

判分：参考解 **100.00/100、resolved=true、reward=1**（5 个 blocking 全过、3/3 注入缺陷捕获、质量 10/10、规范 5/5）；未修改基线 **65.00/100、resolved=false、reward=0**（BC-2、BC-5 失败）；校准变体 94/95/45/90 全部 `reward=0`（`evidence/calibration.md`）。完整 verifier 单次约 53 s（基线计时占 ~30 s）。

**强模型试做**：DeepSeek V4.1 Flash 单次独立试做（约 14 分钟，Windows 开发）→ Linux 隐藏 verifier **100.00/100、resolved=true、reward=1**：全量 0.387 s（13.41×）、增量 0.062 s（159.06×）、diff 0.0027 s（545.73×）、gc 0.0071 s（35.76×）、合计 0.930 s（18.76×）、扩展 3.324×（基线 7.315×）；14 个测试函数/115 断言，3/3 注入缺陷捕获；实现路径与参考解不同（新增 `strata/cache.py`、`index/sources.json`、归并 diff、清单 stat 缓存）。详见 `MODEL_TRIAL.md` 与 `evidence/model_trial/`。

> Windows 说明：本机 Windows 新建文件 I/O 显著更慢（参考解全量快照 @2,000 文件约 10.7 s），功能测试全绿但绝对耗时门槛不适用；性能阈值以 Linux Docker/ext4 为准，见 §六。

## 五、复跑

```bash
# 0) 包级验收（四部分/Manifest/Rubric/证据/试做/授权/校验和；约 3 s）
python -m pytest -q

# 1) 一键复跑：复制 starter → 应用参考解 → pytest/ruff/bench/crosscheck/faults/identify/verifier/校准 → 写 evidence/（Linux/WSL2，约 8 分钟）
python scripts/run_local_check.py --with-baseline --with-calibration

# 2) 单独看参考解（在临时副本里）
#    cp -r harbor/environment/workspace /tmp/sub && bash harbor/solution/solve.sh  (SOLUTION_DIR=$PWD/harbor/solution APP_DIR=/tmp/sub)
python -m pytest -q                                    # 公开 23 项
python -m pytest -q tests/test_optimized.py            # 参考回归 11 项 / 34 passed（Linux）
python -m ruff check strata tests
python bench/bench.py --files 2000 --seed 23256

# 3) 隐藏 verifier（对任意工作区副本；与 Harbor 中 tests/test.sh 同一入口）
python harbor/tests/verifier/run_verifier.py \
  --submission /tmp/sub --out /tmp/ref.json --reward-dir /tmp/reward-ref

# 4) Harbor（需 Docker；本机未实跑，见 §六）
#    harbor run --task harbor/task.toml   （或按 Harbor 1.4 约定挂载 /app、/tests、/solution）
```

### 验收方一步判定（4 条验收各一条命令 + 期望输出）

| 验收 | 命令（仓库根目录） | 期望 |
| --- | --- | --- |
| 1 完整题 | `python -m pytest -q` | 包级测试全绿（四部分齐全、Harbor 1.4、参考解 100、基线 65、校准 0） |
| 2 Rubric 可执行 | `python -m pytest -q -k "rubric or reference_and_baseline or evidence_reports"` | 全绿；`RUBRIC.md` 7 维 ↔ 执行函数 ↔ 实测值对照 |
| 3 强模型试做 | `cat MODEL_TRIAL.md && python -c "import json;d=json.load(open('evidence/model_trial/verifier_result.json',encoding='utf-8'));print(d['rubric_score'],d['resolved'],d['blocking'])"` | 见 `MODEL_TRIAL.md`；判分 JSON 与提交 diff 随包 |
| 4 来源授权 | `python identify.py --check` | `no substantive overlap with sibling deliveries (task content is original)` |

## 六、Harbor 打包与未实跑项（如实）

- **未实跑**：本机未安装 Docker，**没有**执行 `docker build`、`harbor run` 或容器内判分；不伪造构建日志/镜像 digest/CI 记录。等价验证：在 Linux（WSL2 Ubuntu、ext4、Python 3.12.3）上以同一 `run_verifier.py` 与 `tests/test.sh` 同构入口完成参考解 100/基线 65/校准 0 的完整判分，并静态核对 `task.toml`/`Dockerfile`/`test.sh`/`solve.sh`（`tests/test_package.py::test_harbor_task_definition`）。
- **Harbor 1.4 约定**：`environment/Dockerfile` 把 `workspace/` 复制到 `/app`；`solution/solve.sh` 把 `harbor/solution/strata/` 与 `tests/test_optimized.py` 覆盖进 `/app`；`tests/test.sh` 以 `/tests`、`/app`、`/logs/verifier` 运行 verifier 并写 `reward.txt`/`rubric.json`。`task.toml`：`schema_version="1.4"`、`workdir=/app`、`network_mode="no-network"`、`cpus=1`、`memory_mb=2048`、verifier 900 s、agent 3600 s。
- **给验收方的 Harbor 一步复跑（需已安装 Docker + Harbor；本机未实跑，故只给出等价步骤与预期，不声称已执行）**：
  ```bash
  # 1) 构建环境镜像（预期：exit 0；镜像含 python 3.12 + pytest 9.2.0 + ruff 0.17.6）
  docker build -t strata-23256 harbor/environment
  # 2) 参考解：把 solution 覆盖进镜像副本后，用 test.sh 同构入口判分（预期：rubric=100.00、reward=1、exit 0）
  docker run --rm -v "$PWD/harbor/solution:/solution:ro" -v "$PWD/harbor/tests:/tests:ro" strata-23256 \
    bash -lc 'cp -r /solution/strata/. /app/strata/ && cp /solution/tests/test_optimized.py /app/tests/ && bash /tests/test.sh'
  # 3) 未改基线（预期：rubric=65.00、reward=0、exit 0；无 tests/test_optimized.py）
  docker run --rm -v "$PWD/harbor/tests:/tests:ro" strata-23256 bash /tests/test.sh
  # 或按 Harbor 1.4 约定：harbor run --task harbor/task.toml（需本机 Harbor CLI）
  ```
  本机无 Docker，以上命令**未执行**；等价验证见 `evidence/verifier_reference.json`（Linux/WSL2，同一 `run_verifier.py`）与 `tests/test_package.py::test_harbor_task_definition`（静态核对 Dockerfile/task.toml/test.sh/solve.sh）。若验收方在具备 Docker 的环境复跑，可将 `docker build` 日志、容器内参考解/基线/校准判分日志与镜像 digest 放入 `evidence/container/`；当前**不存在**该目录（本机无 Docker，不伪造容器证据）。
- **性能环境**：阈值在 Linux/ext4 上校准，容器为 Linux；相对加速比与扩展性比是主判据，绝对上限留 3–5 倍余量（参考解 0.49 s vs 上限 2.5 s 等）。在明显更慢的磁盘/虚拟化环境仍按相对比判定。
- **依赖与访问**：运行期仅 Python 3.12 标准库；pytest/ruff 仅验收/开发期；无网络、无账号、无凭证、无环境变量；verifier 只读写 `/app`、`/tests`、`/logs/verifier` 与系统临时目录。

## 七、已知局限与边界

- 符号链接用例在无 symlink 权限的平台（如默认 Windows）自动跳过；Linux 全部执行。`mode` 在 POSIX 上按 `st_mode & 0o777` 严格校验，Windows 只保证只读位。
- 增量缓存许可：允许同一 `source` 下按 `(size, mtime_ns, mode)` 判定未变；**不考察**"改内容后人为把 mtime/size 改回原值"的伪造场景（`docs/SPEC.md` §4.4 明确）。跨源同 size/mtime 不同内容由 `cross_source_isolation` 强制。
- 并发：store 为单写者模型（题目未要求多进程并发写同一 store）；隐藏用例不测并发。
- 不包含：Docker 构建/`harbor run` 容器实跑（本机无 Docker，已声明）、Windows 性能验收、多模型横向对比（仅 DeepSeek V4.1 Flash 单次试做）、其它领域题目、业务系统/真实数据/凭据。

## 八、来源与授权（摘要）

全原创、全合成；无第三方素材/真实生产数据/凭证/隐私。代码 MIT、文档 CC BY 4.0、合成数据与生成产物 CC0 1.0；授权覆盖 AI 模型训练/评测/改写加工。详见 `SOURCES_AND_LICENSES.md`；`python identify.py --check` 与同级交付 0 实质重复；`sha256sum -c SHA256SUMS` 与 `evidence/MANIFEST.sha256` 锁定交付版本。
