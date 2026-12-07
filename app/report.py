"""班组下载报告（UTF-8 BOM CSV，Excel 可直接打开）。"""

from __future__ import annotations

import csv
import io
from datetime import datetime

from .engine import SegmentCheck


def csv_safe_cell(value) -> str:
    """防止用户可控文本被 Excel 当作公式执行（CSV 公式注入缓解）。

    以 =、+、-、@、制表/回车开头的单元格前加单引号，Excel 会按文本处理。
    """
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def build_report_csv(
    *,
    dataset_name: str,
    dataset_id: int,
    k: int,
    h: int,
    checks: list[SegmentCheck],
) -> bytes:
    """生成参数报告 CSV 字节（含 BOM）。

    每行一个换辊段，附标注要求与该参数下的实际首报测次（或“无报警”）。
    调用方仅在全部核验通过时下载，因此“判定”列均为符合；仍保留该列以便班组核对。
    """
    buf = io.StringIO()
    writer = csv.writer(buf)

    writer.writerow(["铝板厚度预警参数报告"])
    writer.writerow(["试轧档案", csv_safe_cell(dataset_name)])
    writer.writerow(["档案编号", dataset_id])
    writer.writerow(["生成时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    writer.writerow(["预警参数", f"k={k} μm/测次（逐测次扣减），h={h} μm（累计报警阈值）"])
    writer.writerow(
        [
            "计算规则",
            "每段从零起：累计=max(0, 上轮累计+厚度偏差-k)；累计首次≥h 时记录该测次为首报测次",
        ]
    )
    writer.writerow([])
    writer.writerow(
        [
            "换辊段号",
            "标注要求",
            "参数k(μm)",
            "报警阈值h(μm)",
            "各段首报测次",
            "段内最大累计(μm)",
            "与标注核对",
        ]
    )

    for c in checks:
        writer.writerow(
            [
                csv_safe_cell(c.seg_key),
                c.label.requirement_text(),
                k,
                h,
                c.first_alarm_text,
                format(c.max_accum, "f"),
                "符合" if c.ok else "不符：" + (c.reason or ""),
            ]
        )

    writer.writerow([])
    writer.writerow(
        [
            "说明",
            "本报告由已保存的试轧记录与标注实时计算；若标注更正导致所选参数失效，系统将拒绝下载。",
        ]
    )

    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def report_filename(dataset_id: int, k: int, h: int) -> str:
    return f"铝板厚度预警报告_档案{dataset_id}_k{k}_h{h}.csv"
