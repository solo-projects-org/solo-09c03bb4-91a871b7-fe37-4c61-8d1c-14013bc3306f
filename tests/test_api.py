"""Flask API 端到端测试：上传/样例 -> 标注 -> 搜索 -> 选择 -> 下载 -> 更正失效拒绝。"""

import csv
import io

from tests.conftest import (
    clear_all_labels,
    label_all_canonical,
    load_sample_dataset,
)


def test_health_and_index_page(client):
    assert client.get("/api/health").get_json() == {"ok": True, "service": "aluminum-thickness-warning"}
    resp = client.get("/")
    assert resp.status_code == 200
    assert "厚度预警参数遴选" in resp.get_data(as_text=True)
    assert client.get("/static/js/app.js").status_code == 200
    assert client.get("/static/css/styles.css").status_code == 200


def test_sample_csv_route(client):
    resp = client.get("/api/sample.csv")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["Content-Type"]
    assert "换辊段号".encode("utf-8") in resp.data
    assert "attachment" in resp.headers["Content-Disposition"]


def test_upload_csv_endpoint_and_invalid_file(client):
    data = (
        "换辊段号,测次号,厚度偏差\n"
        "S1,1,5\nS1,2,-3\nS1,3,8\n"
    ).encode("utf-8-sig")
    resp = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(data), "自定义试轧.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["segment_count"] == 1
    assert body["measurement_count"] == 3
    did = body["id"]
    state = client.get(f"/api/datasets/{did}/state").get_json()
    assert state["dataset"]["name"] == "自定义试轧"
    assert state["segments"][0]["measurements"][1]["deviation"] == "-3"

    bad = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(b"a,b,c\n1,2,3\n"), "bad.csv")},
        content_type="multipart/form-data",
    )
    assert bad.status_code == 400
    assert "缺少必需列" in bad.get_json()["error"]

    empty = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(b""), "empty.csv")},
        content_type="multipart/form-data",
    )
    assert empty.status_code == 400


def test_label_validation_rules(client):
    did, state = load_sample_dataset(client)
    sid = state["segments"][0]["id"]  # HG-01, meas 1..10

    # 非法类型
    resp = client.put(f"/api/segments/{sid}/label", json={"kind": "maybe"})
    assert resp.status_code == 400

    # 区间颠倒
    resp = client.put(f"/api/segments/{sid}/label", json={"kind": "interval", "start": 8, "end": 3})
    assert resp.status_code == 400 and "大于终点" in resp.get_json()["error"]

    # 端点超出测次范围
    resp = client.put(f"/api/segments/{sid}/label", json={"kind": "interval", "start": 1, "end": 99})
    assert resp.status_code == 400 and "范围" in resp.get_json()["error"]

    # 端点不是存在的测次号（样例为连续 1..10，此处用不存在的 11 被范围拦截；
    # 构造一个有缺口的档案验证“必须是存在测次号”）
    gap_csv = "换辊段号,测次号,厚度偏差\nG1,1,2\nG1,3,5\n".encode("utf-8")
    up = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(gap_csv), "gap.csv")},
        content_type="multipart/form-data",
    ).get_json()
    gap_sid = client.get(f"/api/datasets/{up['id']}/state").get_json()["segments"][0]["id"]
    resp = client.put(f"/api/segments/{gap_sid}/label",
                      json={"kind": "interval", "start": 2, "end": 3})
    assert resp.status_code == 400 and "存在的测次号" in resp.get_json()["error"]

    # 段不存在
    assert client.put("/api/segments/999999/label", json={"kind": "stable"}).status_code == 404


def test_sample_endpoint_seeds_review_labels_and_search_ready(client):
    did, state = load_sample_dataset(client)
    # 「载入样例」会附带配套复核标注，可直接搜索
    assert state["labeled_count"] == 4
    resp = client.post(f"/api/datasets/{did}/search", json={"k_max": 20, "h_max": 200})
    assert resp.status_code == 200
    assert resp.get_json()["feasible_count"] == 5


def test_search_requires_all_labels_and_valid_bounds(client):
    did, state = load_sample_dataset(client)
    # 清掉样例预填标注，模拟逐段标注进行到一半
    clear_all_labels(client, state)

    # 未标注时搜索被拒
    resp = client.post(f"/api/datasets/{did}/search", json={"k_max": 20, "h_max": 200})
    assert resp.status_code == 400
    assert set(resp.get_json()["unlabeled"]) == {"HG-01", "HG-02", "HG-03", "HG-04"}

    id_by_key = label_all_canonical(client, did, state)

    # k 上限超过 200 / 负数；h 上限非正
    assert client.post(f"/api/datasets/{did}/search", json={"k_max": 201, "h_max": 200}).status_code == 400
    assert client.post(f"/api/datasets/{did}/search", json={"k_max": -1, "h_max": 200}).status_code == 400
    assert client.post(f"/api/datasets/{did}/search", json={"k_max": 20, "h_max": 0}).status_code == 400

    resp = client.post(f"/api/datasets/{did}/search", json={"k_max": 20, "h_max": 200})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["k_candidates"] == 21
    assert body["feasible_count"] == 5
    assert [(r["k"], r["h_min"], r["h_max"]) for r in body["results"]] == [
        (0, 29, 40),
        (1, 24, 32),
        (2, 19, 24),
        (3, 14, 18),
        (4, 12, 12),
    ]

    # k_max=200 允许且可完成枚举
    resp200 = client.post(f"/api/datasets/{did}/search", json={"k_max": 200, "h_max": 500})
    assert resp200.status_code == 200
    assert resp200.get_json()["k_candidates"] == 201


def test_full_select_download_correction_rejection_and_recovery(client):
    did, state = load_sample_dataset(client)
    id_by_key = label_all_canonical(client, did, state)

    # 未选择时下载被拒
    resp = client.get(f"/api/datasets/{did}/download")
    assert resp.status_code == 400 and "尚未选择参数组" in resp.get_json()["error"]

    # 直接选择一个不满足标注的参数 -> 409 且不落库
    resp = client.put(f"/api/datasets/{did}/selection", json={"k": 4, "h": 1})
    assert resp.status_code == 409
    assert resp.get_json()["mismatches"]

    # 选择可行的 k=4,h=12
    resp = client.put(f"/api/datasets/{did}/selection", json={"k": 4, "h": 12})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert all(c["ok"] for c in body["checks"])

    # 预览有效，首报测次符合设计
    preview = client.get(f"/api/datasets/{did}/preview").get_json()
    assert preview["valid"] is True
    alarm = {c["seg_key"]: c["first_alarm_text"] for c in preview["checks"]}
    assert alarm == {"HG-01": "4", "HG-02": "9", "HG-03": "无报警", "HG-04": "6"}

    # 下载报告
    resp = client.get(f"/api/datasets/{did}/download")
    assert resp.status_code == 200
    assert resp.headers["Content-Type"].startswith("text/csv")
    assert "filename*=UTF-8''" in resp.headers["Content-Disposition"]
    assert b"\xef\xbb\xbf" == resp.data[:3]  # Excel 友好 BOM

    text = resp.data.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    table = [r for r in rows if r and r[0] in ("HG-01", "HG-02", "HG-03", "HG-04")]
    report = {r[0]: r for r in table}
    assert report["HG-01"][4] == "4"
    assert report["HG-02"][4] == "9"
    assert report["HG-03"][4] == "无报警"
    assert report["HG-04"][4] == "6"
    assert all(r[6] == "符合" for r in table)
    assert "k=4" in text and "h=12" in text

    # ---- 更正 HG-01 标注为 [6,7]（比实际首报 4 更晚），已保存的 k=4,h=12 随之失效 ----
    sid_01 = id_by_key["HG-01"]
    resp = client.put(f"/api/segments/{sid_01}/label",
                      json={"kind": "interval", "start": 6, "end": 7})
    assert resp.status_code == 200

    preview = client.get(f"/api/datasets/{did}/preview").get_json()
    assert preview["valid"] is False
    assert any(m["seg_key"] == "HG-01" and "早于区间起点" in m["reason"]
               for m in preview["mismatches"])

    # 下载必须被拒绝，并指出不符的段
    resp = client.get(f"/api/datasets/{did}/download")
    assert resp.status_code == 409
    payload = resp.get_json()
    assert "已不符合更正后的已保存标注" in payload["error"]
    assert [m["seg_key"] for m in payload["mismatches"]] == ["HG-01"]
    assert "早于区间起点 6" in payload["mismatches"][0]["reason"]

    # 选择仍然是原来的 k=4,h=12（更正不会偷偷改选择）
    sel = client.get(f"/api/datasets/{did}/state").get_json()["selection"]
    assert sel == {"k": 4, "h": 12, "updated_at": sel["updated_at"]}

    # ---- 把标注更正回 [4,5]，同一选择重新有效，下载恢复 ----
    resp = client.put(f"/api/segments/{sid_01}/label",
                      json={"kind": "interval", "start": 4, "end": 5})
    assert resp.status_code == 200
    resp = client.get(f"/api/datasets/{did}/download")
    assert resp.status_code == 200
    assert resp.data[:3] == b"\xef\xbb\xbf"


def test_multiple_datasets_and_switching(client):
    d1, state1 = load_sample_dataset(client)
    d2, state2 = load_sample_dataset(client)
    assert d1 != d2
    listing = client.get("/api/datasets").get_json()
    assert [d["id"] for d in listing][:2] == [d2, d1]  # 最新在前
    # 两个样例档案都带预填标注，且各自独立
    assert client.get(f"/api/datasets/{d1}/state").get_json()["labeled_count"] == 4
    assert client.get(f"/api/datasets/{d2}/state").get_json()["labeled_count"] == 4

    # 清空 d1 的标注不影响 d2，验证档案间标注隔离
    clear_all_labels(client, state1)
    assert client.get(f"/api/datasets/{d1}/state").get_json()["labeled_count"] == 0
    assert client.get(f"/api/datasets/{d2}/state").get_json()["labeled_count"] == 4
    label_all_canonical(client, d1, client.get(f"/api/datasets/{d1}/state").get_json())
    assert client.get(f"/api/datasets/{d1}/state").get_json()["labeled_count"] == 4


def test_unknown_dataset_returns_404(client):
    assert client.get("/api/datasets/9999/state").status_code == 404
    assert client.post("/api/datasets/9999/search", json={"k_max": 1, "h_max": 1}).status_code == 404
    assert client.get("/api/datasets/9999/download").status_code == 404
