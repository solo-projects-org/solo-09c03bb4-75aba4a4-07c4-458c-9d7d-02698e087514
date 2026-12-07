"""Flask 应用：新计费程序试行回查台。

数据流
------
1. 设定当前账日 24 小时电价（分/kWh）；
2. 上传实收流水 CSV（按收款顺序：订单号, 实收分）——失败沿用上一份；
3. 上传现行账 CSV（订单号 + 24 小时电量 Wh）——账目更正或同日重导后，
   保留已上传流水，用新账重新生成回查名单；
4. /api/result 复算：流水里有、现行账找不到的订单列入缺单，等账目齐备
   再出名单；齐备时求最少无法解释笔数、所有最优切法下都无法解释的必查
   订单，并给出一套切法及逐单差额。
"""

import os
import threading
from datetime import datetime

from flask import Flask, g, jsonify, render_template, request

from . import db as db_mod
from .db import get_db
from . import sample_data
from .solver import reconcile
from .validation import (
    PayloadError,
    parse_flow_csv,
    parse_ledger_csv,
    validate_prices,
)

# 所有写操作共用一把锁串行执行，SQLite 单写者足矣。
WRITE_LOCK = threading.Lock()


def create_app(config=None):
    app = Flask(__name__)
    app.config["DB_PATH"] = os.environ.get(
        "DB_PATH", os.path.join(os.getcwd(), "data", "billing.db")
    )
    if config:
        app.config.update(config)
    db_mod.init_db(app)

    @app.teardown_appcontext
    def close_db(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    def err(status, message):
        return jsonify({"error": message}), status

    def now_str():
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def read_upload_text(field="file"):
        """从 multipart 文件或 raw body 读取文本。"""
        if field in request.files:
            return request.files[field].read().decode("utf-8-sig")
        raw = request.get_data()
        if not raw:
            return ""
        return raw.decode("utf-8-sig")

    def build_result(db, prices, flow, ledger):
        """复算核心。返回 JSON 可序列化的响应字典。"""
        missing = [oid for oid, _cash in flow if oid not in ledger]
        if missing:
            return {
                "ready": False,
                "reason": "现行账缺少流水订单，等账目齐备再出名单",
                "missing_orders": missing,
                "n_flow": len(flow),
                "n_ledger": len(ledger),
            }
        orders = [(oid, ledger[oid]) for oid, _cash in flow]
        received = [cash for _oid, cash in flow]
        res = reconcile(prices, orders, received)
        l, r = res.chosen_segment
        # 展示切法：段内位置标 new，段外标 old；空段时 r < l
        per_order = []
        for item in res.orders:
            in_segment = l <= item.pos <= r
            per_order.append(
                {
                    "pos": item.pos,
                    "order_id": item.order_id,
                    "received": item.received,
                    "old_bill": item.old_bill,
                    "new_bill": item.new_bill,
                    "old_diff": item.old_diff,
                    "new_diff": item.new_diff,
                    "old_explains": item.old_explains,
                    "new_explains": item.new_explains,
                    "program": "new" if in_segment else "old",
                    "explained": (
                        item.new_explains if in_segment else item.old_explains
                    ),
                }
            )
        return {
            "ready": True,
            "n_orders": len(flow),
            "min_unexplained": res.min_unexplained,
            "baseline_unexplained": res.baseline_unexplained,
            "segment": {
                "left": l,
                "right": r,
                "empty": r < l,
                "all_day": l == 0 and r == len(flow) - 1,
                "left_order": flow[l][0] if r >= l else None,
                "right_order": flow[r][0] if r >= l else None,
            },
            "must_review": res.must_review,
            "n_must_review": len(res.must_review),
            "orders": per_order,
        }

    # ------------------------------------------------------------------
    # 页面
    # ------------------------------------------------------------------

    @app.get("/")
    def index():
        return render_template("index.html")

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    @app.get("/api/state")
    def api_state():
        st = db_mod.load_state(get_db())
        st["has_prices"] = st["prices"] is not None
        st["has_flow"] = bool(st["flow"]["orders"])
        st["has_ledger"] = bool(st["ledger_order_ids"])
        return jsonify(st)

    @app.get("/api/result")
    def api_result():
        db = get_db()
        prices = db_mod.get_prices(db)
        flow = db_mod.load_flow(db)
        ledger = db_mod.load_ledger(db)
        if prices is None:
            return err(400, "尚未设定 24 小时电价")
        if not flow:
            return err(400, "尚未上传实收流水 CSV")
        if not ledger:
            return err(400, "尚未上传现行账 CSV")
        return jsonify(build_result(db, prices, flow, ledger))

    @app.get("/api/sample")
    def api_sample():
        n = request.args.get("n", default=24, type=int) or 24
        n = max(2, min(n, 500))
        prices, ledger_csv, flow_csv, truth = sample_data.build_sample(n)
        return jsonify(
            {
                "prices": prices,
                "ledger_csv": ledger_csv,
                "flow_csv": flow_csv,
                "truth": truth,
            }
        )

    # ------------------------------------------------------------------
    # 电价
    # ------------------------------------------------------------------

    @app.post("/api/prices")
    def api_prices():
        body = request.get_json(silent=True)
        if body is None:
            return err(400, "请求体必须是 JSON")
        try:
            prices = validate_prices(body.get("prices"))
        except PayloadError as e:
            return err(400, str(e))
        with WRITE_LOCK:
            db = get_db()
            try:
                db.execute("BEGIN IMMEDIATE")
                db_mod.replace_prices(db, prices)
                db_mod.log_event(db, now_str(), "prices", f"设定 24 小时电价")
                db.execute("COMMIT")
            except Exception as e:  # pragma: no cover - 兜底
                db.execute("ROLLBACK")
                return err(500, f"电价保存失败: {e}")
        return jsonify({"ok": True, "prices": prices})

    # ------------------------------------------------------------------
    # 实收流水：换报失败沿用上一份
    # ------------------------------------------------------------------

    @app.post("/api/flow")
    def api_flow():
        text = read_upload_text()
        try:
            orders = parse_flow_csv(text)
        except PayloadError as e:
            # 换报失败：不动任何数据，沿用上份流水
            db = get_db()
            prev = db_mod.flow_version(db)
            return (
                jsonify(
                    {
                        "ok": False,
                        "kept_previous": True,
                        "error": str(e),
                        "previous_version": prev["version"] if prev else None,
                    }
                ),
                400,
            )
        with WRITE_LOCK:
            db = get_db()
            try:
                db.execute("BEGIN IMMEDIATE")
                version = db_mod.replace_flow(db, orders, now_str(), "上传实收流水")
                db_mod.log_event(
                    db, now_str(), "flow",
                    f"流水第 {version} 版：{len(orders)} 单（按收款顺序）",
                )
                db.execute("COMMIT")
            except Exception as e:  # pragma: no cover - 兜底
                db.execute("ROLLBACK")
                return err(500, f"流水保存失败，已沿用上份: {e}")
        return jsonify({"ok": True, "version": version, "orders": len(orders)})

    # ------------------------------------------------------------------
    # 现行账：更正/重导后保留流水，重新生成名单
    # ------------------------------------------------------------------

    @app.post("/api/ledger")
    def api_ledger():
        text = read_upload_text()
        try:
            ledger = parse_ledger_csv(text)
        except PayloadError as e:
            return (
                jsonify({"ok": False, "kept_previous": True, "error": str(e)}),
                400,
            )
        with WRITE_LOCK:
            db = get_db()
            try:
                db.execute("BEGIN IMMEDIATE")
                db_mod.replace_ledger(db, ledger)
                db_mod.log_event(
                    db, now_str(), "ledger",
                    f"现行账重新生成/重导：{len(ledger)} 单，已保留流水",
                )
                db.execute("COMMIT")
            except Exception as e:  # pragma: no cover - 兜底
                db.execute("ROLLBACK")
                return err(500, f"现行账保存失败，已沿用上份: {e}")
            prices = db_mod.get_prices(db)
            flow = db_mod.load_flow(db)
            regenerated = None
            if prices is not None and flow:
                regenerated = build_result(db, prices, flow, ledger)
        return jsonify(
            {
                "ok": True,
                "orders": len(ledger),
                "regenerated": regenerated,
            }
        )

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=8000, threaded=True)
