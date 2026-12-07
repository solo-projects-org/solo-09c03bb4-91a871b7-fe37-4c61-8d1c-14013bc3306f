"""pytest 公共夹具：每个测试使用独立临时 SQLite 库。"""

import os
import pathlib
import tempfile

import pytest

from app.sample_data import SAMPLE_LABELS

# 导入 app.main 时模块级会创建 application；让它的默认库也落在临时目录，
# 避免测试收集阶段在仓库 data/ 下生成数据库。
_BOOT_DB = pathlib.Path(tempfile.gettempdir()) / "aluminum_quality_pytest_boot.db"
os.environ.setdefault("QUALITY_DB", str(_BOOT_DB))


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("QUALITY_DB", str(tmp_path / "test_quality.db"))
    from app.main import create_app

    application = create_app()
    application.config.update(TESTING=True)
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


# 样例档案的复核标注（与 sample/试轧记录样例.csv 配套，也是 README 实测数据）
CANONICAL_LABELS = SAMPLE_LABELS


def load_sample_dataset(client):
    """载入内置样例（接口会同时写入配套复核标注），返回 (dataset_id, state)。"""
    resp = client.post("/api/datasets/sample")
    assert resp.status_code == 201, resp.get_data(as_text=True)
    did = resp.get_json()["id"]
    state = client.get(f"/api/datasets/{did}/state").get_json()
    return did, state


def label_all_canonical(client, did, state, labels=None):
    labels = labels or CANONICAL_LABELS
    id_by_key = {s["seg_key"]: s["id"] for s in state["segments"]}
    for seg_key, (kind, start, end) in labels.items():
        sid = id_by_key[seg_key]
        body = {"kind": kind}
        if kind == "interval":
            body.update(start=start, end=end)
        resp = client.put(f"/api/segments/{sid}/label", json=body)
        assert resp.status_code == 200, (seg_key, resp.get_data(as_text=True))
    return id_by_key


def clear_all_labels(client, state):
    for seg in state["segments"]:
        resp = client.delete(f"/api/segments/{seg['id']}/label")
        assert resp.status_code == 200, resp.get_data(as_text=True)
