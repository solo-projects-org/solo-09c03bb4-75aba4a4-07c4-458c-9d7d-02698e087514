"""新计费程序试行回查：最少无法解释笔数的切分求解器。

背景
----
充电站有两种计费口径（金额单位：分；电量单位：Wh；电价单位：分/kWh）：

- 旧程序：逐小时四舍五入到分，再求和
      old = sum_h round_half_up(price[h] * energy[h] / 1000)
- 新程序：先合计再四舍五入到分
      new = round_half_up(sum_h price[h] * energy[h] / 1000)

新程序只可能用在按收款顺序排列的**一个连续段**内（允许整日未启用，即
空段；允许整日使用，即整段）。段内订单按新程序口径解释，段外按旧程序
口径解释；某单的实收金额不等于对应口径的应收金额时，该笔**无法解释**。

建模
----
对第 i 单（0-based，按收款顺序）定义代价

    d[i] = 0            新口径可解释（实收 == new[i]）
    d[i] = 1            新口径不可解释
    base[i] = 1         旧口径不可解释（实收 != old[i]），否则 0

选择连续段 [l, r]（l > r 表示空段）时无法解释的笔数为

    sum_{i<=r 且 i>=l} d[i]  +  sum_{段外} base[i]
  = sum_all(base) + sum_{[l,r]} (d[i] - base[i])

因此最少无法解释笔数 = 总旧口径差异笔数 + 数组 a[i] = d[i]-base[i] 的
**最小子段和**（空段和为 0）。最小子段和可用 Kadane 算法在 O(n) 内求得。

必查名单
--------
题目要求列出「在所有达到最少笔数的切法下都无法解释」的订单。对每个
位置 i：

- 若新旧两种口径都解释不了（base=1 且 d=1）：任何切法都无法解释，必查；
- 若只有旧口径可解释（base=0, d=1）：当且仅当 i 属于**所有**最小代价段
  （任何最优切法都被迫走新口径）时必查；
- 若只有新口径可解释（base=1, d=0）：当且仅当 i **不被任何**最小代价段
  覆盖（任何最优切法都走旧口径）时必查；
- 若两种口径都能解释：永不必查。

在 O(n) 内求出：

- coverable[i]：是否存在某个最小段覆盖 i（i 可在某种最优切法下走新口径）；
- universal[i]：是否所有最小段都覆盖 i（i 在任何最优切法下都走新口径）。
"""

from dataclasses import dataclass

HOURS = 24
_WH_PER_KWH = 1000


def round_half_up_cent(total_milli: int) -> int:
    """把 分*1000 精度的整数金额四舍五入（半数向上）到分。

    电价（分/kWh）× 电量（Wh）= 分·Wh/kWh = 毫分（1/1000 分），
    故除以 1000 并对非负数做半数向上：floor(x + 0.5) = (x + 500) // 1000。
    输入恒为非负整数，无需浮点、无需处理负数银行家舍入。
    """
    return (total_milli + 500) // _WH_PER_KWH


def bill_old(prices, energy):
    """旧程序口径：逐小时四舍五入到分再求和（单位：分）。"""
    total = 0
    for h in range(HOURS):
        total += round_half_up_cent(prices[h] * energy[h])
    return total


def bill_new(prices, energy):
    """新程序口径：先合计再四舍五入到分（单位：分）。"""
    return round_half_up_cent(sum(prices[h] * energy[h] for h in range(HOURS)))


@dataclass
class OrderResult:
    """单笔订单的复算结果。"""

    pos: int
    order_id: str
    received: int          # 实收（分）
    old_bill: int          # 旧程序应收（分）
    new_bill: int          # 新程序应收（分）
    old_explains: bool     # 旧口径能否解释实收
    new_explains: bool     # 新口径能否解释实收
    base: int              # 走旧口径时代价（0/1）
    d: int                 # 走新口径时代价（0/1）
    old_diff: int          # 实收 - 旧应收（分）
    new_diff: int          # 实收 - 新应收（分）


@dataclass
class ReconcileResult:
    """整体复算结果。"""

    orders: list                 # list[OrderResult]，按收款顺序
    min_unexplained: int         # 最少无法解释笔数
    baseline_unexplained: int    # 整日未启用新程序时的无法解释笔数
    chosen_segment: tuple        # (l, r)：一套达到最少笔数的切法（r<l 表示空段）
    must_review: list            # list[str]：所有最优切法下都无法解释的订单号
    covered_by_some: list        # list[bool]：位置是否被某个最小代价段覆盖
    covered_by_all: list         # list[bool]：位置是否被所有最小代价段覆盖


def _min_subarray(a):
    """Kadane：返回 (最小子段和 m, 一套取到 m 的 [l, r])。空段允许，m <= 0。

    cur = min(a[i], cur_prev + a[i])：以 i 结尾的最小段和（延伸或重开），
    并记录段起点；全程维护见过的最小值。
    """
    m = 0
    best_l, best_r = 0, -1  # 空段
    cur = 0
    cur_l = 0
    for i, v in enumerate(a):
        if cur + v < v:
            cur = cur + v           # 延伸当前段更优
        else:
            cur = v                 # 从 i 重开一段
            cur_l = i
        if cur < m:
            m = cur
            best_l, best_r = cur_l, i
    return m, (best_l, best_r)


def _coverage(a, m):
    """求每个位置被最小段（和为 m）覆盖的情况，整体 O(n)。

    coverable[i]：动态规划求以 i 结尾的最小子段和 end[i] 及其（持平取
    最早的）段起点 start[i]；每当 end[i] == m，[start[i], i] 就是一个
    最小段，区间内位置全部标记为可覆盖。

    universal[i]：i 属于所有最小段，当且仅当既不存在完全在 i 左侧、也
    不存在完全在 i 右侧的最小段。用前缀和 P（P[0]=0，段 [l,r] 和为
    P[r+1]-P[l]）正反各扫描一次，配对出所有最小段的端点并传播标记。
    m == 0 时空段本身是最小段，它不覆盖任何位置，故 universal 全为 False。
    """
    n = len(a)
    # --- coverable：标记所有「属于某个最小子段」的位置 ---
    # end[i] = 以 i 结尾的最小子段和；start[i] 记录取到该和时的段起点
    # （单元素段或从 end[i-1] 延伸）。end[i]==m 时把 [start[i], i] 内
    # 所有位置标记为可覆盖。每个位置只可能被从右向左标记一次，整体 O(n)。
    coverable = [False] * n
    end = [0] * n
    start = [0] * n
    for i in range(n):
        if i == 0 or a[i] < end[i - 1] + a[i]:
            # 单元素段严格更优：从 i 重开
            end[i], start[i] = a[i], i
        else:
            # 延伸更优或持平：持平也保留更早的起点，使标记覆盖全部
            # 能取到 end[i] 的段位置
            end[i], start[i] = end[i - 1] + a[i], start[i - 1]
        if end[i] == m:
            for j in range(start[i], i + 1):
                coverable[j] = True

    # --- universal ---
    prefix = [0] * (n + 1)
    for i, v in enumerate(a):
        prefix[i + 1] = prefix[i] + v

    has_left = [False] * n    # 存在右端 r < i 的最小段
    has_right = [False] * n   # 存在左端 l > i 的最小段
    seen = {prefix[0]}
    for k in range(1, n + 1):
        # k = r+1：若有 l 使 P[l] = P[k]-m，则存在最小段右端 r=k-1
        if prefix[k] - m in seen:
            r = k - 1
            if r + 1 < n:
                has_left[r + 1] = True
        seen.add(prefix[k])
    flag = False
    for i in range(n):
        if has_left[i]:
            flag = True
        has_left[i] = flag

    seen = {prefix[n]}
    for k in range(n - 1, -1, -1):
        # k = l：若有 r+1 使 P[r+1] = P[k]+m，则存在最小段左端 l=k
        if prefix[k] + m in seen:
            l = k
            if l - 1 >= 0:
                has_right[l - 1] = True
        seen.add(prefix[k])
    flag = False
    for i in range(n - 1, -1, -1):
        if has_right[i]:
            flag = True
        has_right[i] = flag

    if m == 0:
        # 空段本身就是和为 0 的最小段，它不覆盖任何位置，
        # 因此不存在「被所有最小段覆盖」的位置。
        universal = [False] * n
    else:
        universal = [not has_left[i] and not has_right[i] for i in range(n)]
    return coverable, universal


def reconcile(prices, orders, received):
    """按现行小时电量复算，求最少无法解释笔数与必查名单。

    参数
    ----
    prices:   list[int]，长度 24，非负整数分/kWh
    orders:   list[(order_id, energy[24])]，按**收款顺序**排列；
              energy 为非负整数 Wh
    received: list[int]，与 orders 等长、对齐，非负整数分（实收金额）

    返回 ReconcileResult。
    """
    if len(orders) != len(received):
        raise ValueError("订单数与实收笔数不一致")
    results = []
    a = []
    baseline = 0
    for i, ((oid, energy), cash) in enumerate(zip(orders, received)):
        old = bill_old(prices, energy)
        new = bill_new(prices, energy)
        old_ok = cash == old
        new_ok = cash == new
        base = 0 if old_ok else 1
        d = 0 if new_ok else 1
        baseline += base
        a.append(d - base)
        results.append(
            OrderResult(
                pos=i,
                order_id=oid,
                received=cash,
                old_bill=old,
                new_bill=new,
                old_explains=old_ok,
                new_explains=new_ok,
                base=base,
                d=d,
                old_diff=cash - old,
                new_diff=cash - new,
            )
        )

    m, (l, r) = _min_subarray(a)
    coverable, universal = _coverage(a, m)

    must_review = []
    for i, res in enumerate(results):
        if res.base == 1 and res.d == 1:
            must_review.append(res.order_id)          # 两种口径都解释不了
        elif res.base == 0 and res.d == 1:
            # 只有旧口径能解释：若所有最小段都覆盖 i（任何最优切法都
            # 被迫走新口径），则该单在所有最优切法下都无法解释
            if universal[i]:
                must_review.append(res.order_id)
        elif res.base == 1 and res.d == 0:
            # 只有新口径能解释：若 i 不属于任何最小段（任何最优切法都
            # 走旧口径），则该单在所有最优切法下都无法解释
            if not coverable[i]:
                must_review.append(res.order_id)
        # base=0,d=0：两种口径都能解释，永不必查

    return ReconcileResult(
        orders=results,
        min_unexplained=baseline + m,
        baseline_unexplained=baseline,
        chosen_segment=(l, r),
        must_review=must_review,
        covered_by_some=coverable,
        covered_by_all=universal,
    )
