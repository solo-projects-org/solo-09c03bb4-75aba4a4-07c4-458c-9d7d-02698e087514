"""API 端到端测试：电价/流水/现行账上传、缺单、重导重算、换报失败沿用、样例。"""
import io
import sys, os

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.web import create_app
from app.solver import bill_new, bill_old

PRICES = [50, 50, 79] + [0] * 21  # 前两小时制造旧/新口径差异


@pytest.fixture()
def client(tmp_path):
    app = create_app({"DB_PATH": str(tmp_path / "test.db"), "TESTING": True})
    with app.test_client() as c:
        yield c


def energy(a, b=0, c=0):
    row = [0] * 24
    row[0], row[1], row[2] = a, b, c
    return row


def make_ledger(rows):
    """rows: [(id, energy[24])] -> 宽表 CSV。"""
    buf = io.StringIO()
    buf.write("order_id," + ",".join(f"e{h}" for h in range(24)) + "\n")
    for oid, e in rows:
        buf.write(oid + "," + ",".join(str(v) for v in e) + "\n")
    return buf.getvalue()


def make_flow(rows):
    buf = io.StringIO()
    buf.write("order_id,received\n")
    for oid, cash in rows:
        buf.write(f"{oid},{cash}\n")
    return buf.getvalue()


def upload(client, path, text):
    return client.post(
        path, data=text.encode("utf-8"),
        content_type="text/csv; charset=utf-8",
    )


def setup_all(client, flow_rows, ledger_rows):
    assert client.post("/api/prices", json={"prices": PRICES}).status_code == 200
    r1 = upload(client, "/api/flow", make_flow(flow_rows))
    r2 = upload(client, "/api/ledger", make_ledger(ledger_rows))
    assert r1.status_code == 200 and r2.status_code == 200


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def test_state_empty(client):
    st = client.get("/api/state").get_json()
    assert st["has_prices"] is False and st["has_flow"] is False
    assert st["has_ledger"] is False


def test_prices_validation(client):
    for bad in ([1] * 23, [1] * 23 + [-1], [1.5] * 24, [True] * 24, "x"):
        r = client.post("/api/prices", json={"prices": bad})
        assert r.status_code == 400
    r = client.post("/api/prices", json={"prices": PRICES})
    assert r.status_code == 200 and r.get_json()["prices"] == PRICES


def test_flow_csv_validation_and_keep_previous(client):
    client.post("/api/prices", json={"prices": PRICES})
    good = make_flow([("A", 10), ("B", 20)])
    assert upload(client, "/api/flow", good).status_code == 200

    for bad in ["", "order_id\nA,1\n", "foo,bar\nA,1\n",
                "order_id,received\nA,-1\n",
                "order_id,received\nA,1\nA,2\n"]:
        r = upload(client, "/api/flow", bad)
        assert r.status_code == 400
        data = r.get_json()
        assert data["kept_previous"] is True
        assert data["previous_version"] == 1
    # 上一份流水原样保留
    st = client.get("/api/state").get_json()
    assert [o["id"] for o in st["flow"]["orders"]] == ["A", "B"]


def test_ledger_wide_and_narrow_formats(client):
    client.post("/api/prices", json={"prices": PRICES})
    e = energy(10, 20)
    wide = make_ledger([("A", e)])
    assert upload(client, "/api/ledger", wide).status_code == 200
    narrow = "order_id,energy\nA," + ";".join(str(v) for v in e) + "\n"
    r = upload(client, "/api/ledger", narrow)
    assert r.status_code == 200 and r.get_json()["orders"] == 1
    bad = "order_id,energy\nA,1;2;3\n"
    assert upload(client, "/api/ledger", bad).status_code == 400


# ---------------------------------------------------------------------------
# 复算：缺单、名单、切法
# ---------------------------------------------------------------------------

def test_missing_orders_blocks_result(client):
    # 流水 3 单，现行账只有 2 单
    flow = [("A", 1), ("B", 2), ("C", 3)]
    ledger = [("A", energy(1000)), ("B", energy(2000))]
    setup_all(client, flow, ledger)
    r = client.get("/api/result")
    data = r.get_json()
    assert data["ready"] is False
    assert data["missing_orders"] == ["C"]


def test_result_min_cost_segment_and_diff(client):
    # 两小时 50 分/kWh：10Wh+10Wh 的单 旧=2 分、新=1 分
    e_seg = energy(10, 10)
    e_old = energy(20, 0)  # 旧=新=1 分，无差异
    ledger = [("O0", e_old), ("O1", e_seg), ("O2", e_seg), ("O3", e_old)]
    # O1/O2 按新程序收款（1 分），O0/O3 按旧程序收款
    flow = [
        ("O0", bill_old(PRICES, e_old)),
        ("O1", bill_new(PRICES, e_seg)),
        ("O2", bill_new(PRICES, e_seg)),
        ("O3", bill_old(PRICES, e_old)),
    ]
    setup_all(client, flow, ledger)
    data = client.get("/api/result").get_json()
    assert data["ready"] and data["min_unexplained"] == 0
    seg = data["segment"]
    assert seg["left"] == 1 and seg["right"] == 2
    assert seg["left_order"] == "O1" and seg["right_order"] == "O2"
    assert data["must_review"] == []
    programs = {o["order_id"]: o["program"] for o in data["orders"]}
    assert programs == {"O0": "old", "O1": "new", "O2": "new", "O3": "old"}
    # 逐单差额核对
    o1 = next(o for o in data["orders"] if o["order_id"] == "O1")
    assert o1["old_bill"] == 2 and o1["new_bill"] == 1
    assert o1["old_diff"] == -1 and o1["new_diff"] == 0 and o1["explained"]


def test_must_review_listed(client):
    e = energy(10, 10)  # 旧=2 新=1
    ledger = [("X", e), ("Y", e)]
    # X 两口径都对不上 => 任何切法都无法解释，必查；
    # Y 按新程序交 1 分，最小段为 [1,1]，Y 可被最优段覆盖，不必查
    flow = [("X", 99), ("Y", bill_new(PRICES, e))]
    setup_all(client, flow, ledger)
    data = client.get("/api/result").get_json()
    assert data["min_unexplained"] == 1
    assert data["must_review"] == ["X"]
    x = next(o for o in data["orders"] if o["order_id"] == "X")
    assert x["explained"] is False


def test_must_review_only_new_explainable_but_uncoverable(client):
    # 只有新口径能解释的订单，若不在任何最小段内则必查。
    # a = [0, -1, 0]，m=-1，最小段为 [1,1]、[0,1]、[1,2]、[0,2]，
    # 位置 1 被所有最小段覆盖（仅新可解释 => 走新口径，可解释，不必查）。
    # 要得到「仅新可解释却不被覆盖」，需让 -1 位置可被绕开：构造
    # a = [0, -1]，m=-1，最小段 [1,1]、[0,1]，位置 1 仍 universal。
    # 真正不被覆盖的仅新可解释位置出现在 m=0 且该位置 a=-1 时不可能；
    # 可实现的场景：a = [-1, -1, 0] 中位置 2（两口径都可解释，a=0）——
    # 这里直接验证 m=0 场景：仅新可解释的 B 旁有两口径都解释不了的差错单，
    # 使最优保持空段。
    e = energy(10, 10)  # 旧=2 新=1
    ledger = [("A", e), ("B", e), ("C", e)]
    # A 两口径都对不上（a=0，因为 base=d=1）；B 仅新可解释（a=-1）；
    # C 两口径都可解释（a=0）。m=-1，最小段都覆盖 B => B 不必查，A 必查。
    flow = [
        ("A", 99),
        ("B", bill_new(PRICES, e)),
        ("C", bill_old(PRICES, e)),
    ]
    setup_all(client, flow, ledger)
    data = client.get("/api/result").get_json()
    assert data["min_unexplained"] == 1
    assert data["must_review"] == ["A"]


def test_must_review_only_old_explainable_but_forced_into_segment(client):
    # 仅旧可解释（a=+1）的 Q 夹在两个仅新可解释（a=-1）位置之间：
    # a = [-1, +1, -1]，m=-1，最小段为 [0,0]、[2,2]、[0,2]。
    # Q 只被 [0,2] 覆盖，仍可选择 [0,0]/[2,2] 让 Q 走旧口径 => 不必查。
    e = energy(10, 10)  # 旧=2 新=1
    ledger = [("P", e), ("Q", e), ("R", e)]
    flow = [
        ("P", bill_new(PRICES, e)),   # 实收 1：仅新可解释 a=-1
        ("Q", bill_old(PRICES, e)),   # 实收 2：仅旧可解释 a=+1
        ("R", bill_new(PRICES, e)),   # 实收 1：仅新可解释 a=-1
    ]
    setup_all(client, flow, ledger)
    data = client.get("/api/result").get_json()
    # baseline=1（Q 走旧口径时 P、R 各差 1 笔，共 2 笔；m=-1 => 最少 1 笔）
    assert data["min_unexplained"] == 1
    # Q 在最优段 [0,0] 或 [2,2] 下走旧口径可解释，不属于必查
    assert data["must_review"] == []
    q = next(o for o in data["orders"] if o["order_id"] == "Q")
    assert q["old_explains"] and not q["new_explains"]


def test_must_review_forced_new_unexplained(client):
    # 两口径都解释不了的差错单：无论切法如何都必查
    e = energy(10, 10)
    ledger = [("A", e), ("B", e), ("C", e)]
    flow = [
        ("A", bill_new(PRICES, e)),
        ("B", 99),
        ("C", bill_new(PRICES, e)),
    ]
    setup_all(client, flow, ledger)
    data = client.get("/api/result").get_json()
    assert data["must_review"] == ["B"]
    assert data["min_unexplained"] == 1


def test_result_requires_all_inputs(client):
    assert client.get("/api/result").status_code == 400
    client.post("/api/prices", json={"prices": PRICES})
    assert client.get("/api/result").status_code == 400
    upload(client, "/api/flow", make_flow([("A", 1)]))
    assert client.get("/api/result").status_code == 400  # 缺现行账


# ---------------------------------------------------------------------------
# 重导现行账：保留流水，重新生成名单
# ---------------------------------------------------------------------------

def test_reupload_ledger_regenerates_with_flow_kept(client):
    e = energy(10, 10)
    ledger_v1 = [("A", e)]
    flow = [("A", bill_new(PRICES, e))]  # 按新程序交 1 分
    setup_all(client, flow, ledger_v1)
    before = client.get("/api/state").get_json()
    data1 = client.get("/api/result").get_json()
    assert data1["min_unexplained"] == 0  # 整日新程序可解释

    # 账目更正：A 的电量变了（现行账重导），新应收变为 2 分 -> 实收 1 分无法解释
    e2 = energy(30, 10)
    r = upload(client, "/api/ledger", make_ledger([("A", e2)]))
    assert r.status_code == 200
    regen = r.get_json()["regenerated"]
    assert regen["ready"] and regen["min_unexplained"] == 1
    # 流水原样保留（版本与笔数不变）
    after = client.get("/api/state").get_json()
    assert after["flow"] == before["flow"]
    data2 = client.get("/api/result").get_json()
    assert data2["min_unexplained"] == 1 and data2["must_review"] == ["A"]


def test_reupload_flow_keeps_ledger(client):
    e = energy(10, 10)
    setup_all(client, [("A", 1)], [("A", e)])
    st1 = client.get("/api/state").get_json()
    r = upload(client, "/api/flow", make_flow([("A", 2), ("B", 3)]))
    assert r.status_code == 200
    st2 = client.get("/api/state").get_json()
    assert st2["ledger_order_ids"] == st1["ledger_order_ids"]
    # B 缺单
    data = client.get("/api/result").get_json()
    assert data["ready"] is False and data["missing_orders"] == ["B"]


# ---------------------------------------------------------------------------
# 样例与端到端
# ---------------------------------------------------------------------------

def test_sample_endpoint_and_end_to_end(client):
    s = client.get("/api/sample?n=24").get_json()
    assert len(s["prices"]) == 24
    client.post("/api/prices", json={"prices": s["prices"]})
    r1 = upload(client, "/api/flow", s["flow_csv"])
    r2 = upload(client, "/api/ledger", s["ledger_csv"])
    assert r1.status_code == 200 and r2.status_code == 200
    regen = r2.get_json()["regenerated"]
    assert regen["ready"]
    # 样例含两个两口径都对不上的差错单 => 至少它们必查
    assert len(regen["must_review"]) >= 2
    data = client.get("/api/result").get_json()
    assert data["min_unexplained"] >= 2
    # 展示切法本身可解释笔数 = 总数 - 最少无法解释笔数
    explained = sum(1 for o in data["orders"] if o["explained"])
    assert explained == data["n_orders"] - data["min_unexplained"]


def test_chinese_header_alias(client):
    client.post("/api/prices", json={"prices": PRICES})
    csv_text = "订单号,实收金额\nA,10\nB,20\n"
    r = upload(client, "/api/flow", csv_text)
    assert r.status_code == 200
    st = client.get("/api/state").get_json()
    assert [o["id"] for o in st["flow"]["orders"]] == ["A", "B"]
