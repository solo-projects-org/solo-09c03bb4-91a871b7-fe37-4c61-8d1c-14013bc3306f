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
| 列出同时满足全部标注的每个非负 k 及对应正整数 h 范围 | 对每个 k 合并所有段的 h 上下界，输出连续整数区间 `[h_min,h_max]`；仅返回可行 k，含可行数/候选数 | `app/engine.py` `search_parameters` |
| 选一组参数下载给班组，附各段首报测次或无报警 | 搜索行内可选 h（限定在范围内）并保存；下载 UTF-8 BOM CSV 报告，含每段标注要求、k/h、**实际首报测次/无报警**、段内最大累计、核对结果 | `app/report.py`、`GET /api/datasets/<id>/download` |
| 每次下载依据同一份已保存标注 | 选择持久化在 SQLite；下载时**不接受请求体参数**，一律用库内当前试轧数据与标注重新计算 | `app/main.py` download 路由、`app/db.py` `build_domain` |
| 更正使所选参数失效时拒绝下载并指出不符的段 | 下载前用当前标注 `evaluate_selection` 逐段核验；不符返回 `409` + 每段中文原因（过早/过晚/全程无报警/稳定段误报）；前端红框列出；预览接口实时反映有效性 | `app/engine.py` `evaluate_selection`、前端 `renderValidation`/`downloadReport` |
| Docker Compose 启动，网页可用样例试跑 | `Dockerfile` + `docker-compose.yml`（端口 5000、`./data` 持久化卷、健康检查）；页面「载入样例试跑」一键载入 4 段×10 测次并带配套复核标注，自动搜索；另提供样例 CSV 下载 | 仓库根目录、`sample/试轧记录样例.csv`、`app/sample_data.py` |
| 交付前核对改动并自测关键功能 | 27 个 pytest 用例全过；真实 gunicorn HTTP 全流程冒烟；JS 语法与 DOM id 核对；见第六节实测记录 | `tests/`、本文档第六节 |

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
pytest -q                          # 实测：27 passed
```

数据库路径可用环境变量 `QUALITY_DB` 覆盖（默认 `<仓库>/data/quality.db`，
Docker 中由 compose 设为 `/app/data/quality.db`）。

---

## 四、网页操作说明

1. **① 上传试轧记录**：选择三列 CSV 后「上传并解析」；也可「下载样例 CSV」查看格式，
   或点顶部「载入样例试跑」。上传成功后显示档案名、段数、记录数与标注进度。
   顶部下拉可在多个历史档案间切换（数据互不影响）。
2. **② 逐段标注**：每段以芯片展示各测次偏差（偏厚橙色、偏薄蓝色）。
   - 选「稳定」→ 保存：该参数下该段全程不得报警；
   - 选「区间」→ 填首尾测次号（可直接用输入框 `datalist` 候选），保存；
   - 已保存标注显示绿色徽标与更新时间，再次修改即更正；「清除」可回到未标注。
   - 端点必须是本段真实存在的测次号且 `起≤止`，否则返回明确错误。
3. **③ 搜索**：填 `k 搜索上限`（0–200 的整数，默认 20）与 `h 搜索上限`
   （正整数，默认 200），点「开始搜索」。结果表每行一个可行 k：
   `h ∈ [h_min, h_max]`、区间内整数个数、一个 h 选择框（默认下限）与「选择该组」。
   没有可行参数时给出空结果提示（可放宽 h 上限或更正标注）。
   标注一旦更正，旧搜索结果会提示失效，需重新搜索。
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

复杂度：`O((k_max+1) · Σ段测次数)`，样例规模下毫秒级。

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
...........................
27 passed in 0.63s
```

覆盖：累计/归零/首次报警、测次乱序排序、小数偏差、区间边界手工推导
（k=0..5 的 h 区间逐值断言）、稳定段约束、非法上限、不符原因；
CSV 中文/BOM/GB18030/英文别名/缺列/重复/坏值/单位后缀；
API 全链路（健康检查、页面与静态资源、上传成功与 400、标注校验、
未标注拒搜、k>200 拒绝、搜索结果精确值、选参 409/200、报告 BOM 与各行首报、
**更正 HG-01 为 [6,7] 后下载返回 409 且仅列 HG-01「早于区间起点 6」、
恢复 [4,5] 后下载恢复 200**、多档案隔离、404）；报告 BOM 与 CSV 公式注入防护。

另用 `node --check static/js/app.js` 通过，并脚本核对 JS 引用的 24 个静态 DOM id
在 `templates/index.html` 中全部存在；`docker-compose.yml` 通过 PyYAML 解析。

### 6.4 真实 HTTP 冒烟（gunicorn，与 Dockerfile 同一 `run:application` 入口）

对运行中的服务用标准库脚本走完整流程，关键输出：

```
POST /api/datasets/sample            -> 201, 4 段 / 40 条 / labeled_count=4
PUT  四段标注                          -> 200
POST /search {k_max:20,h_max:200}    -> 200, feasible 5（数值同 6.2）
PUT  /selection {k:4,h:12}          -> 200, 四段 all ok
GET  /download                        -> 200, text/csv; charset=utf-8,
                                         Content-Disposition 含 filename*=UTF-8''…k4_h12.csv
GET  报告行：HG-01…4…符合 / HG-02…9…符合 / HG-03…无报警…符合 / HG-04…6…符合
PUT  HG-01 改标 [6,7]
GET  /preview                         -> valid=false,
                                         MISMATCH HG-01：实际首报 4，早于区间起点 6
GET  /download                        -> 409，error「所选参数 k=4、h=12 已不符合更正后的已保存标注…」
PUT  HG-01 恢复 [4,5]
GET  /download                        -> 200（903 字节，带 BOM）
```

`curl -F` 额外验证：中文文件名样例上传 201（档案名去掉 `.csv`）；
英文表头+小数+测次缺口 CSV 上传 201（2 段 3 条）；缺列 CSV 返回 400 与中文错误；
`h_max=1` 时搜索返回 `feasible_count=0`；`k_max=0` 仅返回 `k=0 [29,40]`。
`python run.py` 开发入口也在 5000 端口实测 `/api/health` 与 `/` 返回 200。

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
│   ├── engine.py              # 累计模型、h 边界推导、枚举搜索、逐段核验（纯函数）
│   ├── parser.py              # CSV 解码/表头别名/行校验
│   ├── db.py                  # SQLite schema 与 CRUD、领域结构组装
│   ├── report.py              # 班组 CSV 报告（BOM、公式注入缓解）
│   ├── sample_data.py         # 样例配套标注与预期结果（单一数据源）
│   └── main.py                # Flask 工厂、页面与全部 JSON/下载路由
├── templates/index.html       # 单页工作台（四步流程）
├── static/css/styles.css
├── static/js/app.js           # 原生 JS 交互（无构建步骤）
├── sample/试轧记录样例.csv     # 内置样例原始记录（UTF-8 BOM）
└── tests/                     # 27 个用例：engine/parser/report/api + 夹具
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

1. **Docker 未在构建沙箱内实跑**：该环境无 docker CLI/守护进程且无 root，
   无法执行 `docker compose up --build`；已用与 Dockerfile 相同的 gunicorn 目标、
   相同端口绑定方式完成等价实测。交付环境首次启动建议执行
   `docker compose up --build` 并访问 `/api/health`（compose 已配健康检查）。
   构建需能拉取 `python:3.11-slim` 与 PyPI 依赖。
2. 无浏览器自动化环境，前端未做真实浏览器点击回归；已通过 JS 语法检查、
   DOM id 一致性核对与后端 API 全链路测试，前端逻辑与 API 契约一一对应。
3. 未实现账号/权限/审计与多班组隔离；当前为单库多档案，适合内网单组使用。
4. 搜索为暴力枚举（k≤200），对单段数万测次以上的极端数据可再加向量化/缓存；
   质检试轧记录规模（每段数十条）无压力。
5. 下载产物为 CSV（Excel 友好），未提供 PDF/打印版式；如需可在 `app/report.py` 扩展。
6. 按协作约定，未主动执行 git commit；全部代码当前为工作区未跟踪/未提交状态，
   核对无误后可由交付方提交（提交信息建议包含本次功能与测试结论）。
