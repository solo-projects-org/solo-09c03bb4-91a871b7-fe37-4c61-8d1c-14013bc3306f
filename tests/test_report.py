"""班组报告 CSV 生成测试。"""

from decimal import Decimal

from app.engine import Label, SegmentCheck
from app.report import build_report_csv, csv_safe_cell


def test_csv_safe_cell_neutralizes_formula_prefixes():
    assert csv_safe_cell("HG-01") == "HG-01"
    assert csv_safe_cell("=1+1") == "'=1+1"
    assert csv_safe_cell("+1") == "'+1"
    assert csv_safe_cell("-1") == "'-1"
    assert csv_safe_cell("@SUM(A1)") == "'@SUM(A1)"


def test_build_report_contains_all_segments_and_bom():
    checks = [
        SegmentCheck("HG-01", Label("interval", 4, 5), 4, Decimal("63"), True),
        SegmentCheck("HG-03", Label("stable"), None, Decimal("0"), True),
    ]
    data = build_report_csv(
        dataset_name="=evil", dataset_id=7, k=4, h=12, checks=checks
    )
    assert data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    assert "'=evil" in text          # 档案名公式前缀被中和
    assert "HG-01" in text and "4" in text
    assert "HG-03" in text and "无报警" in text
    assert "k=4" in text and "h=12" in text
