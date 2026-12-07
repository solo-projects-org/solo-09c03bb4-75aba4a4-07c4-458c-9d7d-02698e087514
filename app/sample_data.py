"""演示用确定性样例：24 小时电价、现行账 CSV、实收流水 CSV。

样例刻意构造出可观察的回查场景：
- 每小时用电量取 Wh 级小值（10~990 Wh），配合 50~115 分/kWh 的电价，
  单笔小时金额常带小数，使「逐小时舍入再求和」与「先合计再舍入」两种
  口径稳定产生 1~2 分差异；
- 收款顺序中段（约第 1/3 到 2/3 处）的订单按**新程序**口径收款，其余按
  旧程序口径收款；
- 再固定加入两个两口径都对不上的差错单，保证必查名单非空。
"""

import csv
import io
import random

from .solver import HOURS, bill_new, bill_old

SAMPLE_SEED = 20261207
SAMPLE_DATE = "2026-12-07"
# 含奇数电价与两个 0 价时段（模拟免费停车充电）
SAMPLE_PRICES = [
    61, 59, 55, 53, 57, 63, 71, 79, 85, 93, 99, 107,
    115, 111, 103, 97, 89, 83, 77, 73, 67, 0, 0, 59,
]


def _random_energy(rng):
    """模拟一次充电：随机起始时段连续充 1~4 小时，每小时 10~990 Wh。

    小电量 + 非整百电价 => 小时金额常出现 .x 分，两种舍入口径稳定有差。
    """
    energy = [0] * HOURS
    start = rng.randrange(HOURS)
    for k in range(rng.randrange(1, 5)):
        energy[(start + k) % HOURS] = rng.randrange(10, 991)
    return energy


def build_sample(n_orders=24, seed=SAMPLE_SEED, date=SAMPLE_DATE, prices=None):
    """返回 (prices, ledger_csv, flow_csv, truth)。

    truth 仅用于演示说明：构造时真实使用新程序的段 [l, r] 与差错单位置。
    求解器应找到不劣于该构造的切法。
    """
    rng = random.Random(seed)
    prices = list(SAMPLE_PRICES if prices is None else prices)
    seg_l = n_orders // 3
    seg_r = (2 * n_orders) // 3  # 含
    # 固定两个差错单（若落在段内/段外均可），保证规模够小时也有必查单
    error_positions = {
        max(0, n_orders // 5),
        min(n_orders - 1, (4 * n_orders) // 5),
    }

    ledger_buf = io.StringIO()
    flow_buf = io.StringIO()
    lw = csv.writer(ledger_buf)
    fw = csv.writer(flow_buf)
    lw.writerow(["order_id"] + [f"e{h}" for h in range(HOURS)])
    fw.writerow(["order_id", "received"])

    differ_count = 0
    for i in range(n_orders):
        oid = f"EV{date.replace('-', '')}-{i + 1:04d}"
        # 段内订单尽量保证两种口径确有差异，以便演示段切分收益
        energy = _random_energy(rng)
        if seg_l <= i <= seg_r:
            for _try in range(20):
                if bill_old(prices, energy) != bill_new(prices, energy):
                    break
                energy = _random_energy(rng)
        if bill_old(prices, energy) != bill_new(prices, energy):
            differ_count += 1
        lw.writerow([oid] + energy)
        old = bill_old(prices, energy)
        new = bill_new(prices, energy)
        if i in error_positions:
            # 两口径都对不上的差错单：偏离 7 分（避开巧合相等）
            received = max(0, old + 7)
        elif seg_l <= i <= seg_r:
            received = new
        else:
            received = old
        fw.writerow([oid, received])

    truth = {
        "segment": [seg_l, seg_r],
        "error_positions": sorted(error_positions),
        "orders_with_bill_diff": differ_count,
        "note": "样例构造时新程序实际使用段（求解器应能找到同代价或更优切法）",
    }
    return prices, ledger_buf.getvalue(), flow_buf.getvalue(), truth
