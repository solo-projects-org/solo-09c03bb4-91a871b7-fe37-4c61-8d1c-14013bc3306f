"""试轧 CSV 解析。

支持的表头别名（规范化后匹配，忽略大小写、空白与括号中的单位）：
- 换辊段号：换辊段号 / 换辊段 / 段号 / segment / segment_no ...
- 测次号：  测次号 / 测次 / 测量次 / measurement_no / meas_no / pass ...
- 厚度偏差：厚度偏差 / 偏差 / thickness_deviation / deviation / dev_um ...

编码依次尝试 utf-8-sig、utf-8、gb18030（兼容 Excel 另存的中文 CSV）。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import BinaryIO

SEGMENT_FIELD = "segment"
MEAS_FIELD = "meas"
DEV_FIELD = "dev"

HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    SEGMENT_FIELD: (
        "换辊段号", "换辊段", "辊段号", "段号", "换辊段编号", "段编号",
        "segment", "segmentno", "segmentid", "rollchangesegment",
        "rollsegment", "segmentkey",
    ),
    MEAS_FIELD: (
        "测次号", "测次", "测量次号", "测量次", "测次序号", "测量序号", "测量号",
        "measurementno", "measurement", "measno", "meas", "passno", "pass",
        "sequenceno", "seq",
    ),
    DEV_FIELD: (
        "厚度偏差", "厚度偏差值", "偏差", "厚度偏差um", "厚度偏差μm",
        "厚度差", "thicknessdeviation", "deviation", "devum", "dev",
        "thicknessdev",
    ),
}

FIELD_CN = {
    SEGMENT_FIELD: "换辊段号",
    MEAS_FIELD: "测次号",
    DEV_FIELD: "厚度偏差",
}


class CSVParseError(ValueError):
    """CSV 结构或内容不合法，message 可直接展示给用户。"""


@dataclass(frozen=True)
class ParsedRow:
    row_no: int
    seg_key: str
    meas_no: int
    deviation: Decimal


@dataclass(frozen=True)
class ParsedCSV:
    headers: tuple[str, ...]
    rows: tuple[ParsedRow, ...]

    def segment_keys(self) -> list[str]:
        seen: list[str] = []
        for r in self.rows:
            if r.seg_key not in seen:
                seen.append(r.seg_key)
        return seen


def normalize_header(text: str) -> str:
    """表头规范化：去 BOM/空白、去括号单位、小写。"""
    text = text.strip().lstrip("﻿")
    text = re.sub(r"[（(][^（）()]*[)）]", "", text)
    text = re.sub(r"[\s　]+", "", text)
    return text.lower()


def map_headers(headers: list[str]) -> dict[str, int]:
    """把原始表头映射到三个标准字段，返回 field -> 列索引。"""
    alias_to_field: dict[str, str] = {}
    for field, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            alias_to_field[normalize_header(alias)] = field

    mapping: dict[str, int] = {}
    normalized_headers = [normalize_header(h) for h in headers]
    for idx, norm in enumerate(normalized_headers):
        field = alias_to_field.get(norm)
        if field is not None and field not in mapping:
            mapping[field] = idx
    return mapping


def decode_csv_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def parse_meas_no(raw: str, row_no: int) -> int:
    s = raw.strip()
    if not s:
        raise CSVParseError(f"第 {row_no} 行：测次号为空")
    if re.fullmatch(r"[+-]?\d+", s):
        value = int(s)
    else:
        try:
            dec = Decimal(s)
        except InvalidOperation:
            raise CSVParseError(f"第 {row_no} 行：测次号「{raw}」不是整数")
        if not dec.is_finite() or dec != dec.to_integral_value():
            raise CSVParseError(f"第 {row_no} 行：测次号「{raw}」必须是正整数")
        value = int(dec)
    if value < 1:
        raise CSVParseError(f"第 {row_no} 行：测次号「{raw}」必须为正整数")
    return value


def parse_deviation(raw: str, row_no: int) -> Decimal:
    s = raw.strip()
    # 容忍 "12 μm" / "12um" / "＋3" 之类写法
    s = s.replace("＋", "+").replace("－", "-")
    s = re.sub(r"(?i)\s*(μm|um|微米)\s*$", "", s)
    if not s:
        raise CSVParseError(f"第 {row_no} 行：厚度偏差为空")
    try:
        dec = Decimal(s)
    except InvalidOperation:
        raise CSVParseError(f"第 {row_no} 行：厚度偏差「{raw}」不是数值")
    if not dec.is_finite():
        raise CSVParseError(f"第 {row_no} 行：厚度偏差「{raw}」不是有限数值")
    return dec


def parse_csv(data: bytes | str | BinaryIO) -> ParsedCSV:
    """解析 CSV 字节/文本/文件对象，返回结构化记录。"""
    if hasattr(data, "read"):
        data = data.read()
    if isinstance(data, bytes):
        text = decode_csv_bytes(data)
    else:
        text = data

    reader = csv.reader(io.StringIO(text))
    raw_rows = [row for row in reader]
    # 去掉完全空白的行
    raw_rows = [row for row in raw_rows if any(cell.strip() for cell in row)]
    if not raw_rows:
        raise CSVParseError("CSV 内容为空，未找到表头")

    headers = [h.strip() for h in raw_rows[0]]
    mapping = map_headers(headers)
    missing = [FIELD_CN[f] for f in (SEGMENT_FIELD, MEAS_FIELD, DEV_FIELD) if f not in mapping]
    if missing:
        found = "、".join(headers) if headers else "（无表头）"
        raise CSVParseError(
            f"CSV 缺少必需列：{'、'.join(missing)}。实际表头为：{found}。"
            "请确认包含「换辊段号、测次号、厚度偏差」三列。"
        )

    rows: list[ParsedRow] = []
    seen: set[tuple[str, int]] = set()
    for offset, raw in enumerate(raw_rows[1:], start=2):
        # 行内单元格不足时按空串处理，便于给出准确报错
        def cell(field: str) -> str:
            idx = mapping[field]
            return raw[idx] if idx < len(raw) else ""

        seg_key = cell(SEGMENT_FIELD).strip()
        if not seg_key:
            raise CSVParseError(f"第 {offset} 行：换辊段号为空")
        meas_no = parse_meas_no(cell(MEAS_FIELD), offset)
        deviation = parse_deviation(cell(DEV_FIELD), offset)

        key = (seg_key, meas_no)
        if key in seen:
            raise CSVParseError(
                f"第 {offset} 行：段「{seg_key}」的测次号 {meas_no} 重复，"
                "同一段内测次号必须唯一"
            )
        seen.add(key)
        rows.append(ParsedRow(offset, seg_key, meas_no, deviation))

    if not rows:
        raise CSVParseError("CSV 只有表头，没有试轧数据行")

    return ParsedCSV(headers=tuple(headers), rows=tuple(rows))


def load_sample_bytes() -> bytes:
    """读取仓库内置样例 CSV（与页面“下载样例 CSV”同源）。"""
    path = Path(__file__).resolve().parent.parent / "sample" / "试轧记录样例.csv"
    return path.read_bytes()
