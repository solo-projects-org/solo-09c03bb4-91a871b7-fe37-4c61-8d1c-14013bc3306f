"""连号同值区间加速、跳号口径、入档原子性与旧 SQLite 档案兼容的自测。

对应本次改动的三条必测场景：
1. 整段整数微米且长距离同值 -> 区间拉长后搜索结果与逐点原口径一致，
   首次搜索读取的实测记录数与累计次数不增反降；
2. 测次跳号 -> 缺口不累计，切点沿用前一实测累计，端点落在区间内部也按原口径列 h；
3. 实测与供搜索区间同事务入档，写入失败时整份新档不可见；
另覆盖小数偏差段/旧 SQLite 档案仍走原口径，以及改标重查链路。
"""

from __future__ import annotations

import io
import sqlite3
import time
from decimal import Decimal

import pytest

from app.engine import (
    Label,
    SearchStats,
    SegmentSeries,
    build_runs,
    label_h_bounds,
    runs_label_h_bounds,
    search_parameters,
)
from app.parser import parse_csv


# ---------------------------------------------------------------------------
# 参考实现：改动前的逐点枚举循环（保留原口径作为等价性 oracle）
# ---------------------------------------------------------------------------


def brute_force_search(segments, labels, k_max, h_max):
    results = []
    for k in range(k_max + 1):
        lo, hi = 1, h_max
        for key, series in segments.items():
            seg_lo, seg_hi = label_h_bounds(series, labels[key], k, h_max)
            lo = max(lo, seg_lo)
            hi = min(hi, seg_hi)
            if lo > hi:
                break
        if lo <= hi:
            results.append((k, lo, hi))
    return results


def pairs_of(pairs):
    return [(m, Decimal(str(d))) for m, d in pairs]


# ---------------------------------------------------------------------------
# 1. 连号同值区间的压缩规则
# ---------------------------------------------------------------------------


def test_build_runs_extends_consecutive_equal_integer_interval():
    s = SegmentSeries.from_rows(
        "L", pairs_of([(1, 7), (2, 7), (3, 7), (4, 7), (5, 8), (6, 8)])
    )
    runs = build_runs(s.measurements)
    assert [(r.start_no, r.end_no, str(r.deviation), r.count) for r in runs] == [
        (1, 4, "7", 4),
        (5, 6, "8", 2),
    ]


def test_build_runs_splits_at_gap_even_when_value_equal():
    # 1-2 连号同值；缺 3；4-5 虽同为 7 但被跳号断开；6 变值
    s = SegmentSeries.from_rows(
        "G", pairs_of([(1, 7), (2, 7), (4, 7), (5, 7), (6, 9)])
    )
    runs = build_runs(s.measurements)
    assert [(r.start_no, r.end_no, r.count) for r in runs] == [
        (1, 2, 2),
        (4, 5, 2),
        (6, 6, 1),
    ]


def test_plan_runs_only_for_all_integer_segments():
    from app.db import plan_segment_runs

    parsed = parse_csv(
        "换辊段号,测次号,厚度偏差\n"
        "INT,1,7\nINT,2,7.0\nINT,3,8\n"
        "DEC,1,0.5\nDEC,2,0.5\n"
    )
    plan = plan_segment_runs(parsed)
    assert "INT" in plan and "DEC" not in plan
    assert [(s, e, dev, cnt) for s, e, dev, cnt in plan["INT"]] == [
        (1, 2, "7", 2),  # Decimal('7') 与 Decimal('7.0') 数值相等，并入同值区间
        (3, 3, "8", 1),
    ]


# ---------------------------------------------------------------------------
# 2. 闭式区间边界与逐点原口径逐 k、逐标注等价（含端点落在 run 内部/缺口）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pairs,label",
    [
        # 超长同值 run，端点落在 run 内部
        ([(m, 7) for m in range(1, 5001)], Label("interval", 1234, 4321)),
        # 同值 run 但 k 超过偏差（净增量为负，归零分支）
        ([(m, 3) for m in range(1, 3001)], Label("interval", 100, 2999)),
        # 多 run 变值 + 跳号
        (
            [(1, 10), (2, 10), (3, 10), (5, 4), (6, 4), (7, -2), (9, 12), (10, 12)],
            Label("interval", 2, 9),
        ),
        # 端点恰好落在跳号缺口（3、8 不是实测号），原口径按测次号比较
        (
            [(1, 7), (2, 7), (4, 7), (5, 7), (9, 2)],
            Label("interval", 3, 8),
        ),
        # 稳定标注 + 负偏差归零
        ([(1, 5), (2, -100), (3, 10), (4, 10)], Label("stable")),
        # 小数偏差段（闭式助手同样应等价；搜索主路径对小数仍走逐点）
        ([(1, "0.6"), (2, "0.6"), (3, "1.25"), (4, "1.25")], Label("interval", 1, 4)),
    ],
)
def test_fast_bounds_match_pointwise_for_every_k(pairs, label):
    series = SegmentSeries.from_rows("S", pairs_of(pairs))
    runs = build_runs(series.measurements)
    for k in range(0, 41):
        expected = label_h_bounds(series, label, k, 1_000_000)
        actual = runs_label_h_bounds(runs, label, k, 1_000_000)
        assert actual == expected, (
            f"k={k} label={label} expected={expected} actual={actual}"
        )


def test_search_results_fast_and_brute_force_identical_randomish_domain():
    segments = {
        "A": SegmentSeries.from_rows("A", pairs_of([(m, 7) for m in range(1, 8001)])),
        "B": SegmentSeries.from_rows(
            "B", pairs_of([(1, 2), (2, 2), (3, 2), (5, 9), (6, 9), (7, 9), (9, -4)])
        ),
        "C": SegmentSeries.from_rows(
            "C", pairs_of([(1, "0.6"), (2, "0.6"), (3, "1.1"), (4, "1.1")])
        ),
    }
    labels = {
        "A": Label("interval", 3000, 5000),
        "B": Label("interval", 2, 6),
        "C": Label("stable"),
    }
    expected = brute_force_search(segments, labels, 30, 1_000_000)
    stats = SearchStats()
    got = search_parameters(segments, labels, 30, 1_000_000, stats=stats)
    assert [(r.k, r.h_min, r.h_max) for r in got] == expected
    # A、B 为整数段走加速；C 含小数走逐点（合并遇不可行会提前 break，
    # 计数只反映真实执行到的段，这里核对分类与计数口径即可）
    assert stats.fast_segments == 2
    assert stats.pointwise_segments == 1
    assert stats.pointwise_accumulations % len(segments["C"].measurements) == 0


def test_decimal_single_segment_counts_pointwise_accumulations():
    series = SegmentSeries.from_rows(
        "C", pairs_of([(1, "0.6"), (2, "0.6"), (3, "1.1"), (4, "1.1")])
    )
    stats = SearchStats()
    search_parameters(
        {"C": series}, {"C": Label("interval", 1, 4)}, 5, 100, stats=stats
    )
    assert stats.fast_segments == 0
    assert stats.pointwise_segments == 1
    assert stats.pointwise_accumulations == 6 * 4


def test_gap_carry_forward_semantics_explicit():
    # 实测：1:7, 2:7,（缺 3）, 4:7, 5:7
    series = SegmentSeries.from_rows("G", pairs_of([(1, 7), (2, 7), (4, 7), (5, 7)]))
    runs = build_runs(series.measurements)
    # k=0 逐点路径：7, 14, 21, 28（缺号 3 不产生累计）
    # 标注 [2,5]：m<2 最大 A=7 -> h 下界 8；m<=5 最大 A=28 -> h 上界 28
    lo, hi = runs_label_h_bounds(runs, Label("interval", 2, 5), 0, 1_000_000)
    assert (lo, hi) == (8, 28)
    # 端点落在缺口内的标注 [3,4]：m<3 只含 #1/#2（峰值 14）；m<=4 含 #4（21）
    lo, hi = runs_label_h_bounds(runs, Label("interval", 3, 4), 0, 1_000_000)
    assert (lo, hi) == (15, 21)
    # 与原口径完全一致
    assert label_h_bounds(series, Label("interval", 3, 4), 0, 1_000_000) == (15, 21)
    from app.engine import first_alarm_meas

    assert first_alarm_meas(series.measurements, 0, 8) == 2
    assert first_alarm_meas(series.measurements, 0, 28) == 5
    assert first_alarm_meas(series.measurements, 0, 29) is None


# ---------------------------------------------------------------------------
# 3. 长卷同值区间拉长：结果正确、工作量不增加、耗时受控
# ---------------------------------------------------------------------------


def test_long_constant_run_search_matches_closed_form_and_counters():
    n = 50_000
    series = SegmentSeries.from_rows("LONG", pairs_of([(m, 7) for m in range(1, n + 1)]))
    label = Label("interval", 20_000, 40_000)
    stats = SearchStats()

    t0 = time.perf_counter()
    results = search_parameters(
        {"LONG": series}, {"LONG": label}, 200, 1_000_000, stats=stats
    )
    elapsed = time.perf_counter() - t0

    # 与逐点 oracle 在较小 k 范围内核对（50k×11 次逐点，成本可接受）
    small = search_parameters(
        {"LONG": series}, {"LONG": label}, 10, 1_000_000
    )
    assert [(r.k, r.h_min, r.h_max) for r in results if r.k <= 10] == [
        (r.k, r.h_min, r.h_max) for r in small
    ]

    # k=0..6 时 q=7-k>0，h 范围为 [(7-k)*(a-1)+1, (7-k)*b]；
    # k=7 时 q=0 路径恒 0 -> lo=1>hi=0 不可行；k>=7 净增量<=0 且首个点即归零，均不可行
    by_k = {r.k: (r.h_min, r.h_max) for r in results}
    assert [r.k for r in results] == list(range(7))
    assert by_k[0] == (7 * 19_999 + 1, 7 * 40_000)
    assert by_k[4] == (3 * 19_999 + 1, 3 * 40_000)
    assert by_k[6] == (1 * 19_999 + 1, 1 * 40_000)

    # 工作量 invariant：快速路径零逐点累计、只处理 1 个区间
    assert stats.run_intervals_total == 1
    assert stats.fast_segments == 1
    assert stats.pointwise_segments == 0
    assert stats.pointwise_accumulations == 0
    assert stats.baseline_accumulations == 201 * n
    assert stats.run_visits == 201 * 2  # 每个 k 两次切点扫描，每次访问 1 个 run
    assert elapsed < 5.0, f"长卷搜索耗时 {elapsed:.3f}s 超出加速预期"


# ---------------------------------------------------------------------------
# 4. API 端到端：新档案入档区间 -> 首次搜索不读实测行 -> 改标重查
# ---------------------------------------------------------------------------


def _upload_long_constant(client, n=10_000, dev="7"):
    buf = io.StringIO()
    buf.write("换辊段号,测次号,厚度偏差\n")
    for m in range(1, n + 1):
        buf.write(f"LONG,{m},{dev}\n")
    data = buf.getvalue().encode("utf-8-sig")
    resp = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(data), "长卷同值.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return resp.get_json()["id"]


def test_new_archive_long_run_first_search_uses_runs_and_matches_brute(client):
    n = 10_000
    did = _upload_long_constant(client, n)

    state = client.get(f"/api/datasets/{did}/state").get_json()
    seg = state["segments"][0]
    assert seg["seg_key"] == "LONG"
    assert len(seg["measurements"]) == n  # 实测仍完整入档、可逐测次查看
    assert seg["runs"] == [
        {"start": 1, "end": n, "deviation": "7", "count": n}
    ]

    sid = seg["id"]
    resp = client.put(
        f"/api/segments/{sid}/label",
        json={"kind": "interval", "start": 4000, "end": 6000},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)

    t0 = time.perf_counter()
    resp = client.post(
        f"/api/datasets/{did}/search",
        json={"k_max": 200, "h_max": 1_000_000},
    )
    wall = time.perf_counter() - t0
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()

    stats = body["stats"]
    assert stats["measurement_records_read"] == 0       # 首次搜索未逐行读实测
    assert stats["run_intervals_read"] == 1
    assert stats["raw_measurement_total"] == n
    assert stats["pointwise_accumulations"] == 0        # 没有逐点累计
    assert stats["baseline_pointwise_accumulations"] == 201 * n
    assert stats["fast_segments"] == 1
    assert stats["elapsed_ms"] < 1000
    assert wall < 5.0

    # 与逐点 oracle（同一份实测）在全部 k 上逐值一致
    series = SegmentSeries.from_rows("LONG", pairs_of([(m, 7) for m in range(1, n + 1)]))
    expected = brute_force_search(
        {"LONG": series}, {"LONG": Label("interval", 4000, 6000)}, 200, 1_000_000
    )
    assert [(r["k"], r["h_min"], r["h_max"]) for r in body["results"]] == expected

    # 改标为区间内部另一位置后重查：h 范围随之按原口径变化，仍走区间加速
    resp = client.put(
        f"/api/segments/{sid}/label",
        json={"kind": "interval", "start": 1000, "end": 1500},
    )
    assert resp.status_code == 200
    resp2 = client.post(
        f"/api/datasets/{did}/search", json={"k_max": 20, "h_max": 1_000_000}
    )
    assert resp2.status_code == 200
    body2 = resp2.get_json()
    expected2 = brute_force_search(
        {"LONG": series}, {"LONG": Label("interval", 1000, 1500)}, 20, 1_000_000
    )
    assert [(r["k"], r["h_min"], r["h_max"]) for r in body2["results"]] == expected2
    assert body2["stats"]["measurement_records_read"] == 0


def test_gapped_archive_api_uses_split_runs_and_keeps_strict_endpoint_rule(client):
    csv = (
        "换辊段号,测次号,厚度偏差\n"
        "G1,1,7\nG1,2,7\nG1,4,7\nG1,5,7\n"
    ).encode("utf-8")
    up = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(csv), "跳号.csv")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 201, up.get_data(as_text=True)
    did = up.get_json()["id"]
    state = client.get(f"/api/datasets/{did}/state").get_json()
    seg = state["segments"][0]
    assert [(r["start"], r["end"], r["count"]) for r in seg["runs"]] == [
        (1, 2, 2),
        (4, 5, 2),
    ]

    # 端点必须是真实存在的测次号（既有口径不变）：缺口里的 3 仍被拒
    resp = client.put(
        f"/api/segments/{seg['id']}/label",
        json={"kind": "interval", "start": 3, "end": 4},
    )
    assert resp.status_code == 400 and "存在的测次号" in resp.get_json()["error"]

    # 合法端点 [2,4]（跨缺口）搜索与逐点口径一致
    resp = client.put(
        f"/api/segments/{seg['id']}/label",
        json={"kind": "interval", "start": 2, "end": 4},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    resp = client.post(f"/api/datasets/{did}/search", json={"k_max": 10, "h_max": 1000})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    series = SegmentSeries.from_rows(
        "G1", pairs_of([(1, 7), (2, 7), (4, 7), (5, 7)])
    )
    expected = brute_force_search(
        {"G1": series}, {"G1": Label("interval", 2, 4)}, 10, 1000
    )
    assert [(r["k"], r["h_min"], r["h_max"]) for r in body["results"]] == expected
    assert body["stats"]["run_intervals_read"] == 2
    assert body["stats"]["measurement_records_read"] == 0


def test_decimal_segment_archive_falls_back_to_pointwise(client):
    csv = (
        "换辊段号,测次号,厚度偏差\n"
        "D1,1,0.6\nD1,2,0.6\nD1,3,1.25\n"
    ).encode("utf-8")
    up = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(csv), "小数段.csv")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 201
    did = up.get_json()["id"]
    state = client.get(f"/api/datasets/{did}/state").get_json()
    seg = state["segments"][0]
    assert seg["runs"] == []  # 含小数 -> 不写整数连号区间
    client.put(
        f"/api/segments/{seg['id']}/label",
        json={"kind": "interval", "start": 1, "end": 3},
    )
    resp = client.post(f"/api/datasets/{did}/search", json={"k_max": 5, "h_max": 100})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    stats = resp.get_json()["stats"]
    assert stats["measurement_records_read"] == 3
    assert stats["run_intervals_read"] == 0
    assert stats["pointwise_segments"] == 1
    assert stats["pointwise_accumulations"] == 6 * 3


# ---------------------------------------------------------------------------
# 5. 写入失败 -> 整份新档不可见（同事务回滚）
# ---------------------------------------------------------------------------


def test_upload_write_failure_rolls_back_whole_dataset(tmp_path, monkeypatch):
    # 独立库 + 非 TESTING 应用，使未捕获的写入异常走注册的 500 JSON 处理器
    db_path = tmp_path / "atomic_quality.db"
    monkeypatch.setenv("QUALITY_DB", str(db_path))
    from app import db as db_mod
    from app.main import create_app

    application = create_app()
    client = application.test_client()

    # 让区间计划产生违反 segment_runs CHECK(run_count = end-start+1) 的数据，
    # 使事务在写入供搜索区间时失败（实测行已先插入，必须一并回滚）。
    real_plan = db_mod.plan_segment_runs

    def bad_plan(_parsed):
        return {"S1": [(1, 2, "7", 99)]}

    monkeypatch.setattr(db_mod, "plan_segment_runs", bad_plan)
    csv = "换辊段号,测次号,厚度偏差\nS1,1,7\nS1,2,7\n".encode("utf-8")
    resp = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(csv), "入档失败.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 500
    assert "error" in resp.get_json()
    monkeypatch.setattr(db_mod, "plan_segment_runs", real_plan)  # 恢复写入逻辑

    # 列表中看不到这份新档
    listing = client.get("/api/datasets").get_json()
    assert listing == []

    # 直接检查 SQLite 文件：四张表均无该档案的任何残留（整份新档不可见）
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM datasets").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM segments").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM measurements").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM segment_runs").fetchone()[0] == 0
    finally:
        conn.close()

    # 失败后同一数据库仍可正常上传下一份档案（事务/连接状态未被污染）
    ok = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(
            "换辊段号,测次号,厚度偏差\nOK,1,3\nOK,2,4\n".encode("utf-8")
        ), "恢复档案.csv")},
        content_type="multipart/form-data",
    )
    assert ok.status_code == 201, ok.get_data(as_text=True)
    assert client.get("/api/datasets").get_json()[0]["name"] == "恢复档案"


# ---------------------------------------------------------------------------
# 6. 旧 SQLite 档案（基线 schema，无 segment_runs）照常搜索
# ---------------------------------------------------------------------------


OLD_SCHEMA = """
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    is_sample INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    seg_key TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    UNIQUE (dataset_id, seg_key)
);
CREATE TABLE measurements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    segment_id INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    meas_no INTEGER NOT NULL,
    deviation TEXT NOT NULL,
    UNIQUE (segment_id, meas_no)
);
CREATE TABLE labels (
    segment_id INTEGER PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('stable', 'interval')),
    start_meas INTEGER,
    end_meas INTEGER,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE selections (
    dataset_id INTEGER PRIMARY KEY REFERENCES datasets(id) ON DELETE CASCADE,
    k INTEGER NOT NULL CHECK (k >= 0 AND k <= 200),
    h INTEGER NOT NULL CHECK (h >= 1),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""


def test_legacy_sqlite_archive_searches_as_before(tmp_path, monkeypatch):
    old_db = tmp_path / "legacy_quality.db"
    conn = sqlite3.connect(old_db)
    try:
        conn.executescript(OLD_SCHEMA)
        conn.execute("INSERT INTO datasets (id, name) VALUES (1, '旧版长卷档案')")
        conn.execute(
            "INSERT INTO segments (id, dataset_id, seg_key, sort_order) VALUES (1, 1, 'OLD-1', 0)"
        )
        conn.executemany(
            "INSERT INTO measurements (segment_id, meas_no, deviation) VALUES (1, ?, ?)",
            [(1, "7"), (2, "7"), (3, "7"), (4, "7")],
        )
        conn.execute(
            "INSERT INTO labels (segment_id, kind, start_meas, end_meas) VALUES (1, 'interval', 2, 3)"
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setenv("QUALITY_DB", str(old_db))
    from app.main import create_app

    application = create_app()
    application.config.update(TESTING=True)
    client = application.test_client()

    # 启动迁移为旧库补上 segment_runs 表，但旧档案没有区间数据
    state = client.get("/api/datasets/1/state")
    assert state.status_code == 200
    seg = state.get_json()["segments"][0]
    assert seg["runs"] == []
    assert len(seg["measurements"]) == 4

    resp = client.post("/api/datasets/1/search", json={"k_max": 2, "h_max": 100})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    # 手工原口径：d=7，[2,3]
    # k=0 -> h∈[8,21]；k=1 -> [7,18]；k=2 -> [6,15]
    assert [(r["k"], r["h_min"], r["h_max"]) for r in body["results"]] == [
        (0, 8, 21),
        (1, 7, 18),
        (2, 6, 15),
    ]
    stats = body["stats"]
    assert stats["run_intervals_read"] == 0
    assert stats["measurement_records_read"] == 4
    # 引擎对整段整数的旧档案现场压缩加速，结果与逐点一致
    assert stats["fast_segments"] == 1
