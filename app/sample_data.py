"""内置样例的配套复核标注。

样例 CSV（sample/试轧记录样例.csv）只有原始试轧记录；
「载入样例试跑」接口会把下面这套已复核标注一并保存，方便一键试跑完整流程。
标注在网页上仍可随时更正或清除；通过「上传 CSV」入口上传同一份文件时不会预填标注。

这套标注在 k=4、h=12 下的实际首报测次为：
HG-01 -> 4（区间 [4,5]），HG-02 -> 9（区间 [8,9]），
HG-03 -> 无报警（稳定），HG-04 -> 6（区间 [6,7]）。
"""

from __future__ import annotations

# seg_key -> (kind, start, end)；stable 时 start/end 为 None
SAMPLE_LABELS: dict[str, tuple[str, int | None, int | None]] = {
    "HG-01": ("interval", 4, 5),
    "HG-02": ("interval", 8, 9),
    "HG-03": ("stable", None, None),
    "HG-04": ("interval", 6, 7),
}

# 用默认搜索上限（k<=20, h<=200）得到的可行结果，供文档与自测对照
SAMPLE_EXPECTED_SEARCH = [
    {"k": 0, "h_min": 29, "h_max": 40},
    {"k": 1, "h_min": 24, "h_max": 32},
    {"k": 2, "h_min": 19, "h_max": 24},
    {"k": 3, "h_min": 14, "h_max": 18},
    {"k": 4, "h_min": 12, "h_max": 12},
]

SAMPLE_CANONICAL_SELECTION = {"k": 4, "h": 12}
SAMPLE_EXPECTED_FIRST_ALARM = {
    "HG-01": 4,
    "HG-02": 9,
    "HG-03": None,
    "HG-04": 6,
}
