"""Flask 应用：页面 + JSON API + 报告下载。"""

from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import quote

from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
)

from . import db
from .engine import SearchStats, evaluate_selection, search_parameters
from .parser import CSVParseError, load_sample_bytes, parse_csv
from .report import build_report_csv, report_filename
from .sample_data import SAMPLE_LABELS

MAX_K = 200
MAX_H = 1_000_000  # 仅为防止异常大整数拖慢枚举；业务上 h 为微米阈值


def create_app(config: dict | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(Path(__file__).resolve().parent.parent / "templates"),
        static_folder=str(Path(__file__).resolve().parent.parent / "static"),
    )
    app.config.update(JSON_AS_ASCII=False)
    if config:
        app.config.update(config)

    db.init_db()
    app.teardown_appcontext(db.close_db)

    # ------------------------------------------------------------------ 页面

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, "service": "aluminum-thickness-warning"})

    # ------------------------------------------------------- 数据集与上传

    @app.get("/api/datasets")
    def api_list_datasets():
        rows = db.list_datasets()
        return jsonify(
            [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "is_sample": bool(r["is_sample"]),
                    "created_at": r["created_at"],
                    "segment_count": r["segment_count"],
                    "measurement_count": r["measurement_count"],
                    "labeled_count": r["labeled_count"],
                }
                for r in rows
            ]
        )

    def _save_parsed(name: str, parsed, *, is_sample: bool) -> int:
        dataset_id = db.create_dataset(name, parsed, is_sample=is_sample)
        return dataset_id

    @app.post("/api/datasets/upload")
    def api_upload():
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify({"error": "请选择要上传的 CSV 文件"}), 400
        data = upload.read()
        if not data.strip():
            return jsonify({"error": "上传文件为空"}), 400
        try:
            parsed = parse_csv(data)
        except CSVParseError as exc:
            return jsonify({"error": str(exc)}), 400

        name = upload.filename
        if name.lower().endswith(".csv"):
            name = name[:-4]
        dataset_id = _save_parsed(name, parsed, is_sample=False)
        _, _, state = db.build_domain(dataset_id)
        return jsonify(
            {
                "id": dataset_id,
                "name": state["dataset"]["name"],
                "segment_count": len(state["segments"]),
                "measurement_count": sum(len(s["measurements"]) for s in state["segments"]),
            }
        ), 201

    @app.post("/api/datasets/sample")
    def api_load_sample():
        try:
            parsed = parse_csv(load_sample_bytes())
        except CSVParseError as exc:  # 样例文件自身损坏属于部署问题
            return jsonify({"error": f"内置样例解析失败：{exc}"}), 500
        dataset_id = _save_parsed("内置样例·试轧记录", parsed, is_sample=True)
        # 附带与样例配套的已复核标注，使样例可一键试跑完整遴选流程；
        # 这些标注与用户手工标注一样可更正、可清除。
        for seg_row in db.get_segments(dataset_id):
            spec = SAMPLE_LABELS.get(seg_row["seg_key"])
            if spec is None:
                continue
            kind, start, end = spec
            db.upsert_label(seg_row["id"], kind, start, end)
        _, _, state = db.build_domain(dataset_id)
        return jsonify(
            {
                "id": dataset_id,
                "name": state["dataset"]["name"],
                "segment_count": len(state["segments"]),
                "measurement_count": sum(len(s["measurements"]) for s in state["segments"]),
                "labeled_count": state["labeled_count"],
            }
        ), 201

    @app.get("/api/sample.csv")
    def api_sample_csv():
        sample_bytes = load_sample_bytes()
        filename = "试轧记录样例.csv"
        return Response(
            sample_bytes,
            mimetype="text/csv",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=sample.csv; filename*=UTF-8''{quote(filename)}"
                )
            },
        )

    @app.get("/api/datasets/<int:dataset_id>/state")
    def api_state(dataset_id: int):
        if db.get_dataset(dataset_id) is None:
            return jsonify({"error": "试轧档案不存在"}), 404
        _, _, state = db.build_domain(dataset_id)
        return jsonify(state)

    # ------------------------------------------------------------- 标注

    @app.put("/api/segments/<int:segment_id>/label")
    def api_save_label(segment_id: int):
        seg_row = db.get_db().execute(
            "SELECT * FROM segments WHERE id = ?", (segment_id,)
        ).fetchone()
        if seg_row is None:
            return jsonify({"error": "段不存在"}), 404

        payload = request.get_json(silent=True) or {}
        kind = payload.get("kind")
        if kind not in ("stable", "interval"):
            return jsonify({"error": "标注类型必须是 stable（稳定）或 interval（测次区间）"}), 400

        measurements = db.get_measurements(segment_id)
        meas_numbers = [r["meas_no"] for r in measurements]
        min_m, max_m = min(meas_numbers), max(meas_numbers)

        if kind == "stable":
            db.upsert_label(segment_id, "stable", None, None)
        else:
            try:
                start = _as_int(payload.get("start"), "区间起点")
                end = _as_int(payload.get("end"), "区间终点")
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            if start < 1 or end < 1:
                return jsonify({"error": "测次号必须为正整数"}), 400
            if start > end:
                return jsonify({"error": f"区间起点 {start} 不能大于终点 {end}"}), 400
            if not (min_m <= start <= max_m and min_m <= end <= max_m):
                return jsonify(
                    {
                        "error": (
                            f"区间端点必须落在该段实际测次号范围 [{min_m}, {max_m}] 内"
                            f"（当前填写 [{start}, {end}]）"
                        )
                    }
                ), 400
            if start not in meas_numbers or end not in meas_numbers:
                return jsonify(
                    {
                        "error": (
                            f"区间首尾必须是该段存在的测次号；本段测次号为 "
                            f"{_format_numbers(meas_numbers)}"
                        )
                    }
                ), 400
            db.upsert_label(segment_id, "interval", start, end)

        label_row = db.get_label(segment_id)
        return jsonify(
            {"ok": True, "segment_id": segment_id, "label": _label_dict(label_row)}
        )

    @app.delete("/api/segments/<int:segment_id>/label")
    def api_clear_label(segment_id: int):
        seg_row = db.get_db().execute(
            "SELECT * FROM segments WHERE id = ?", (segment_id,)
        ).fetchone()
        if seg_row is None:
            return jsonify({"error": "段不存在"}), 404
        db.delete_label(segment_id)
        return jsonify({"ok": True})

    # ------------------------------------------------------------- 搜索

    @app.post("/api/datasets/<int:dataset_id>/search")
    def api_search(dataset_id: int):
        if db.get_dataset(dataset_id) is None:
            return jsonify({"error": "试轧档案不存在"}), 404
        payload = request.get_json(silent=True) or {}
        try:
            k_max = _as_int(payload.get("k_max"), "k 搜索上限")
            h_max = _as_int(payload.get("h_max"), "h 搜索上限")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if not (0 <= k_max <= MAX_K):
            return jsonify({"error": f"k 搜索上限必须是 0..{MAX_K} 的整数"}), 400
        if not (1 <= h_max <= MAX_H):
            return jsonify({"error": f"h 搜索上限必须是 1..{MAX_H} 的正整数"}), 400

        # 搜索只组装计算所需结构：新档案整数段读连号同值区间，不逐行读实测；
        # 小数段与旧 SQLite 档案回退读取实测，口径与原来完全一致。
        segments, labels, read_stats = db.build_search_context(dataset_id)
        unlabeled = [key for key in segments if key not in labels]
        if unlabeled:
            return (
                jsonify(
                    {
                        "error": "请先完成全部段的标注，再搜索参数",
                        "unlabeled": unlabeled,
                    }
                ),
                400,
            )

        stats = SearchStats()
        started = time.perf_counter()
        results = search_parameters(segments, labels, k_max, h_max, stats=stats)
        elapsed_ms = (time.perf_counter() - started) * 1000

        stats_payload = {
            "elapsed_ms": round(elapsed_ms, 2),
            **read_stats,
            **stats.as_dict(),
            # 新档案快速段的 Series 不携带逐点行，基线累计量按入档实测总数还原：
            # 旧搜索对每个 k、每段都要逐点累计一次。
            "baseline_pointwise_accumulations": (
                (k_max + 1) * int(read_stats["raw_measurement_total"])
            ),
        }

        return jsonify(
            {
                "k_max": k_max,
                "h_max": h_max,
                "k_candidates": k_max + 1,
                "feasible_count": len(results),
                "results": [
                    {"k": r.k, "h_min": r.h_min, "h_max": r.h_max} for r in results
                ],
                "stats": stats_payload,
            }
        )

    # ------------------------------------------------------- 已选参数

    @app.put("/api/datasets/<int:dataset_id>/selection")
    def api_set_selection(dataset_id: int):
        if db.get_dataset(dataset_id) is None:
            return jsonify({"error": "试轧档案不存在"}), 404
        payload = request.get_json(silent=True) or {}
        try:
            k = _as_int(payload.get("k"), "k")
            h = _as_int(payload.get("h"), "h")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not (0 <= k <= MAX_K):
            return jsonify({"error": f"k 必须是 0..{MAX_K} 的非负整数"}), 400
        if h < 1:
            return jsonify({"error": "h 必须是正整数"}), 400

        segments, labels, _ = db.build_domain(dataset_id)
        if len(labels) < len(segments):
            unlabeled = [key for key in segments if key not in labels]
            return jsonify({"error": "仍有段未标注，无法选择参数", "unlabeled": unlabeled}), 400

        checks = evaluate_selection(segments, labels, k, h)
        bad = [_check_dict(c) for c in checks if not c.ok]
        if bad:
            return (
                jsonify(
                    {
                        "error": "该参数组不满足当前已保存标注，不能选择",
                        "mismatches": bad,
                    }
                ),
                409,
            )

        db.upsert_selection(dataset_id, k, h)
        return jsonify({"ok": True, "selection": {"k": k, "h": h}, "checks": [_check_dict(c) for c in checks]})

    @app.get("/api/datasets/<int:dataset_id>/preview")
    def api_preview(dataset_id: int):
        if db.get_dataset(dataset_id) is None:
            return jsonify({"error": "试轧档案不存在"}), 404
        segments, labels, state = db.build_domain(dataset_id)
        selection = state["selection"]
        if selection is None:
            return jsonify({"selection": None, "checks": [], "valid": False})

        k, h = selection["k"], selection["h"]
        checks = evaluate_selection(segments, labels, k, h)
        check_dicts = [_check_dict(c) for c in checks]
        mismatches = [c for c in check_dicts if not c["ok"]]
        return jsonify(
            {
                "selection": selection,
                "checks": check_dicts,
                "valid": not mismatches,
                "mismatches": mismatches,
            }
        )

    @app.get("/api/datasets/<int:dataset_id>/download")
    def api_download(dataset_id: int):
        dataset_row = db.get_dataset(dataset_id)
        if dataset_row is None:
            return jsonify({"error": "试轧档案不存在"}), 404

        segments, labels, state = db.build_domain(dataset_id)
        selection = state["selection"]
        if selection is None:
            return jsonify({"error": "尚未选择参数组，请先在第③步选择 k 与 h"}), 400

        k, h = selection["k"], selection["h"]
        # 关键：下载时一律以数据库中当前已保存的标注重新核验。
        checks = evaluate_selection(segments, labels, k, h)
        bad = [_check_dict(c) for c in checks if not c.ok]
        if bad:
            return (
                jsonify(
                    {
                        "error": (
                            f"所选参数 k={k}、h={h} 已不符合更正后的已保存标注，"
                            "请更正标注或重新选择参数后再下载"
                        ),
                        "selection": {"k": k, "h": h},
                        "mismatches": bad,
                    }
                ),
                409,
            )

        csv_bytes = build_report_csv(
            dataset_name=dataset_row["name"],
            dataset_id=dataset_id,
            k=k,
            h=h,
            checks=checks,
        )
        filename = report_filename(dataset_id, k, h)
        quoted = quote(filename)
        return Response(
            csv_bytes,
            mimetype="text/csv",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=report.csv; filename*=UTF-8''{quoted}"
                ),
                "X-Report-Basis": "saved-labels-and-records",
            },
        )

    # ------------------------------------------------------------- 错误

    @app.errorhandler(404)
    def not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "接口不存在"}), 404
        return render_template("index.html"), 404

    @app.errorhandler(500)
    def server_error(err):
        app.logger.exception("server error: %s", err)
        return jsonify({"error": "服务器内部错误，请查看日志"}), 500

    return app


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _as_int(value, field_name: str) -> int:
    """严格把 JSON 输入转为非浮点 int（拒绝 1.5、'abc'、None）。"""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 必须是整数")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    raise ValueError(f"{field_name} 必须是整数")


def _format_numbers(numbers: list[int]) -> str:
    nums = sorted(numbers)
    if len(nums) <= 20:
        return "、".join(str(n) for n in nums)
    return "、".join(str(n) for n in nums[:10]) + f" … 共 {len(nums)} 个"


def _label_dict(row) -> dict:
    return {
        "kind": row["kind"],
        "start": row["start_meas"],
        "end": row["end_meas"],
        "updated_at": row["updated_at"],
    }


def _check_dict(check) -> dict:
    return {
        "seg_key": check.seg_key,
        "label_kind": check.label.kind,
        "label_start": check.label.start,
        "label_end": check.label.end,
        "label_text": check.label.requirement_text(),
        "first_alarm": check.first_alarm,
        "first_alarm_text": check.first_alarm_text,
        "max_accum": format(check.max_accum, "f"),
        "ok": check.ok,
        "reason": check.reason,
    }


# gunicorn / flask 入口
application = create_app()
