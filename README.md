# 铝板质检 · 厚度预警参数遴选工具

面向铝板质检组：导入已复核的试轧记录 CSV，逐段标注“稳定”或“应首次报警的测次区间”，
搜索同时满足全部标注的整数参数 `(k, h)`，选定一组下载班组报告（附各段首报测次或“无报警”）。
使用 Flask + SQLite + 原生前端，Docker Compose 一键启动，内置样例可直接试跑。

---

## 一、需求实现对照

| 需求 | 实现 | 关键位置 |
| --- | --- | --- |
| 上传含「换辊段号、测次号、厚度偏差（偏厚为正，μm）」的 CSV |  multipart 上传；兼容 UTF-8(BOM)/GB18030、中英文表头别名、小数偏差、单位后缀、重复测次校验、逐行中文报错 | `app/parser.py`、`app/main.py` `POST /api/datasets/upload` |
| 逐段标为稳定，或填应首次报警的测次区间（含首尾），标注可更正 | 每段卡片提供「稳定 / 区间[起,止]」表单；端点必须是本段存在的测次号且起≤止；保存即 upsert，可反复更正，也可清除 | `app/db.py` `upsert_label`、`app/main.py` `PUT/DELETE /api/segments/<id>/label`、`static/js/app.js` |
| 每段从零起，偏差减 k 后累计，低于零归零，累计首次 ≥ h 报警 | 严格按 `A=max(0, A+d−k)` 按测次号升序递推，返回首次越限测次号 | `app/engine.py` `cumulative_path` / `first_alarm_meas` |
| 填写整数 k、h 搜索上限；k 上限最多 200 | 前端与 API 双重校验：`k_max ∈ [0,200]` 整数，`h_max ≥ 1` 整数；枚举 `k=0..k_max` | `app/main.py` `POST /api/datasets/<id>/search` |
| 列出同时满足全部标注的每个非负 k 及对应正整数 h 范围 | 对每个 k 合并所有段的 h 上下界，输出连续整数区间 `[h_min,h_max]`；仅返回可行 k，含可行数/候选数；**搜索内部已加速**（见下两行） | `app/engine.py` `search_parameters` |
| 长卷连续多次同一偏差时加快搜索 | 整段偏差均为整数微米的段，把**测次连号且同值**的测点合并为 `Run(start,end,deviation)` 连号同值区间；固定 k 下区间净增量 `q=d−k` 为常数，累计与切点最大值用闭式 `max(0, acc+t·q)` 计算，不再逐点累计。搜索复杂度由 `O((k_max+1)·ΣN)` 降为 `O((k_max+1)·ΣR)`（R=区间数，长同值卷 R=1），结果与逐点口径逐 k 等价（有随机/边界等价测试） | `app/engine.py` `Run`/`build_runs`/`runs_label_h_bounds`/`search_parameters` |
| 新档案区间与实测同时入档，首次搜索读取量不增加 | 上传时在**同一 SQLite 事务**内写 `measurements`（全部逐测次实测，网页仍可逐条查看）与新表 `segment_runs`（连号同值区间）；搜索专用加载器 `build_search_context` 对区间段只读 `segment_runs`、不逐行读实测；响应 `stats` 给出实测读取条数、区间读取数、逐点累计次数与旧口径基线，自测断言“不增反降” | `app/db.py` `plan_segment_runs`/`create_dataset`/`build_search_context`、`app/main.py` 搜索路由 |
| 标注端点落在连号区间内部 / 遇到跳号 | 切点按所在 run 的前缀闭式取最大值，端点在区间内部也按原口径 `h≥floor(max_{m<a}A)+1`、`h≤floor(max_{m≤b}A)` 列各 k 的 h 范围；测次跳号时 run 在缺口处断开、跨 run 携带累计，**缺号不产生累计**，切点落在缺号上沿用前一实测累计 | `app/engine.py` `runs_cut_max`/`runs_peak`、`tests/test_fast_search.py` |
| 小数偏差段与旧 SQLite 档案照常搜索 | 含小数偏差的段不建整数区间，搜索走原 `cumulative_path` 逐点口径；旧库启动时 `CREATE TABLE IF NOT EXISTS segment_runs`  additive 迁移，旧档案无区间数据则回退读 `measurements`（整数段还会在内存现场压缩加速）；旧 schema 档案有专门兼容测试 | `app/db.py` `SCHEMA`/`build_search_context`、`tests/test_fast_search.py::test_legacy_sqlite_archive_searches_as_before` |
| 写入失败时整份新档不可见 | 数据集/段/实测/区间在单个事务内提交，任一步失败整体回滚；上传接口对写入异常返回 500 JSON；测试注入 `segment_runs` CHECK 失败，断言 500、列表为空、四张表零残留且后续上传恢复 | `app/db.py` `create_dataset`、`tests/test_fast_search.py::test_upload_write_failure_rolls_back_whole_dataset` |
| 选一组参数下载给班组，附各段首报测次或无报警 | 搜索行内可选 h（限定在范围内）并保存；下载 UTF-8 BOM CSV 报告，含每段标注要求、k/h、**实际首报测次/无报警**、段内最大累计、核对结果 | `app/report.py`、`GET /api/datasets/<id>/download` |
| 每次下载依据同一份已保存标注 | 选择持久化在 SQLite；下载时**不接受请求体参数**，一律用库内当前试轧数据与标注重新计算 | `app/main.py` download 路由、`app/db.py` `build_domain` |
| 更正使所选参数失效时拒绝下载并指出不符的段 | 下载前用当前标注 `evaluate_selection` 逐段核验；不符返回 `409` + 每段中文原因（过早/过晚/全程无报警/稳定段误报）；前端红框列出；预览接口实时反映有效性 | `app/engine.py` `evaluate_selection`、前端 `renderValidation`/`downloadReport` |
| Docker Compose 启动，网页可用样例试跑 | `Dockerfile` + `docker-compose.yml`（端口 5000、`./data` 持久化卷、健康检查）；页面「载入样例试跑」一键载入 4 段×10 测次并带配套复核标注，自动搜索；另提供样例 CSV 下载 | 仓库根目录、`sample/试轧记录样例.csv`、`app/sample_data.py` |
| 交付前核对改动并自测关键功能 | **45 个 pytest 用例全过**（原 27 + 新增 `tests/test_fast_search.py` 18 个）；真实 gunicorn（与 Dockerfile 同一 `run:application` CMD，含 5000 端口原样命令）HTTP 全流程冒烟；JS 语法与 25 个静态 DOM id 核对；见第六节实测记录 | `tests/`、本文档第六节 |

---

## 二、Docker Compose 启动（推荐）

要求：装有 Docker 与 Docker Compose v2 的环境。

```bash
# 在本仓库根目录
docker compose up --build -d

# 查看日志 / 健康状态
docker compose logs -f aluminum-quality-web
docker compose ps

# 浏览器打开
http://localhost:5000
```

打开页面后点击右上角 **「载入样例试跑」**：会写入内置样例（4 个换辊段、40 条测次）
及其配套复核标注，并自动以 `k≤20、h≤200` 搜索，页面第③步直接出现 5 个可行 k。
在某一行选定 h（默认取该 k 的 h 下限）→「选择该组」→ 第④步查看各段首报 →「下载参数报告 CSV」。

数据保存在宿主机 `./data/quality.db`（容器内 `/app/data/quality.db`，bind mount），
容器重建/重启后档案、标注与已选参数仍在。

```bash
docker compose down          # 停止
docker compose up --build    # 改代码后重新构建
rm -rf ./data                # 清空全部数据（谨慎）
```

> 本构建沙箱内没有 Docker 守护进程与 docker CLI，因此未在本机实际执行
> `docker compose build/up`；但 Dockerfile 的启动命令
> `gunicorn ... run:application` 已用同一 gunicorn 入口在本机真实启动并完成全流程实测
> （见第六节），`docker-compose.yml` 也通过 YAML 解析校验。

---

## 三、本地运行（无 Docker 时）

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py                      # 监听 0.0.0.0:5000
# 打开 http://localhost:5000
```

运行测试：

```bash
pip install -r requirements-dev.txt
pytest -q                          # 实测：45 passed（原 27 + 加速/跳号/原子性/旧档 18）
```

数据库路径可用环境变量 `QUALITY_DB` 覆盖（默认 `<仓库>/data/quality.db`，
Docker 中由 compose 设为 `/app/data/quality.db`）。

---

## 四、网页操作说明

1. **① 上传试轧记录**：选择三列 CSV 后「上传并解析」；也可「下载样例 CSV」查看格式，
   或点顶部「载入样例试跑」。上传成功后显示档案名、段数、记录数与标注进度。
   顶部下拉可在多个历史档案间切换（数据互不影响）。
2. **② 逐段标注**：每段以芯片展示各测次偏差（偏厚橙色、偏薄蓝色）。
   - 整段偏差均为整数微米的新档案，页面默认把**连号同值区间**成组展示为
     `#起–#止 偏差 ×条数` 的区间块（长卷数万条也不会渲染上万芯片）；
     点开「逐测次查看实测（N 条）」可懒加载全部原始芯片，逐条核对。
     小数偏差段与旧档案仍直接平铺全部测次芯片。
   - 选「稳定」→ 保存：该参数下该段全程不得报警；
   - 选「区间」→ 填首尾测次号（可直接用输入框 `datalist` 候选），保存；
   - 已保存标注显示绿色徽标与更新时间，再次修改即更正；「清除」可回到未标注。
   - 端点必须是本段真实存在的测次号且 `起≤止`，否则返回明确错误
     （跳号缺口里的缺号不能作为标注端点；但搜索数学对端点落在区间内部、
     切点落在缺口等情形均按原口径处理，见第五节）。
3. **③ 搜索**：填 `k 搜索上限`（0–200 的整数，默认 20）与 `h 搜索上限`
   （正整数，默认 200），点「开始搜索」。结果表每行一个可行 k：
   `h ∈ [h_min, h_max]`、区间内整数个数、一个 h 选择框（默认下限）与「选择该组」。
   搜索结果上方新增**加速/读取统计条**：本次读取的实测记录条数、连号同值区间数、
   区间闭式运算步数、实际逐点累计次数、旧逐点口径的基线累计次数与服务端耗时，
   可直接核对“区间拉长后读取与累计没有增加”。
   没有可行参数时给出空结果提示（可放宽 h 上限或更正标注）。
   标注一旦更正，旧搜索结果会提示失效，需重新搜索（改标后再点「开始搜索」即重查）。
4. **④ 选择与下载**：保存的参数组显示在卡片中；下方表格实时列出每段标注要求、
   该参数下首报测次（或「无报警」）与段内最大累计，并给出绿色有效/红色失效横幅。
   - 「下载参数报告 CSV」：浏览器下载带 BOM 的 Excel 友好报告；
   - 若所选参数已被更正后的标注判失效，下载返回 409，页面红框逐条列出不符段与原因，
     此时不会下载任何文件；更正标注或重新选参后即可恢复下载。

---

## 五、算法与搜索的数学口径

对段内按测次号升序的偏差序列 `d_j`（Decimal，单位 μm），给定整数 k：

```
A_0 = 0
A_j = max(0, A_{j-1} + d_j - k)
首次报警测次 f(k,h) = min{ m_j : A_j ≥ h }，不存在则为“无报警”
```

对固定 k，记 `A_j` 为各测点累计。标注对整数 h 的约束可精确写成：

- **区间标注 [a, b]（含首尾，a/b 均为段内实际测次号）**，要求 `f ∈ [a,b]`：
  - 首报不早于 a：所有 `m<a` 的测点 `A<h` ⇒ `h ≥ floor(max_{m<a} A) + 1`；
  - 首报不晚于 b：存在 `m≤b` 的测点 `A≥h` ⇒ `h ≤ floor(max_{m≤b} A)`。
- **稳定标注**：全程 `A<h` ⇒ `h ≥ floor(max_all A) + 1`。

所有段的下界取 max、上界取 min，并与全局 `1 ≤ h ≤ h_max` 相交，
所以每个可行 k 对应的可行 h 是**一个连续整数闭区间**。枚举
`k=0..k_max`（`k_max≤200`）即可得到题目要求的全部 k 与 h 范围。
小数偏差用 `Decimal` 精确参与运算，`floor` 换算整数边界，避免浮点边界误差。

### 5.1 长卷连号同值区间加速（新档案）

当一段内相邻实测满足「测次号相差 1 且偏差值相等（整段均为整数微米）」时，
把这些测点合并为一个区间 `Run [L,U]`（含 `n=U−L+1` 条实测，偏差 `d`）。
固定 k 后区间内净增量 `q=d−k` 为常数，设进入区间时累计为 `a`，则区间内
前 `t` 个测点后的累计恒为：

```
A_t = max(0, a + t·q)
```

由此区间内（或区间前缀）的最大值可 O(1) 得到：`q≥0` 时最大值在第 `t` 点
（`A_t`）；`q<0` 时序列单调不增，前缀最大值在第 1 点 `max(0, a+q)`。
标注切点（`m<a` 或 `m≤b`）落在某个 Run 内部时只取该 Run 的前缀；
遇到跳号，Run 在缺口处断开，累计状态跨 Run 携带，**缺号不参与任何累计**，
切点落在缺号上自然取前一实测点的累计。该闭式算法与逐点递推严格等价
（`tests/test_fast_search.py` 对 6 类形态 × k=0..40 逐值比对两条口径，
并做了随机多段域的整表比对）。

数据落档与读取口径：

- 上传新 CSV 时，`measurements`（全部原始实测，文本保留小数书写）与
  `segment_runs`（仅整段整数段的连号同值区间）在**同一事务**写入；
  任一步失败整体回滚，新档在列表/状态接口均不可见。
- 搜索接口走 `build_search_context`：有区间的段只读 `segment_runs`
  （首次搜索不逐行读实测）；小数段与旧 SQLite 档案无区间行，回退读
  `measurements` 走第五节原逐点口径（整数旧段会在内存现场压缩一次再加速）。
- 网页 `/state` 仍返回每段全部实测，逐测次查看与标注更正不受影响；
  选参后的 `evaluate_selection`、预览与下载核验仍用逐点原口径作为最终裁判。

复杂度：原逐点搜索 `O((k_max+1)·ΣN)`；区间加速后搜索本体
`O((k_max+1)·ΣR)`（`R` 为各段 Run 数；万条同值长卷 `R=1`），
新档案无需现场扫描；旧/内存压缩另付一次 `O(ΣN)` 的压缩成本（每搜索一次）。

实测对比（本机 Python 3.11，单段 N=100,000 条 `d=7` 连号，
标注 `[50000,60000]`，`k_max=200,h_max=10^6`）：

```
改动前逐点搜索（含每 k 重算路径）：约 7195 ms
改动后使用入档 Run（R=1）：          约 0.8 ms（约 9000×）
改动后现场压缩 + 搜索：              约 160 ms（含一次 10 万行压缩，约 45×）
N=500,000 使用入档 Run：             约 1.3 ms（搜索量与 N 无关）
```

结果与逐点口径完全一致，如 `k=0 -> h∈[349994,420000]`、
`k=1 -> [299995,360000]`，`k≥7` 净增量 ≤0 时该标注无可行 h。

---

## 六、样例数据与实测结果

### 6.1 样例（`sample/试轧记录样例.csv`，UTF-8 BOM）

4 个换辊段 HG-01～HG-04，每段 10 个测次（1–10），偏差为整数 μm，含负偏差与归零场景。
「载入样例试跑」附带的已复核标注：

| 段 | 标注 | 说明 |
| --- | --- | --- |
| HG-01 | 区间 [4, 5] | 趋势偏厚，预期第 4～5 测次首报 |
| HG-02 | 区间 [8, 9] | 中段有大负偏差归零，后期抬升 |
| HG-03 | 稳定 | 偏差围绕 k 波动，扣减后累计恒为 0 |
| HG-04 | 区间 [6, 7] | 第 3 测次负偏差归零后重新累积 |

### 6.2 搜索实测（k≤20，h≤200，与页面默认一致）

```
feasible_count = 5（共枚举 21 个 k）
k=0  h ∈ [29, 40]
k=1  h ∈ [24, 32]
k=2  h ∈ [19, 24]
k=3  h ∈ [14, 18]
k=4  h ∈ [12, 12]
k≥5  无可行解（区间约束互相矛盾）
```

选定 `k=4, h=12` 的逐段核验（下载报告内容一致）：

| 段 | 标注 | 实际首报测次 | 段内最大累计 | 核对 |
| --- | --- | --- | --- | --- |
| HG-01 | [4,5] | **4** | 63 | 符合 |
| HG-02 | [8,9] | **9** | 13 | 符合 |
| HG-03 | 稳定 | **无报警** | 0 | 符合 |
| HG-04 | [6,7] | **6** | 37 | 符合 |

### 6.3 自动化测试（本机 Python 3.11 + Flask 3.1 + pytest 9）

```
$ pytest -q
.............................................
45 passed in 3.54s
```

原 27 个用例全部保持通过：累计/归零/首次报警、测次乱序排序、小数偏差、
区间边界手工推导（k=0..5 的 h 区间逐值断言）、稳定段约束、非法上限、不符原因；
CSV 中文/BOM/GB18030/英文别名/缺列/重复/坏值/单位后缀；API 全链路
（健康检查、页面与静态资源、上传成功与 400、标注校验、未标注拒搜、k>200 拒绝、
搜索结果精确值、选参 409/200、报告 BOM 与各行首报、更正 HG-01 为 [6,7] 后
下载返回 409 且仅列 HG-01、恢复 [4,5] 后下载恢复 200、多档案隔离、404）；
报告 BOM 与 CSV 公式注入防护。

新增 `tests/test_fast_search.py`（18 个用例）覆盖本次改动：

- 区间压缩规则：连号同值延长、跳号即使同值也断开、仅整段整数才生成区间计划
  （`7` 与 `7.0` 数值相等会合并，含 `0.5` 的段不建区间）；
- 等价性：6 类形态（5000 条长同值、负净增量归零、多 run+跳号、端点落在缺口、
  稳定+归零、小数段）× k=0..40，闭式边界与逐点 `label_h_bounds` 逐值相等；
  三线段混合域（整数加速 + 小数逐点）整表搜索与逐点 oracle 完全一致；
- 跳号语义：`1,2,(缺3),4,5` 在 `[2,5]` 下 `h∈[8,28]`、端点落在缺口的
  `[3,4]` 下 `h∈[15,21]`，与原口径一致；
- 长卷 invariant：N=50,000 同值段 k_max=200，结果与 k≤10 逐点结果一致、
  k=0..6 闭式值精确断言，`run_intervals_total=1`、
  `pointwise_accumulations=0`、`baseline=201·N`、耗时 <5s；
- API 端到端：1 万条长卷上传后 `/state` 含全部实测与 1 个 count=N 的区间；
  首次搜索 `measurement_records_read=0`、`run_intervals_read=1`、
  `pointwise_accumulations=0`，201 个 k 与逐点 oracle 全一致；改标 `[1000,1500]`
  重查仍一致且仍走区间；跳号档案拆 3 个区间、缺口端点 3 仍被 400 拒绝、
  跨缺口 `[2,4]` 搜索与 oracle 一致；小数段读 4 条实测、逐点累计 24 次；
- 入档失败原子性：注入 `segment_runs` CHECK 失败（区间 count 造假），
  非 TESTING 应用返回 500 JSON，`/api/datasets` 为空，直接查库四张表零残留，
  随后上传恢复档案 201；
- 旧 SQLite 档案：用基线五表 schema 手工造库（无 `segment_runs`），
  新应用启动 additive 迁移后 `/state` 正常、搜索 `[2,3]` 的
  `k=0/1/2 -> [8,21]/[7,18]/[6,15]` 与手工推导一致，
  统计显示 `run_intervals_read=0`、`measurement_records_read=4`。

另用 `node --check static/js/app.js` 通过，并脚本核对 JS 引用的 25 个静态 DOM id
在 `templates/index.html` 中全部存在（新增 `#searchStats` 已就位）；
`docker-compose.yml` 通过 PyYAML 解析。

### 6.4 真实 HTTP 冒烟（gunicorn，与 Dockerfile 同一 `run:application` 入口）

除基线的样例全流程外，本次在本机用 gunicorn 起服务（先 5055 端口跑
`/tmp/gsb_work/smoke_http.py` 全断言脚本 30+ 项全 PASS；再用 Dockerfile
**原样 CMD** `gunicorn -w 1 --threads 4 --timeout 60 -b 0.0.0.0:5000 run:application`
在 5000 端口复核），关键实测：

```
POST /api/datasets/sample            -> 201, 4 段 / 40 条 / labeled_count=4
POST /search {k_max:20,h_max:200}    -> 200, feasible 5（数值同 6.2）
     stats: run_intervals_read=40, measurement_records_read=0,
            pointwise_accumulations=0, elapsed_ms≈0.6~1.6
PUT  /selection {k:4,h:12}          -> 200, 四段 all ok
GET  /download                        -> 200（BOM 报告，首报 4/9/无/6）
PUT  HG-01 改标 [6,7] -> GET /download -> 409（仅 HG-01 早于起点 6）
PUT  HG-01 恢复 [4,5] -> GET /download -> 200

上传 30000 条 d=7 连号长卷            -> 201（上传+解析+双表写入约 0.5s）
GET  /state                           -> 30000 条实测 + runs=[{1,30000,7,count:30000}]
PUT  标注 [8000,12000]
POST /search {k_max:200,h_max:1e6}    -> 200, feasible 7
     结果 k=0..6 = [(k,(7-k)*7999+1,(7-k)*12000)]，与独立逐点 oracle 全一致
     stats: measurement_records_read=0, run_intervals_read=1,
            pointwise_accumulations=0, baseline=6,030,000,
            run_arithmetic_visits=402, server elapsed_ms≈0.74~0.83
     （HTTP 往返墙钟约 10~12 ms）
改标 [1000,1500] 重查 k≤30           -> 与逐点 oracle 7 个可行 k 全一致
上传跳号 CSV（1,2,4,5,6）             -> runs 拆为 [1,2]/[4,5]/[6,6]；
     缺口端点 3 保存被 400 拒绝；[2,4] 搜索 k=0..10 与 oracle 一致
上传小数 CSV（0.6/0.6/1.25/1.25）     -> runs=[]；搜索走逐点，
     stats measurement_records_read=4, pointwise_accumulations=24
```

性能对照（同机，单段 100,000 条同值，`k_max=200`）：

```
基线逐点 search_parameters：7195 ms
本次入档 Run 闭式搜索：       0.78 ms（引擎内计时；API stats elapsed 同量级）
本次现场压缩路径：           159 ms（含一次 10 万行 run 压缩；优化压缩后更低）
500,000 条入档 Run：         1.3~2.8 ms（搜索本体不随 N 增长）
```

`curl -F` 与手工 multipart 脚本均验证中文文件名上传 201；缺列 CSV 返回 400 与
中文错误；`h_max=1` 时搜索 `feasible_count=0`；`k_max=0` 仅返回 `k=0` 区间。

---

## 七、目录结构

```
/workspace
├── Dockerfile                 # python:3.11-slim + gunicorn，CMD run:application
├── docker-compose.yml         # 端口 5000、./data 卷、健康检查
├── .dockerignore / .gitignore
├── requirements.txt           # Flask、gunicorn
├── requirements-dev.txt       # pytest
├── pytest.ini
├── run.py                     # 本地入口；导出 gunicorn 目标 application
├── app/
│   ├── __init__.py
│   ├── engine.py              # 累计模型、h 边界推导、连号同值区间闭式加速、枚举搜索、逐段核验（纯函数）
│   ├── parser.py              # CSV 解码/表头别名/行校验
│   ├── db.py                  # SQLite schema（含 segment_runs）与同事务双写、CRUD、领域/搜索上下文组装
│   ├── report.py              # 班组 CSV 报告（BOM、公式注入缓解）
│   ├── sample_data.py         # 样例配套标注与预期结果（单一数据源）
│   └── main.py                # Flask 工厂、页面与全部 JSON/下载路由
├── templates/index.html       # 单页工作台（四步流程 + 加速统计条）
├── static/css/styles.css
├── static/js/app.js           # 原生 JS 交互（区间成组/逐测次懒展开/统计，无构建步骤）
├── sample/试轧记录样例.csv     # 内置样例原始记录（UTF-8 BOM）
└── tests/                     # 45 个用例：engine/parser/report/api + test_fast_search（加速/跳号/原子性/旧档）
```

---

## 八、数据与安全说明

- 所有试轧数据、标注、已选参数均在 SQLite（默认 `data/quality.db`），
  表间外键 `ON DELETE CASCADE`，上传新档案不影响旧档案；容器通过 bind mount 持久化。
- 下载接口只从数据库读取**当前已保存**的标注与记录，不采信前端临时状态；
  选择被更正后失效时返回 409，前端不会拿到报告文件。
- CSV 解析在内存完成、不落盘上传文件；报告对以 `= + - @` 开头的用户可控单元格
  加文本前缀，缓解 Excel 公式注入；输出带 UTF-8 BOM 便于 Excel 直接打开中文。
- 本工具定位为质检组内网单机/小规模试用，未包含登录鉴权与操作审计。

---

## 九、余项与已知限制

1. **Docker 未在构建沙箱内实跑**：该环境无 docker CLI/守护进程且无 root/sudo，
   无法执行 `docker compose up --build`；已用与 Dockerfile 完全相同的 gunicorn
   命令（`-w 1 --threads 4 --timeout 60 -b 0.0.0.0:5000 run:application`，
   仅以 `--chdir /workspace` 替代容器 `WORKDIR /app`、用临时 `QUALITY_DB`）
   在本机 5000 端口完成健康检查、样例搜索（5 个规范 k + 加速统计）实测，
   `docker-compose.yml` 亦通过 PyYAML 解析。交付环境首次启动建议执行
   `docker compose up --build` 并访问 `/api/health`（compose 已配健康检查）。
   构建需能拉取 `python:3.11-slim` 与 PyPI 依赖。
2. 无浏览器自动化环境，前端未做真实浏览器点击回归；已通过 JS 语法检查、
   DOM id 一致性核对与后端 API 全链路测试，前端逻辑与 API 契约一一对应
   （长卷区间块与逐测次懒展开仅做了静态/契约核对，未在浏览器中点击）。
3. 未实现账号/权限/审计与多班组隔离；当前为单库多档案，适合内网单组使用。
4. 搜索已对“整段整数 + 连号同值”长卷做区间闭式加速（复杂度随 Run 数而非
   测次数，30 万行 HTTP 搜索约 1 ms）；但选参后的 `evaluate_selection`/预览/
   下载核验仍是逐点口径（作为最终裁判，单段数十万条约几十至几百毫秒）；
   若未来出现数百万测次且要求选参核验也毫秒级，可再把 `first_alarm_meas`
   改为区间二分/闭式实现。
5. 下载产物为 CSV（Excel 友好），未提供 PDF/打印版式；如需可在 `app/report.py` 扩展。
6. 按协作约定，未主动执行 git commit；全部代码当前为工作区改动状态，
   核对无误后可由交付方提交（提交信息建议包含本次加速/入档/兼容改动与测试结论）。
