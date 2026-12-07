"""请求与 CSV 校验：电价、流水 CSV、现行账 CSV。全部数值为非负整数。

约定
----
- 电价：24 个非负整数，单位 分/kWh；
- 实收流水 CSV：表头 `order_id,received`（容忍表头大小写/空格/中文别名），
  每单一行，按收款顺序排列；received 为非负整数分；订单号不可重复；
- 现行账 CSV：表头 `order_id,e0,e1,...,e23`（也接受 `energy` 为 24 个
  分号/竖线分隔值的单字段），e_h 为该单第 h 小时用电量，非负整数 Wh。
"""

import csv
import io

HOURS = 24
MAX_ORDERS = 100_000
MAX_VALUE = 2**63 - 1


class PayloadError(ValueError):
    """负载不合法，消息可直接展示给用户。"""


def _check_nonneg_int(value, what):
    if isinstance(value, bool):
        raise PayloadError(f"{what} 必须是非负整数")
    if isinstance(value, int):
        ivalue = value
    elif isinstance(value, str):
        s = value.strip()
        if not s or not s.lstrip("+").isdigit():
            raise PayloadError(f"{what} 必须是非负整数，收到: {value!r}")
        ivalue = int(s)
    else:
        raise PayloadError(f"{what} 必须是非负整数，收到: {value!r}")
    if ivalue < 0:
        raise PayloadError(f"{what} 不能为负")
    if ivalue > MAX_VALUE:
        raise PayloadError(f"{what} 超出可存储范围")
    return ivalue


def validate_prices(obj):
    """校验 24 小时电价，返回 list[int]（分/kWh）。"""
    if not isinstance(obj, list) or len(obj) != HOURS:
        raise PayloadError(f"电价必须是长度 {HOURS} 的数组（0~23 时）")
    return [
        _check_nonneg_int(v, f"电价 price[{h}]") for h, v in enumerate(obj)
    ]


_HEADER_ALIASES = {
    "order_id": {"order_id", "id", "订单号", "单号", "订单编号"},
    "received": {"received", "amount", "cash", "实收", "实收金额", "金额"},
}


def _normalize_header(field):
    return (field or "").strip().lower().replace("﻿", "")


def _map_headers(header):
    """把表头映射到标准字段名，返回 {标准名: 列下标}。"""
    mapping = {}
    for idx, raw in enumerate(header):
        name = _normalize_header(raw)
        for std, aliases in _HEADER_ALIASES.items():
            if name in {a.lower() for a in aliases} and std not in mapping:
                mapping[std] = idx
    return mapping


def parse_flow_csv(text):
    """解析实收流水 CSV，返回 [(order_id, received)]，保持收款顺序。

    仅做格式层面的校验（非负整数、订单号非空且不重复）。
    """
    if not isinstance(text, str) or not text.strip():
        raise PayloadError("流水内容为空")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if len(rows) < 2:
        raise PayloadError("流水 CSV 至少需要表头和一行数据")
    header, data_rows = rows[0], rows[1:]
    mapping = _map_headers(header)
    if "order_id" not in mapping or "received" not in mapping:
        raise PayloadError(
            "流水表头必须包含订单号与实收金额两列，例如: order_id,received"
        )
    id_col, cash_col = mapping["order_id"], mapping["received"]
    orders = []
    seen = set()
    for line_no, row in enumerate(data_rows, start=2):
        if not row or all(not c.strip() for c in row):
            continue  # 容忍空行
        if max(id_col, cash_col) >= len(row):
            raise PayloadError(f"第 {line_no} 行列数不足，应为 订单号,实收金额")
        oid = row[id_col].strip()
        if not oid:
            raise PayloadError(f"第 {line_no} 行订单号为空")
        if len(oid) > 64:
            raise PayloadError(f"第 {line_no} 行订单号过长: {oid[:20]}…")
        if oid in seen:
            raise PayloadError(f"第 {line_no} 行订单号重复: {oid}")
        seen.add(oid)
        cash = _check_nonneg_int(row[cash_col], f"第 {line_no} 行实收金额")
        orders.append((oid, cash))
    if not orders:
        raise PayloadError("流水 CSV 没有任何有效订单行")
    return orders


def parse_ledger_csv(text):
    """解析现行账 CSV，返回 {order_id: energy[24]}（Wh）。

    支持两种排版：
    1) 宽表：order_id,e0,...,e23 共 25 列；
    2) 窄表：order_id,energy，energy 为 24 个以 ; 或 | 分隔的非负整数。
    """
    if not isinstance(text, str) or not text.strip():
        raise PayloadError("现行账内容为空")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if len(rows) < 2:
        raise PayloadError("现行账 CSV 至少需要表头和一行数据")
    header, data_rows = rows[0], rows[1:]
    mapping = _map_headers(header)
    if "order_id" not in mapping:
        raise PayloadError("现行账表头必须包含订单号列 order_id")
    id_col = mapping["order_id"]

    wide_cols = [None] * HOURS
    energy_col = mapping.get("received")  # 窄表 energy 列可能用通用名
    for idx, raw in enumerate(header):
        name = _normalize_header(raw)
        if name.startswith("e") and name[1:].isdigit():
            h = int(name[1:])
            if 0 <= h < HOURS:
                wide_cols[h] = idx
        if name in {"energy", "hours", "wh", "用电量", "电量", "小时电量"}:
            energy_col = idx
    is_wide = all(c is not None for c in wide_cols)

    ledger = {}
    for line_no, row in enumerate(data_rows, start=2):
        if not row or all(not c.strip() for c in row):
            continue
        if id_col >= len(row):
            raise PayloadError(f"第 {line_no} 行列数不足，缺少订单号")
        oid = row[id_col].strip()
        if not oid:
            raise PayloadError(f"第 {line_no} 行订单号为空")
        if oid in ledger:
            raise PayloadError(f"第 {line_no} 行订单号重复: {oid}")
        if is_wide:
            if max(wide_cols) >= len(row):
                raise PayloadError(f"第 {line_no} 行不足 24 小时电量列")
            energy = [
                _check_nonneg_int(row[wide_cols[h]], f"订单 {oid} 第 {h} 时电量")
                for h in range(HOURS)
            ]
        else:
            if energy_col is None or energy_col >= len(row):
                raise PayloadError(
                    "现行账需为 order_id,e0..e23 宽表，或 order_id,energy 窄表"
                    "（energy 内 24 个数用 ; 或 | 分隔）"
                )
            parts = row[energy_col].replace("|", ";").split(";")
            if len(parts) != HOURS:
                raise PayloadError(
                    f"订单 {oid} 的小时电量应为 {HOURS} 个，实际 {len(parts)} 个"
                )
            energy = [
                _check_nonneg_int(p, f"订单 {oid} 第 {h} 时电量")
                for h, p in enumerate(parts)
            ]
        ledger[oid] = energy
    if not ledger:
        raise PayloadError("现行账 CSV 没有任何有效订单行")
    return ledger
