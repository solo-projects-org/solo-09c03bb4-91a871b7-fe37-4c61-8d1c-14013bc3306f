"""厚度预警累计模型与参数搜索。

规则（题目原文）：
- 每段从零起，按测次顺序把 ``偏差 - k`` 加入累计；
- 累计低于零则归零（即 ``acc = max(0, acc + d - k)``）；
- 累计首次达到或超过 ``h`` 即报警。

标注有两种：
- ``stable``：该段全程不得报警；
- ``interval[a, b]``：首次报警的测次号必须落在闭区间 [a, b]。

对固定 k，把每段递推路径记为 A_j（第 j 个测次后的累计，非负 Decimal）。
设测次号为 m_j：

- 区间 [a, b] 的首次报警落在 [a, b] 等价于：
  * 所有 m < a 的测点 A < h        -> h >= floor(max_{m<a} A) + 1
  * 存在 m <= b 的测点 A >= h      -> h <= floor(max_{m<=b} A)
- 稳定段等价于 max_all A < h       -> h >= floor(max_all A) + 1

因此对每个 k，所有标注对 h 的约束合并后仍是一个连续整数区间 [h_lo, h_hi]，
这正是页面要列出的“对应正整数 h 范围”。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_FLOOR
from typing import Mapping, Sequence

ZERO = Decimal(0)


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Measurement:
    """单个测次：测次号（正整数，可能不连续）与厚度偏差（微米，偏厚为正）。"""

    meas_no: int
    deviation: Decimal


@dataclass(frozen=True)
class SegmentSeries:
    """一个换辊段的全部测次，按测次号升序排列。"""

    seg_key: str
    measurements: tuple[Measurement, ...] = field(default_factory=tuple)

    @classmethod
    def from_rows(cls, seg_key: str, rows: Sequence[tuple[int, Decimal]]) -> "SegmentSeries":
        meas = tuple(
            Measurement(meas_no=m, deviation=d)
            for m, d in sorted(rows, key=lambda x: x[0])
        )
        return cls(seg_key=seg_key, measurements=meas)


@dataclass(frozen=True)
class Label:
    """段标注。kind 为 'stable' 或 'interval'。"""

    kind: str
    start: int | None = None
    end: int | None = None

    @property
    def is_stable(self) -> bool:
        return self.kind == "stable"

    def requirement_text(self) -> str:
        if self.is_stable:
            return "稳定：全程不应报警"
        return f"区间：首次报警测次应在 [{self.start}, {self.end}]（含首尾）"


@dataclass(frozen=True)
class FeasibleK:
    """某个非负 k 下同时满足全部标注的正整数 h 闭区间。"""

    k: int
    h_min: int
    h_max: int

    @property
    def h_range_text(self) -> str:
        return f"{self.h_min} ~ {self.h_max}"


@dataclass(frozen=True)
class SegmentCheck:
    """一组 (k, h) 对单段标注的核验结果。"""

    seg_key: str
    label: Label
    first_alarm: int | None
    max_accum: Decimal
    ok: bool
    reason: str | None = None

    @property
    def first_alarm_text(self) -> str:
        return "无报警" if self.first_alarm is None else str(self.first_alarm)


# ---------------------------------------------------------------------------
# 核心递推
# ---------------------------------------------------------------------------


def cumulative_path(measurements: Sequence[Measurement], k: int) -> list[Decimal]:
    """按测次顺序返回每个测点处理后的累计值（低于零归零）。"""
    acc = ZERO
    path: list[Decimal] = []
    for m in measurements:
        acc = acc + m.deviation - k
        if acc < ZERO:
            acc = ZERO
        path.append(acc)
    return path


def first_alarm_meas(
    measurements: Sequence[Measurement], k: int, h: int
) -> int | None:
    """返回首次报警的测次号；全程未达到 h 返回 None。"""
    acc = ZERO
    for m in measurements:
        acc = acc + m.deviation - k
        if acc < ZERO:
            acc = ZERO
        if acc >= h:
            return m.meas_no
    return None


def floor_int(value: Decimal) -> int:
    """Decimal 向下取整为 int（用于把小数累计换算成整数 h 的边界）。"""
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def _max_accum_at_most(path: Sequence[Decimal], measurements: Sequence[Measurement],
                       meas_limit: int, *, inclusive: bool) -> Decimal:
    """测次号 <= / < meas_limit 的测点累计最大值；无测点时为 0。"""
    best = ZERO
    for m, acc in zip(measurements, path):
        if (m.meas_no <= meas_limit) if inclusive else (m.meas_no < meas_limit):
            if acc > best:
                best = acc
    return best


def label_h_bounds(
    series: SegmentSeries, label: Label, k: int, h_max_limit: int
) -> tuple[int, int]:
    """计算单个标注在固定 k 下对整数 h 的约束 [lo, hi]（已与全局 h 上限取 min）。

    下界至少为 1（h 必须是正整数）。
    """
    path = cumulative_path(series.measurements, k)
    if label.is_stable:
        peak = max(path, default=ZERO)
        lo = floor_int(peak) + 1
        hi = h_max_limit
        return max(1, lo), hi

    assert label.start is not None and label.end is not None
    before = _max_accum_at_most(path, series.measurements, label.start, inclusive=False)
    by_end = _max_accum_at_most(path, series.measurements, label.end, inclusive=True)
    lo = max(1, floor_int(before) + 1)
    hi = min(h_max_limit, floor_int(by_end))
    return lo, hi


# ---------------------------------------------------------------------------
# 搜索与核验
# ---------------------------------------------------------------------------


def search_parameters(
    segments: Mapping[str, SegmentSeries],
    labels: Mapping[str, Label],
    k_max: int,
    h_max: int,
) -> list[FeasibleK]:
    """枚举 k=0..k_max，求每个 k 下满足全部标注的 h 范围。

    调用方需保证每个段都有标注。返回按 k 升序的可行 k 列表。
    """
    if k_max < 0 or k_max > 200:
        raise ValueError("k 搜索上限必须是 0..200 的整数")
    if h_max < 1:
        raise ValueError("h 搜索上限必须是正整数")
    missing = [key for key in segments if key not in labels]
    if missing:
        raise ValueError(f"尚有段未标注：{', '.join(missing)}")

    results: list[FeasibleK] = []
    for k in range(k_max + 1):
        lo = 1
        hi = h_max
        for seg_key, series in segments.items():
            seg_lo, seg_hi = label_h_bounds(series, labels[seg_key], k, h_max)
            lo = max(lo, seg_lo)
            hi = min(hi, seg_hi)
            if lo > hi:
                break
        if lo <= hi:
            results.append(FeasibleK(k=k, h_min=lo, h_max=hi))
    return results


def evaluate_selection(
    segments: Mapping[str, SegmentSeries],
    labels: Mapping[str, Label],
    k: int,
    h: int,
) -> list[SegmentCheck]:
    """用一组具体 (k, h) 对照当前已保存标注逐段核验，返回每段结果。"""
    if k < 0:
        raise ValueError("k 必须为非负整数")
    if h < 1:
        raise ValueError("h 必须为正整数")

    checks: list[SegmentCheck] = []
    for seg_key, series in segments.items():
        label = labels.get(seg_key)
        path = cumulative_path(series.measurements, k)
        peak = max(path, default=ZERO)
        alarm = first_alarm_meas(series.measurements, k, h)

        if label is None:
            checks.append(
                SegmentCheck(seg_key, Label("stable"), alarm, peak, False, "该段尚未标注")
            )
            continue

        ok = False
        reason: str | None = None
        if label.is_stable:
            if alarm is None:
                ok = True
            else:
                reason = (
                    f"标注为稳定（不应报警），但 k={k}、h={h} 下首次报警测次为 {alarm}"
                    f"（段内最大累计 {peak}）"
                )
        else:
            a, b = label.start, label.end
            assert a is not None and b is not None
            if alarm is None:
                reason = (
                    f"标注首报区间为 [{a}, {b}]，但该参数下全程无报警"
                    f"（段内最大累计 {peak}，未达 h={h}）"
                )
            elif alarm < a:
                reason = (
                    f"标注首报区间为 [{a}, {b}]，实际首次报警测次为 {alarm}，早于区间起点 {a}"
                )
            elif alarm > b:
                reason = (
                    f"标注首报区间为 [{a}, {b}]，实际首次报警测次为 {alarm}，晚于区间终点 {b}"
                )
            else:
                ok = True

        checks.append(
            SegmentCheck(
                seg_key=seg_key,
                label=label,
                first_alarm=alarm,
                max_accum=peak,
                ok=ok,
                reason=reason,
            )
        )
    return checks


def mismatches(checks: Sequence[SegmentCheck]) -> list[SegmentCheck]:
    return [c for c in checks if not c.ok]
