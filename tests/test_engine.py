"""核心累计模型与参数搜索的单元测试（含手工推导的边界用例）。"""

from decimal import Decimal

import pytest

from app.engine import (
    Label,
    SegmentSeries,
    cumulative_path,
    evaluate_selection,
    first_alarm_meas,
    search_parameters,
)


def series_from_pairs(key, pairs):
    return SegmentSeries.from_rows(key, [(m, Decimal(str(d))) for m, d in pairs])


def test_cumulative_path_basic_and_first_alarm():
    s = series_from_pairs("S", [(1, 10), (2, 10), (3, 10)])
    assert cumulative_path(s.measurements, k=2) == [
        Decimal("8"), Decimal("16"), Decimal("24")
    ]
    assert first_alarm_meas(s.measurements, 2, 15) == 2
    assert first_alarm_meas(s.measurements, 2, 24) == 3
    assert first_alarm_meas(s.measurements, 2, 25) is None


def test_floor_at_zero_and_reset():
    # 大负偏差把累计打回零，之后重新累计
    s = series_from_pairs("S", [(1, 5), (2, -100), (3, 10)])
    assert cumulative_path(s.measurements, k=0) == [
        Decimal("5"), Decimal("0"), Decimal("10")
    ]
    assert first_alarm_meas(s.measurements, 0, 10) == 3
    assert first_alarm_meas(s.measurements, 0, 11) is None


def test_ordering_by_meas_no_even_if_file_order_shuffled():
    s = series_from_pairs("S", [(3, 10), (1, 10), (2, 10)])
    assert [m.meas_no for m in s.measurements] == [1, 2, 3]
    assert first_alarm_meas(s.measurements, 2, 15) == 2


def test_decimal_deviations_support():
    s = series_from_pairs("S", [(1, "0.6"), (2, "0.6")])
    # k=0：路径 0.6, 1.2；h 为整数阈值
    assert cumulative_path(s.measurements, 0) == [Decimal("0.6"), Decimal("1.2")]
    assert first_alarm_meas(s.measurements, 0, 1) == 2
    assert first_alarm_meas(s.measurements, 0, 2) is None


def test_interval_bounds_are_contiguous_integer_range():
    # A 段：d=10 ×4，k 时路径为 10-k 的递增累计
    a = series_from_pairs("A", [(1, 10), (2, 10), (3, 10), (4, 10)])
    # B 段：低偏差，k=3 时每步净负，恒为 0 -> 稳定
    b = series_from_pairs("B", [(1, 1), (2, 1), (3, 1)])
    segments = {"A": a, "B": b}
    labels = {"A": Label("interval", 2, 3), "B": Label("stable")}

    results = search_parameters(segments, labels, k_max=5, h_max=100)
    by_k = {r.k: (r.h_min, r.h_max) for r in results}
    # 手工推导（A 的区间约束主导）：
    # k=0 -> h∈[11,30]; k=1 -> [10,27]; k=2 -> [9,24];
    # k=3 -> [8,21]; k=4 -> [7,18]; k=5 -> [6,15]
    assert by_k == {
        0: (11, 30),
        1: (10, 27),
        2: (9, 24),
        3: (8, 21),
        4: (7, 18),
        5: (6, 15),
    }

    # 边界点本身必须恰好落在标注区间内
    assert first_alarm_meas(a.measurements, 3, 8) == 2   # 下界 h_min
    assert first_alarm_meas(a.measurements, 3, 21) == 3  # 上界 h_max
    assert first_alarm_meas(a.measurements, 3, 7) == 1   # 低于下界 -> 首报过早
    assert first_alarm_meas(a.measurements, 3, 22) == 4  # 高于上界 -> 首报过晚


def test_stable_label_forces_h_above_peak():
    s = series_from_pairs("S", [(1, 2), (2, 1), (3, 3)])
    labels = {"S": Label("stable")}
    results = search_parameters({"S": s}, labels, k_max=1, h_max=50)
    assert {(r.k, r.h_min, r.h_max) for r in results} == {
        (0, 7, 50),   # k=0 峰值 6
        (1, 4, 50),   # k=1 路径 1,1,3 峰值 3
    }


def test_search_requires_complete_labels_and_valid_limits():
    s = series_from_pairs("S", [(1, 1)])
    with pytest.raises(ValueError, match="未标注"):
        search_parameters({"S": s}, {}, k_max=3, h_max=10)
    with pytest.raises(ValueError, match="k 搜索上限"):
        search_parameters({"S": s}, {"S": Label("stable")}, k_max=201, h_max=10)
    with pytest.raises(ValueError, match="k 搜索上限"):
        search_parameters({"S": s}, {"S": Label("stable")}, k_max=-1, h_max=10)
    with pytest.raises(ValueError, match="h 搜索上限"):
        search_parameters({"S": s}, {"S": Label("stable")}, k_max=3, h_max=0)


def test_evaluate_selection_reports_specific_mismatches():
    # 样例档案的复核标注（与 tests/conftest.py 的 CANONICAL_LABELS 一致）
    canonical = {
        "HG-01": ("interval", 4, 5),
        "HG-02": ("interval", 8, 9),
        "HG-03": ("stable", None, None),
        "HG-04": ("interval", 6, 7),
    }

    # 直接用样例数据构造领域结构
    from app.parser import load_sample_bytes, parse_csv

    parsed = parse_csv(load_sample_bytes())
    segments = {}
    for key in parsed.segment_keys():
        pairs = [(r.meas_no, r.deviation) for r in parsed.rows if r.seg_key == key]
        segments[key] = SegmentSeries.from_rows(key, pairs)
    labels = {
        key: Label(kind, start, end)
        for key, (kind, start, end) in canonical.items()
    }

    checks = evaluate_selection(segments, labels, k=4, h=12)
    assert all(c.ok for c in checks)
    alarm_by_key = {c.seg_key: c.first_alarm for c in checks}
    assert alarm_by_key == {"HG-01": 4, "HG-02": 9, "HG-03": None, "HG-04": 6}

    # 更正 HG-01 为更晚的区间后，原参数（实际首报 4）必须被判失效并给出原因
    labels["HG-01"] = Label("interval", 6, 7)
    checks = evaluate_selection(segments, labels, k=4, h=12)
    bad = [c for c in checks if not c.ok]
    assert len(bad) == 1
    assert bad[0].seg_key == "HG-01"
    assert "早于区间起点 6" in bad[0].reason

    # HG-03 改成区间标注但 k=4,h=12 下全程无报警 -> 无报警类不符
    labels["HG-03"] = Label("interval", 1, 3)
    checks = evaluate_selection(segments, labels, k=4, h=12)
    reasons = {c.seg_key: c.reason for c in checks if not c.ok}
    assert "HG-03" in reasons and "全程无报警" in reasons["HG-03"]
