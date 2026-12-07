"""SQLite 数据访问层。

数据分三类，彼此独立、各自可整份替换：

- 电价：meta 中一份 24 小时电价（分/kWh）；
- 实收流水：flow 表按收款顺序保存订单号与实收金额，带版本号；
  换报失败（格式错误等）时不动旧数据，调用方直接沿用上份；
- 现行账：ledger 表保存每单 24 小时用电量（Wh），可整份重导，
  重导后用已保存的流水重新生成回查名单。
"""

import json
import os
import sqlite3

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS flow_versions (
  version   INTEGER PRIMARY KEY AUTOINCREMENT,
  ts        TEXT NOT NULL,
  n_orders  INTEGER NOT NULL,
  note      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS flow (
  seq       INTEGER NOT NULL,
  order_id  TEXT PRIMARY KEY,
  received  INTEGER NOT NULL CHECK (received >= 0)
);
CREATE TABLE IF NOT EXISTS ledger (
  order_id TEXT NOT NULL,
  hour     INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23),
  energy   INTEGER NOT NULL CHECK (energy >= 0),
  PRIMARY KEY (order_id, hour)
);
CREATE TABLE IF NOT EXISTS events (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      TEXT NOT NULL,
  type    TEXT NOT NULL,
  summary TEXT NOT NULL
);
"""


def init_db(app):
    """建库建表（幂等）。SQLite 文件目录不存在时自动创建。"""
    path = app.config["DB_PATH"]
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.commit()
    finally:
        conn.close()


def get_db():
    """每请求一个连接；isolation_level=None 表示手动控制事务。"""
    if "db" not in g:
        db = sqlite3.connect(
            current_app.config["DB_PATH"], timeout=30, isolation_level=None
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 30000")
        g.db = db
    return g.db


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------

def get_prices(db):
    row = db.execute("SELECT v FROM meta WHERE k = 'prices'").fetchone()
    return json.loads(row["v"]) if row else None


def load_flow(db):
    """按收款顺序返回 [(order_id, received)]；无流水时返回 []。"""
    return [
        (r["order_id"], r["received"])
        for r in db.execute("SELECT order_id, received FROM flow ORDER BY seq")
    ]


def flow_version(db):
    row = db.execute(
        "SELECT version, ts, n_orders, note FROM flow_versions"
        " ORDER BY version DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def load_ledger(db):
    """返回 {order_id: energy[24]}。"""
    result = {}
    for r in db.execute("SELECT order_id, hour, energy FROM ledger"):
        result.setdefault(r["order_id"], [0] * 24)[r["hour"]] = r["energy"]
    return result


def load_events(db, limit=50):
    return [
        {"ts": r["ts"], "type": r["type"], "summary": r["summary"]}
        for r in db.execute(
            "SELECT ts, type, summary FROM events ORDER BY id DESC LIMIT ?",
            (limit,),
        )
    ]


def load_state(db):
    """页面总览。"""
    prices = get_prices(db)
    flow = load_flow(db)
    ledger = load_ledger(db)
    return {
        "prices": prices,
        "flow": {
            "version": flow_version(db),
            "orders": [{"id": oid, "received": cash} for oid, cash in flow],
        },
        "ledger_order_ids": sorted(ledger),
        "events": load_events(db),
    }


# ---------------------------------------------------------------------------
# 写入（调用方已持写锁，并自行包裹事务）
# ---------------------------------------------------------------------------

def replace_prices(db, prices):
    db.execute("DELETE FROM meta WHERE k = 'prices'")
    db.execute(
        "INSERT INTO meta (k, v) VALUES ('prices', ?)", (json.dumps(prices),)
    )


def replace_flow(db, orders, ts, note):
    """整份替换流水并登记新版本，返回新版本号。"""
    db.execute("DELETE FROM flow")
    db.executemany(
        "INSERT INTO flow (seq, order_id, received) VALUES (?, ?, ?)",
        [(i, oid, cash) for i, (oid, cash) in enumerate(orders)],
    )
    cur = db.execute(
        "INSERT INTO flow_versions (ts, n_orders, note) VALUES (?, ?, ?)",
        (ts, len(orders), note),
    )
    return cur.lastrowid


def replace_ledger(db, ledger):
    """整份替换现行账。ledger: {order_id: energy[24]}。"""
    db.execute("DELETE FROM ledger")
    db.executemany(
        "INSERT INTO ledger (order_id, hour, energy) VALUES (?, ?, ?)",
        [
            (oid, h, energy[h])
            for oid, energy in ledger.items()
            for h in range(24)
        ],
    )


def log_event(db, ts, type_, summary):
    db.execute(
        "INSERT INTO events (ts, type, summary) VALUES (?, ?, ?)",
        (ts, type_, summary),
    )
