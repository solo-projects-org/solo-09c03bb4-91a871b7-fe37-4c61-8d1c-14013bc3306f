"""CSV 解析测试：中文表头、BOM、别名、编码与错误输入。"""

import pytest

from app.parser import CSVParseError, load_sample_bytes, parse_csv


def test_parse_builtin_sample():
    parsed = parse_csv(load_sample_bytes())
    assert parsed.headers[0].lstrip("﻿") == "换辊段号"
    assert len(parsed.rows) == 40
    assert parsed.segment_keys() == ["HG-01", "HG-02", "HG-03", "HG-04"]
    first = parsed.rows[0]
    assert (first.seg_key, first.meas_no) == ("HG-01", 1)
    assert first.deviation == 6
    # 负偏差保留
    neg = [r for r in parsed.rows if r.seg_key == "HG-02" and r.meas_no == 3][0]
    assert neg.deviation == -2


def test_parse_english_headers_with_bom_and_decimal():
    data = "﻿segment,measurement,deviation\nA,1,2.5\nA,2,-1.25\n".encode("utf-8")
    parsed = parse_csv(data)
    assert parsed.segment_keys() == ["A"]
    assert [(r.meas_no, str(r.deviation)) for r in parsed.rows] == [
        (1, "2.5"),
        (2, "-1.25"),
    ]


def test_parse_gb18030_encoded_chinese_headers():
    text = "换辊段号,测次号,厚度偏差\n段甲,1,3\n段甲,2,-4\n"
    parsed = parse_csv(text.encode("gb18030"))
    assert parsed.segment_keys() == ["段甲"]
    assert parsed.rows[1].deviation == -4


def test_missing_required_column():
    with pytest.raises(CSVParseError, match="缺少必需列"):
        parse_csv("换辊段号,测次号,温度\nA,1,10\n")


def test_duplicate_measurement_rejected():
    with pytest.raises(CSVParseError, match="重复"):
        parse_csv("换辊段号,测次号,厚度偏差\nA,1,1\nA,1,2\n")


def test_bad_deviation_and_meas_no():
    with pytest.raises(CSVParseError, match="厚度偏差"):
        parse_csv("换辊段号,测次号,厚度偏差\nA,1,abc\n")
    with pytest.raises(CSVParseError, match="测次号"):
        parse_csv("换辊段号,测次号,厚度偏差\nA,x,1\n")


def test_empty_file_and_header_only():
    with pytest.raises(CSVParseError):
        parse_csv("")
    with pytest.raises(CSVParseError, match="没有试轧数据"):
        parse_csv("换辊段号,测次号,厚度偏差\n")


def test_tolerates_unit_suffix_and_fullwidth_sign():
    parsed = parse_csv("换辊段号,测次号,厚度偏差\nA,1,＋3 μm\nA,2,-2um\n")
    assert [str(r.deviation) for r in parsed.rows] == ["3", "-2"]
