"""SQLite 持久化层：试轧数据集、段测次、标注、已选参数。

数据库路径由环境变量 QUALITY_DB 指定，默认仓库下 data/quality.db
（Docker 中为 /app/data/quality.db，并通过 compose 卷持久化）。
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

from flask import g

from .parser import ParsedCSV

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "quality.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    is_sample   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS segments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id  INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    seg_key     TEXT NOT NULL,
    sort_order  INTEGER NOT NULL,
    UNIQUE (dataset_id, seg_key)
);

CREATE TABLE IF NOT EXISTS measurements (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    segment_id  INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    meas_no     INTEGER NOT NULL,
    deviation   TEXT NOT NULL,
    UNIQUE (segment_id, meas_no)
);

-- 供搜索直接使用的连号同值区间（新档案：整段偏差均为整数微米时入档）。
-- 与 measurements 在同一事务写入：写入失败则整份新档案不可见。
-- 旧 SQLite 档案没有本表数据时，搜索自动回退到 measurements 逐点口径。
CREATE TABLE IF NOT EXISTS segment_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    segment_id  INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    run_index   INTEGER NOT NULL,
    start_meas  INTEGER NOT NULL,
    end_meas    INTEGER NOT NULL,
    deviation   TEXT NOT NULL,
    run_count   INTEGER NOT NULL,
    UNIQUE (segment_id, run_index),
    CHECK (end_meas >= start_meas AND run_count = end_meas - start_meas + 1)
);

CREATE TABLE IF NOT EXISTS labels (
    segment_id  INTEGER PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('stable', 'interval')),
    start_meas  INTEGER,
    end_meas    INTEGER,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    CHECK (
        (kind = 'stable' AND start_meas IS NULL AND end_meas IS NULL)
        OR (kind = 'interval' AND start_meas IS NOT NULL AND end_meas IS NOT NULL
            AND start_meas >= 1 AND end_meas >= start_meas)
    )
);

CREATE TABLE IF NOT EXISTS selections (
    dataset_id  INTEGER PRIMARY KEY REFERENCES datasets(id) ON DELETE CASCADE,
    k           INTEGER NOT NULL CHECK (k >= 0 AND k <= 200),
    h           INTEGER NOT NULL CHECK (h >= 1),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""


def db_path() -> Path:
    import os

    return Path(os.environ.get("QUALITY_DB", str(DEFAULT_DB_PATH)))


def init_db() -> None:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(db_path())
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# ---------------------------------------------------------------------------
# 数据集与试轧数据
# ---------------------------------------------------------------------------


def plan_segment_runs(parsed: ParsedCSV) -> dict[str, list[tuple[int, int, str, int]]]:
    """把解析结果压缩为“连号同值区间”的入档计划。

    返回 ``seg_key -> [(start_meas, end_meas, deviation_text, run_count), ...]``，
    区间按测次顺序排列、互不重叠。仅当某段**整段偏差都是整数微米**时才生成
    该段的区间；含小数偏差的段不出现在返回值中（搜索时逐点照常计算）。
    跳号（相邻实测测次号不连续）或同值被缺口隔开时，会拆成不同区间。
    """
    by_seg: dict[str, list[tuple[int, Decimal]]] = {}
    for row in parsed.rows:
        by_seg.setdefault(row.seg_key, []).append((row.meas_no, row.deviation))

    plan: dict[str, list[tuple[int, int, str, int]]] = {}
    for seg_key, rows in by_seg.items():
        rows.sort(key=lambda item: item[0])
        if any(d != d.to_integral_value() for _, d in rows):
            continue  # 小数偏差段不建立整数连号区间
        raw_runs: list[list[Any]] = []
        for meas_no, dev in rows:
            if (
                raw_runs
                and meas_no == raw_runs[-1][1] + 1
                and dev == raw_runs[-1][2]
            ):
                raw_runs[-1][1] = meas_no  # 延长连号同值区间
            else:
                raw_runs.append([meas_no, meas_no, dev])
        plan[seg_key] = [
            (start, end, str(int(dev)), end - start + 1)
            for start, end, dev in raw_runs
        ]
    return plan


def create_dataset(name: str, parsed: ParsedCSV, *, is_sample: bool = False) -> int:
    """把解析后的 CSV（实测记录 + 供搜索的连号同值区间）写入为一个新数据集。

    数据集、段、实测、区间在**同一个 SQLite 事务**内写入：任何一步失败都会
    回滚，整份新档在列表/状态接口中均不可见。返回 dataset id。
    """
    conn = get_db()
    run_plan = plan_segment_runs(parsed)
    try:
        with conn:  # 事务：异常时整体回滚
            cur = conn.execute(
                "INSERT INTO datasets (name, is_sample) VALUES (?, ?)",
                (name, 1 if is_sample else 0),
            )
            dataset_id = int(cur.lastrowid)

            order_index: dict[str, int] = {}
            seg_ids: dict[str, int] = {}
            for row in parsed.rows:
                if row.seg_key not in order_index:
                    order_index[row.seg_key] = len(order_index)
                    cur = conn.execute(
                        "INSERT INTO segments (dataset_id, seg_key, sort_order) VALUES (?, ?, ?)",
                        (dataset_id, row.seg_key, order_index[row.seg_key]),
                    )
                    seg_ids[row.seg_key] = int(cur.lastrowid)

            conn.executemany(
                "INSERT INTO measurements (segment_id, meas_no, deviation) VALUES (?, ?, ?)",
                [
                    (
                        seg_ids[row.seg_key],
                        row.meas_no,
                        format(row.deviation, "f"),
                    )
                    for row in parsed.rows
                ],
            )

            run_rows: list[tuple[Any, ...]] = []
            for seg_key, intervals in run_plan.items():
                segment_id = seg_ids[seg_key]
                for run_index, (start, end, dev_text, count) in enumerate(intervals):
                    run_rows.append(
                        (segment_id, run_index, start, end, dev_text, count)
                    )
            if run_rows:
                conn.executemany(
                    """
                    INSERT INTO segment_runs
                        (segment_id, run_index, start_meas, end_meas, deviation, run_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    run_rows,
                )
        return dataset_id
    except Exception:
        # with conn 已回滚；显式抛出以便上层返回错误，且保证不留半截档案
        raise


def list_datasets() -> list[sqlite3.Row]:
    conn = get_db()
    return list(
        conn.execute(
            """
            SELECT d.*,
                   (SELECT COUNT(*) FROM segments s WHERE s.dataset_id = d.id) AS segment_count,
                   (SELECT COUNT(*) FROM labels l JOIN segments s ON l.segment_id = s.id
                     WHERE s.dataset_id = d.id) AS labeled_count,
                   (SELECT COUNT(*) FROM measurements m JOIN segments s ON m.segment_id = s.id
                     WHERE s.dataset_id = d.id) AS measurement_count
            FROM datasets d
            ORDER BY d.id DESC
            """
        )
    )


def get_dataset(dataset_id: int) -> sqlite3.Row | None:
    conn = get_db()
    return conn.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()


def get_segments(dataset_id: int) -> list[sqlite3.Row]:
    conn = get_db()
    return list(
        conn.execute(
            "SELECT * FROM segments WHERE dataset_id = ? ORDER BY sort_order, id",
            (dataset_id,),
        )
    )


def get_measurements(segment_id: int) -> list[sqlite3.Row]:
    conn = get_db()
    return list(
        conn.execute(
            "SELECT meas_no, deviation FROM measurements WHERE segment_id = ? ORDER BY meas_no",
            (segment_id,),
        )
    )


def get_runs(segment_id: int) -> list[sqlite3.Row]:
    """读取段的连号同值区间（新档案才有；旧档案/小数段返回空列表）。"""
    conn = get_db()
    return list(
        conn.execute(
            """
            SELECT run_index, start_meas, end_meas, deviation, run_count
            FROM segment_runs WHERE segment_id = ? ORDER BY run_index
            """,
            (segment_id,),
        )
    )


def count_measurements_by_segment(dataset_id: int) -> dict[int, int]:
    conn = get_db()
    rows = conn.execute(
        """
        SELECT s.id AS segment_id, COUNT(m.id) AS cnt
        FROM segments s
        LEFT JOIN measurements m ON m.segment_id = s.id
        WHERE s.dataset_id = ?
        GROUP BY s.id
        """,
        (dataset_id,),
    ).fetchall()
    return {int(r["segment_id"]): int(r["cnt"]) for r in rows}


def get_label(segment_id: int) -> sqlite3.Row | None:
    conn = get_db()
    return conn.execute("SELECT * FROM labels WHERE segment_id = ?", (segment_id,)).fetchone()


def upsert_label(
    segment_id: int, kind: str, start: int | None, end: int | None
) -> None:
    conn = get_db()
    conn.execute(
        """
        INSERT INTO labels (segment_id, kind, start_meas, end_meas, updated_at)
        VALUES (?, ?, ?, ?, datetime('now', 'localtime'))
        ON CONFLICT(segment_id) DO UPDATE SET
            kind = excluded.kind,
            start_meas = excluded.start_meas,
            end_meas = excluded.end_meas,
            updated_at = datetime('now', 'localtime')
        """,
        (segment_id, kind, start, end),
    )
    conn.commit()


def delete_label(segment_id: int) -> None:
    conn = get_db()
    conn.execute("DELETE FROM labels WHERE segment_id = ?", (segment_id,))
    conn.commit()


def get_selection(dataset_id: int) -> sqlite3.Row | None:
    conn = get_db()
    return conn.execute(
        "SELECT * FROM selections WHERE dataset_id = ?", (dataset_id,)
    ).fetchone()


def upsert_selection(dataset_id: int, k: int, h: int) -> None:
    conn = get_db()
    conn.execute(
        """
        INSERT INTO selections (dataset_id, k, h, updated_at)
        VALUES (?, ?, ?, datetime('now', 'localtime'))
        ON CONFLICT(dataset_id) DO UPDATE SET
            k = excluded.k,
            h = excluded.h,
            updated_at = datetime('now', 'localtime')
        """,
        (dataset_id, k, h),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# 组装为引擎需要的内存结构 / 前端状态
# ---------------------------------------------------------------------------


def build_domain(dataset_id: int):
    """返回 (segments: dict[seg_key, SegmentSeries], labels: dict[seg_key, Label], state)。"""
    from decimal import Decimal

    from .engine import Label, SegmentSeries

    segments: dict[str, SegmentSeries] = {}
    labels: dict[str, Label] = {}
    state_segments: list[dict[str, Any]] = []

    for seg_row in get_segments(dataset_id):
        meas_rows = get_measurements(seg_row["id"])
        rows = [(r["meas_no"], Decimal(r["deviation"])) for r in meas_rows]
        series = SegmentSeries.from_rows(seg_row["seg_key"], rows)
        segments[seg_row["seg_key"]] = series

        run_rows = get_runs(seg_row["id"])
        run_dicts = [
            {
                "start": r["start_meas"],
                "end": r["end_meas"],
                "deviation": r["deviation"],
                "count": r["run_count"],
            }
            for r in run_rows
        ]

        label_row = get_label(seg_row["id"])
        label_dict = None
        if label_row is not None:
            if label_row["kind"] == "stable":
                label = Label("stable")
            else:
                label = Label("interval", label_row["start_meas"], label_row["end_meas"])
            labels[seg_row["seg_key"]] = label
            label_dict = {
                "kind": label_row["kind"],
                "start": label_row["start_meas"],
                "end": label_row["end_meas"],
                "updated_at": label_row["updated_at"],
            }

        state_segments.append(
            {
                "id": seg_row["id"],
                "seg_key": seg_row["seg_key"],
                "sort_order": seg_row["sort_order"],
                "measurements": [
                    {"meas_no": r["meas_no"], "deviation": r["deviation"]}
                    for r in meas_rows
                ],
                "runs": run_dicts,
                "label": label_dict,
            }
        )

    selection_row = get_selection(dataset_id)
    selection = None
    if selection_row is not None:
        selection = {
            "k": selection_row["k"],
            "h": selection_row["h"],
            "updated_at": selection_row["updated_at"],
        }

    dataset_row = get_dataset(dataset_id)
    state = {
        "dataset": {
            "id": dataset_row["id"],
            "name": dataset_row["name"],
            "is_sample": bool(dataset_row["is_sample"]),
            "created_at": dataset_row["created_at"],
        },
        "segments": state_segments,
        "labeled_count": sum(1 for s in state_segments if s["label"] is not None),
        "selection": selection,
    }
    return segments, labels, state


def build_search_context(dataset_id: int):
    """为参数搜索组装最小领域结构，并统计本次读取的档案数据量。

    与 :func:`build_domain` 不同：整段整数偏差的新档案段直接使用入档的
    ``segment_runs`` 闭式区间，**不读取该段的逐测次实测行**（实测仍完整入档，
    供网页逐测次查看与报告核验）；没有区间数据的段（小数偏差段、旧 SQLite
    档案）才读取 ``measurements`` 走逐点原口径。

    返回 ``(segments, labels, read_stats)``。
    """
    from .engine import Label, Run, SegmentSeries

    segments: dict[str, SegmentSeries] = {}
    labels: dict[str, Label] = {}
    read_stats: dict[str, int] = {
        "measurement_records_read": 0,
        "run_intervals_read": 0,
        "segments_with_runs": 0,
        "segments_without_runs": 0,
        "raw_measurement_total": 0,
    }
    counts = count_measurements_by_segment(dataset_id)

    for seg_row in get_segments(dataset_id):
        segment_id = seg_row["id"]
        seg_key = seg_row["seg_key"]
        read_stats["raw_measurement_total"] += counts.get(segment_id, 0)

        label_row = get_label(segment_id)
        if label_row is not None:
            if label_row["kind"] == "stable":
                labels[seg_key] = Label("stable")
            else:
                labels[seg_key] = Label(
                    "interval", label_row["start_meas"], label_row["end_meas"]
                )

        run_rows = get_runs(segment_id)
        if run_rows:
            runs = tuple(
                Run(
                    start_no=int(r["start_meas"]),
                    end_no=int(r["end_meas"]),
                    deviation=Decimal(r["deviation"]),
                )
                for r in run_rows
            )
            segments[seg_key] = SegmentSeries.from_runs(seg_key, runs)
            read_stats["run_intervals_read"] += len(run_rows)
            read_stats["segments_with_runs"] += 1
        else:
            meas_rows = get_measurements(segment_id)
            read_stats["measurement_records_read"] += len(meas_rows)
            rows = [(r["meas_no"], Decimal(r["deviation"])) for r in meas_rows]
            segments[seg_key] = SegmentSeries.from_rows(seg_key, rows)
            read_stats["segments_without_runs"] += 1

    return segments, labels, read_stats
