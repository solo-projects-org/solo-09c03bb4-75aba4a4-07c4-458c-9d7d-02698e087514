"""求解器单元测试：舍入口径、切分最优性（暴力枚举对照）、必查名单、性能。"""
import random
import sys, os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.solver import (
    HOURS,
    bill_new,
    bill_old,
    reconcile,
    round_half_up_cent,
)


# ---------------------------------------------------------------------------
# 舍入口径
# ---------------------------------------------------------------------------

def test_round_half_up_basic():
    assert round_half_up_cent(0) == 0
    assert round_half_up_cent(499) == 0
    assert round_half_up_cent(500) == 1      # 半数向上，不是银行家舍入
    assert round_half_up_cent(1499) == 1
    assert round_half_up_cent(1500) == 2
    assert round_half_up_cent(2500) == 3


def test_old_vs_new_differ_on_odd_prices():
    # 79 分/kWh × 1 kWh = 79 分（整除，无舍入）；两小时旧=新=158 分
    prices = [79, 83] + [0] * 22
    energy = [1000, 1000] + [0] * 22
    assert bill_old(prices, energy) == 162
    assert bill_new(prices, energy) == 162
    # 150 分/kWh × 1 kWh = 150 分，无小数
    prices2 = [150] + [0] * 23
    energy2 = [1000] + [0] * 23
    assert bill_old(prices2, energy2) == 150 and bill_new(prices2, energy2) == 150
    # 构造差异：50 分/kWh × 1 kWh 每小时 = 50 分，无小数；
    # 改用 0.5 分/小时的电量 10 Wh：旧 1+1=2，新 round(1.0)=1
    prices3 = [50, 50] + [0] * 22
    energy3 = [10, 10] + [0] * 22
    assert bill_old(prices3, energy3) == 2
    assert bill_new(prices3, energy3) == 1


def test_zero_price_and_zero_energy():
    prices = [0] * 24
    energy = [12345] * 24
    assert bill_old(prices, energy) == 0 and bill_new(prices, energy) == 0
    prices2 = list(range(24))
    assert bill_old(prices2, [0] * 24) == 0 and bill_new(prices2, [0] * 24) == 0


# ---------------------------------------------------------------------------
# 暴力枚举参考实现
# ---------------------------------------------------------------------------

def brute_force(flags, received_match):
    """枚举所有连续段（含空段），返回 (最少笔数, 最优段集合, 必查位置集合)。

    flags[i] = (base, d)：走旧/走新口径时是否无法解释（1=无法解释）。
    """
    n = len(flags)
    segments = []  # (cost, l, r)，r<l 表示空段
    # 空段
    segments.append((sum(b for b, _ in flags), 0, -1))
    for l in range(n):
        for r in range(l, n):
            cost = 0
            for i in range(n):
                cost += flags[i][1] if l <= i <= r else flags[i][0]
            segments.append((cost, l, r))
    best = min(s[0] for s in segments)
    best_segs = [(l, r) for c, l, r in segments if c == best]
    must = []
    for i in range(n):
        unexplained_everywhere = all(
            flags[i][1] if l <= i <= r else flags[i][0] for l, r in best_segs
        )
        if unexplained_everywhere:
            must.append(i)
    return best, best_segs, must


def random_case(rng, n):
    """随机生成 (prices, orders, received, flags)；金额围绕两种应收构造。"""
    prices = [rng.randrange(0, 200) for _ in range(HOURS)]
    orders = []
    received = []
    flags = []
    for i in range(n):
        oid = f"O{i:04d}"
        energy = [0] * HOURS
        for _ in range(rng.randrange(1, 5)):
            energy[rng.randrange(HOURS)] = rng.randrange(0, 30_001)
        old = bill_old(prices, energy)
        new = bill_new(prices, energy)
        # 随机决定实收：旧应收 / 新应收 / 一个对不上的数
        pick = rng.random()
        if pick < 0.4:
            cash = old
        elif pick < 0.8:
            cash = new
        else:
            cash = max(0, old + rng.choice([3, 5, 9]))
        orders.append((oid, energy))
        received.append(cash)
        flags.append((0 if cash == old else 1, 0 if cash == new else 1))
    return prices, orders, received, flags


def test_min_cost_and_must_review_against_brute_force():
    rng = random.Random(42)
    for trial in range(400):
        n = rng.randrange(1, 9)
        prices, orders, received, flags = random_case(rng, n)
        res = reconcile(prices, orders, received)
        best, best_segs, must_idx = brute_force(flags, received)
        assert res.min_unexplained == best, (
            f"trial {trial}: 最少笔数 {res.min_unexplained} != 暴力 {best}"
        )
        # 展示切法确实达到最少笔数
        l, r = res.chosen_segment
        seg_cost = sum(
            flags[i][1] if l <= i <= r else flags[i][0] for i in range(n)
        )
        assert seg_cost == best
        expect_ids = [orders[i][0] for i in must_idx]
        assert res.must_review == expect_ids, (
            f"trial {trial}: 必查名单 {res.must_review} != 暴力 {expect_ids}"
        )
        # 覆盖标记与暴力最优段集合一致
        for i in range(n):
            assert res.covered_by_some[i] == any(
                l <= i <= r for l, r in best_segs
            )
            assert res.covered_by_all[i] == all(
                l <= i <= r for l, r in best_segs
            )


def test_baseline_when_new_program_never_helps():
    # 所有订单两种口径应收相同（电价取整千，舍入不产生差异），
    # 且实收全部对得上：最少笔数 0，无必查单
    prices = [1000] * 24
    orders = [("A", [2000] + [0] * 23), ("B", [0] * 23 + [3000])]
    received = [bill_old(prices, e) for _o, e in orders]
    res = reconcile(prices, orders, received)
    assert res.min_unexplained == 0
    assert res.baseline_unexplained == 0
    assert res.must_review == []
    assert res.chosen_segment[1] < res.chosen_segment[0]  # 空段也是最优


def test_full_day_segment_allowed():
    # 只有新口径能解释所有单：最优切法必须是整日段 [0, n-1]
    prices = [50, 50] + [0] * 22
    orders, received, flags = [], [], []
    for i in range(5):
        energy = [10, 10] + [0] * 22  # 旧=2, 新=1
        orders.append((f"N{i}", energy))
        received.append(bill_new(prices, energy))
        flags.append((1, 0))
    res = reconcile(prices, orders, received)
    assert res.min_unexplained == 0
    assert res.chosen_segment == (0, 4)
    _, best_segs, must_idx = brute_force(flags, received)
    # 每单只有新口径能解释（base=1,d=0），且最小段只有整日段，故每个位置
    # 都可被某个最小段覆盖 => 必查名单为空
    assert res.must_review == [orders[i][0] for i in must_idx] == []
    assert all(res.covered_by_some) and all(res.covered_by_all)


def test_must_review_when_unexplainable_under_both():
    prices = [50, 50] + [0] * 22
    energy = [10, 10] + [0] * 22  # 旧=2, 新=1（每小时 0.5 分）
    orders = [("X", energy)]
    res = reconcile(prices, orders, [99])  # 两个口径都对不上
    assert res.min_unexplained == 1
    assert res.must_review == ["X"]
    assert res.orders[0].old_diff == 99 - 2
    assert res.orders[0].new_diff == 99 - 1


def test_must_review_only_old_explainable_but_forced_universal():
    """仅旧口径可解释（base=0,d=1, a=+1）的位置，若所有最小段都覆盖它
    （任何最优切法都被迫走新口径），则必查。

    构造 a = [-1, +1, 0]：最小子段和 m=-1，最小段有 [0,0] 与 [0,2]
    （和均为 -1）。位置 1 只被 [0,2] 覆盖、不被 [0,0] 覆盖 => 非
    universal，不必查；
    构造 a = [0, +1, -1]：m=-1，最小段为 [2,2] 与 [0,2]，位置 1 同样
    只被 [0,2] 覆盖。
    构造 a = [-1, +1, -1]：m=-1，最小段只有 [0,0] 和 [2,2]，位置 1
    不被覆盖（走旧口径，可解释）。
    要让 +1 位置 universal，需要所有最小段都跨越它且不存在绕开它的
    等和段：a = [-1, +1, -1, -1]，m=-2，最小段为 [0,3]（-2）与
    [2,3]（-2）——位置 1 只被 [0,3] 覆盖，仍非 universal。
    最终构造 a = [-1, +1, -1, +1, -1]，m=-1：所有最小段都是孤立的
    -1 位置，+1 位置全部不被覆盖。可见 +1 位置 universal 要求每个最小
    段都含它：a = [-2 不可能（取值仅 -1/0/1）]，故用真实 reconcile
    难以构造；这里直接对 _coverage 做白盒验证。
    """
    from app.solver import _coverage

    # a = [-1, +1, -1]，m=-1：最小段有 [0,0]、[2,2]、[0,2]（和均 -1）
    # => 每个位置都可被覆盖；但没有位置属于全部三个段
    coverable, universal = _coverage([-1, 1, -1], -1)
    assert coverable == [True, True, True]
    assert universal == [False, False, False]

    # a = [-1, +1, 0]，m=-1：最小段只有 [0,0]（[0,1]=0、[0,2]=0 非最小）
    coverable, universal = _coverage([-1, 1, 0], -1)
    assert coverable == [True, False, False]
    assert universal == [True, False, False]

    # a = [0, +1, -1]，m=-1：最小段只有 [2,2]
    coverable, universal = _coverage([0, 1, -1], -1)
    assert coverable == [False, False, True]
    assert universal == [False, False, True]

    # 全 0 数组，m=0：空段也是最小段，没有位置属于所有段
    coverable, universal = _coverage([0, 0, 0], 0)
    assert coverable == [True, True, True]
    assert universal == [False, False, False]

    # 单元素 a=[-1]，m=-1：唯一最小段 [0,0]，位置 0 既 coverable 又 universal
    coverable, universal = _coverage([-1], -1)
    assert coverable == [True] and universal == [True]

    # 单元素 a=[0]，m=0：最小段为空段与 [0,0]，位置 0 可覆盖但非 universal
    coverable, universal = _coverage([0], 0)
    assert coverable == [True] and universal == [False]


def test_performance_large_flow():
    rng = random.Random(2026)
    n = 20_000
    prices, orders, received, _flags = random_case(rng, n)
    t0 = time.perf_counter()
    res = reconcile(prices, orders, received)
    elapsed = time.perf_counter() - t0
    assert 0 <= res.min_unexplained <= n
    assert len(res.orders) == n
    # 切法代价核对（抽样区间整体核对一次）
    l, r = res.chosen_segment
    cost = 0
    for item in res.orders:
        in_seg = l <= item.pos <= r
        cost += item.d if in_seg else item.base
    assert cost == res.min_unexplained
    assert elapsed < 3.0, f"2 万单复算耗时 {elapsed:.3f}s，超限"
    print(f"\n2 万单复算耗时 {elapsed*1000:.1f} ms，"
          f"最少无法解释 {res.min_unexplained} 笔，必查 {len(res.must_review)} 笔")
