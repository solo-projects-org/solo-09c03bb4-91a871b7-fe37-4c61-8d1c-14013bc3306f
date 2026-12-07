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

加速口径（长卷同值区间）
------------------------
当一段内若干**测次号连号**且**偏差同为整数微米**时，把它们合并为一个
``Run(start_no, end_no, deviation)``（连号同值区间）。区间内每个测点的净增量
``q = deviation - k`` 为常数，递推可闭式完成，无需逐点累计：

- run 前 t 个测点后的累计恒为 ``max(0, acc + t*q)``；
- q >= 0 时区间内最大值在第 t 点（末点）；q < 0 时最大值在第 1 点。

遇到测次号跳号（如 1、2 之后是 4、5）时，跳号处不产生任何累计步骤，
切点落在缺号上时取前一实测点的累计（即扫描只覆盖真实测点，run 在缺口处断开、
跨 run 携带累计状态）。标注端点落在某个连号同值区间内部时，按切点取该 run 的
前缀闭式最大值，结果与逐点递推**完全一致**（小数偏差段、无区间数据的旧档案
仍走 :func:`label_h_bounds` 的逐点原口径）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_FLOOR
from typing import Any, Mapping, Sequence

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
class Run:
    """连号同值区间：测次号 ``start_no..end_no`` 连续，且偏差同为 ``deviation``。

    仅用于整段偏差均为整数微米的加速路径；``count`` 为区间内实测条数。
    """

    start_no: int
    end_no: int
    deviation: Decimal

    @property
    def count(self) -> int:
        return self.end_no - self.start_no + 1


@dataclass(frozen=True)
class SegmentSeries:
    """一个换辊段的全部测次，按测次号升序排列。

    ``runs`` 为新档案中随实测同时入档的连号同值区间（仅整段整数偏差段有值）；
    为 None 时搜索按 ``measurements`` 逐点递推（旧 SQLite 档案 / 小数偏差段）。
    """

    seg_key: str
    measurements: tuple[Measurement, ...] = field(default_factory=tuple)
    runs: tuple[Run, ...] | None = None

    @classmethod
    def from_rows(cls, seg_key: str, rows: Sequence[tuple[int, Decimal]]) -> "SegmentSeries":
        meas = tuple(
            Measurement(meas_no=m, deviation=d)
            for m, d in sorted(rows, key=lambda x: x[0])
        )
        return cls(seg_key=seg_key, measurements=meas)

    @classmethod
    def from_runs(cls, seg_key: str, runs: Sequence[Run]) -> "SegmentSeries":
        return cls(seg_key=seg_key, measurements=(), runs=tuple(runs))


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


@dataclass
class SearchStats:
    """搜索工作量计数（用于自测与页面展示“加速没有增加读取/累计”）。

    所有计数均为本次 :func:`search_parameters` 调用内的真实执行量。
    """

    k_candidates: int = 0
    segments: int = 0
    fast_segments: int = 0          # 走连号同值区间闭式路径的段数
    pointwise_segments: int = 0     # 走逐点原口径的段数
    run_intervals_total: int = 0    # 快速段包含的 Run 区间总数（与 k 无关）
    run_visits: int = 0             # 闭式扫描中实际访问的 Run 次数（随 k 增长）
    fast_bound_evals: int = 0       # 快速边界计算次数 = k 候选数 × 快速段数
    pointwise_accumulations: int = 0  # 回退路径实际执行的逐点累计次数
    baseline_accumulations: int = 0   # 若全部逐点搜索的累计次数 = k 候选数 × 实测条数

    def as_dict(self) -> dict[str, int]:
        return {
            "k_candidates": self.k_candidates,
            "segments": self.segments,
            "fast_segments": self.fast_segments,
            "pointwise_segments": self.pointwise_segments,
            "run_intervals_total": self.run_intervals_total,
            "run_arithmetic_visits": self.run_visits,
            "fast_bound_evals": self.fast_bound_evals,
            "pointwise_accumulations": self.pointwise_accumulations,
            "baseline_pointwise_accumulations": self.baseline_accumulations,
        }


# ---------------------------------------------------------------------------
# 核心递推（逐点原口径，同时是快速路径的等价参照）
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

    下界至少为 1（h 必须是正整数）。这是题目原口径的逐点实现。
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
# 连号同值区间压缩与闭式边界（加速路径，与逐点口径严格等价）
# ---------------------------------------------------------------------------


def is_integer_deviation(value: Decimal) -> bool:
    """偏差值是否为整数微米（Decimal('7.0') 也算整数）。"""
    return value == value.to_integral_value()


def build_runs(measurements: Sequence[Measurement]) -> tuple[Run, ...]:
    """把按测次号升序的测点压缩为极大的连号同值区间。

    仅当相邻测点测次号相差 1 且偏差值相等时才并入同一区间；
    跳号或偏差变化都会断开。输入约定已按测次号升序（``SegmentSeries.from_rows``
    会排序）。
    """
    raw_runs: list[list[Any]] = []  # [start_no, end_no, deviation]
    for m in measurements:
        if (
            raw_runs
            and m.meas_no == raw_runs[-1][1] + 1
            and m.deviation == raw_runs[-1][2]
        ):
            raw_runs[-1][1] = m.meas_no  # 延长连号同值区间
        else:
            raw_runs.append([m.meas_no, m.meas_no, m.deviation])
    return tuple(Run(start_no=s, end_no=e, deviation=d) for s, e, d in raw_runs)


def runs_from_rows(rows: Sequence[tuple[int, Decimal]]) -> tuple[Run, ...] | None:
    """从 (测次号, 偏差) 行构造连号同值区间；含小数偏差时返回 None。

    供持久化层在入档前判断“整段偏差均为整数微米”。
    """
    ordered = sorted(rows, key=lambda x: x[0])
    if not ordered or any(not is_integer_deviation(d) for _, d in ordered):
        return None
    return build_runs(
        tuple(Measurement(meas_no=m, deviation=d) for m, d in ordered)
    )


def _run_prefix_max_and_end(
    acc: Decimal, q: Decimal, t: int
) -> tuple[Decimal, Decimal]:
    """常量净增量 ``q = d - k`` 的 run 前 ``t`` 个测点。

    返回 ``(前 t 个测点评分累计的最大值, 第 t 个测点后的累计)``。
    递推为 ``A_j = max(0, A_{j-1} + q)``：
    ``A_t = max(0, acc + t*q)``；q>=0 时单调不减（最大值在末点），
    q<0 时单调不增（最大值在第 1 点）。
    """
    if t <= 0:
        return ZERO, acc
    end = acc + t * q
    if end < ZERO:
        end = ZERO
    if q >= ZERO:
        peak = end
    else:
        first = acc + q
        peak = first if first >= ZERO else ZERO
    return peak, end


def runs_cut_max(
    runs: Sequence[Run],
    k: int,
    cut: int,
    *,
    inclusive: bool,
    stats: SearchStats | None = None,
) -> Decimal:
    """测次号 ``<= cut``（inclusive）或 ``< cut`` 的测点累计最大值。

    切点落在 run 内部时只取该 run 的前缀闭式最大值；切点落在跳号缺口时，
    前面的 run 全部计入、当前及后续 run 无合格测点，累计自然沿用前一实测值。
    无合格测点时返回 0（与 :func:`_max_accum_at_most` 一致）。
    """
    acc = ZERO
    best = ZERO
    for run in runs:
        q = run.deviation - k
        if inclusive:
            t = min(run.count, max(0, cut - run.start_no + 1))
        else:
            t = min(run.count, max(0, cut - run.start_no))
        if stats is not None:
            stats.run_visits += 1
        if t <= 0:
            break
        peak, end = _run_prefix_max_and_end(acc, q, t)
        if peak > best:
            best = peak
        if t < run.count:
            # 切点位于本 run 内部：后续 run 的测次号都更大，不可能合格
            return best
        acc = end
    return best


def runs_peak(
    runs: Sequence[Run], k: int, stats: SearchStats | None = None
) -> Decimal:
    """整段全部测点的累计最大值（稳定标注用）。"""
    acc = ZERO
    best = ZERO
    for run in runs:
        q = run.deviation - k
        if stats is not None:
            stats.run_visits += 1
        peak, end = _run_prefix_max_and_end(acc, q, run.count)
        if peak > best:
            best = peak
        acc = end
    return best


def runs_label_h_bounds(
    runs: Sequence[Run],
    label: Label,
    k: int,
    h_max_limit: int,
    stats: SearchStats | None = None,
) -> tuple[int, int]:
    """:func:`label_h_bounds` 的连号同值区间闭式等价实现。"""
    if label.is_stable:
        peak = runs_peak(runs, k, stats)
        lo = floor_int(peak) + 1
        hi = h_max_limit
        return max(1, lo), hi

    assert label.start is not None and label.end is not None
    before = runs_cut_max(runs, k, label.start, inclusive=False, stats=stats)
    by_end = runs_cut_max(runs, k, label.end, inclusive=True, stats=stats)
    lo = max(1, floor_int(before) + 1)
    hi = min(h_max_limit, floor_int(by_end))
    return lo, hi


def resolve_runs(series: SegmentSeries) -> tuple[tuple[Run, ...] | None, bool]:
    """确定一个段搜索时使用的区间数据。

    返回 ``(runs, fast)``：档案已随档写入 runs 时直接使用；否则若整段偏差
    均为整数，现场压缩一次（仅 O(n) 一次，避免每个 k 重复逐点）；
    小数偏差段返回 ``(None, False)`` 走逐点原口径。
    """
    if series.runs is not None:
        return series.runs, True
    if series.measurements and all(
        is_integer_deviation(m.deviation) for m in series.measurements
    ):
        return build_runs(series.measurements), True
    return None, False


# ---------------------------------------------------------------------------
# 搜索与核验
# ---------------------------------------------------------------------------


def search_parameters(
    segments: Mapping[str, SegmentSeries],
    labels: Mapping[str, Label],
    k_max: int,
    h_max: int,
    stats: SearchStats | None = None,
) -> list[FeasibleK]:
    """枚举 k=0..k_max，求每个 k 下满足全部标注的 h 范围。

    调用方需保证每个段都有标注。返回按 k 升序的可行 k 列表。

    整段整数偏差的段自动走连号同值区间闭式加速（新档案使用入档区间，
    其余现场压缩）；小数偏差段与无区间旧档案走逐点原口径，结果不变。
    传入 ``stats`` 可收集真实读取/累计工作量计数。
    """
    if k_max < 0 or k_max > 200:
        raise ValueError("k 搜索上限必须是 0..200 的整数")
    if h_max < 1:
        raise ValueError("h 搜索上限必须是正整数")
    missing = [key for key in segments if key not in labels]
    if missing:
        raise ValueError(f"尚有段未标注：{', '.join(missing)}")

    plan: dict[str, tuple[tuple[Run, ...] | None, bool]] = {}
    if stats is not None:
        stats.k_candidates = k_max + 1
        stats.segments = len(segments)
    for seg_key, series in segments.items():
        runs, fast = resolve_runs(series)
        plan[seg_key] = (runs, fast)
        if stats is not None:
            stats.baseline_accumulations += (k_max + 1) * len(series.measurements)
            if fast and runs is not None:
                stats.fast_segments += 1
                stats.run_intervals_total += len(runs)
            else:
                stats.pointwise_segments += 1

    results: list[FeasibleK] = []
    for k in range(k_max + 1):
        lo = 1
        hi = h_max
        for seg_key, series in segments.items():
            runs, fast = plan[seg_key]
            label = labels[seg_key]
            if fast and runs is not None:
                seg_lo, seg_hi = runs_label_h_bounds(
                    runs, label, k, h_max, stats=stats
                )
                if stats is not None:
                    stats.fast_bound_evals += 1
            else:
                seg_lo, seg_hi = label_h_bounds(series, label, k, h_max)
                if stats is not None:
                    # label_h_bounds 内 cumulative_path 每 k 每段逐点累计一次
                    stats.pointwise_accumulations += len(series.measurements)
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
