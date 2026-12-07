# 充电站新计费试行回查台

新计费程序试行期间可能回退。本工具按**当前账日 24 小时电价**与**现行
小时电量**复算每笔订单在两种计费程序下的应收金额，从按收款顺序排列的
实收流水里，找出最少有多少笔实收无法解释，并列出在所有达到该最少笔数的
切法下都无法解释、**必须回查**的订单。Flask + SQLite，网页操作，
Docker Compose 一键启动。

## 两种计费口径

金额单位为分，电量为 Wh，电价为分/kWh，全程整数运算、无浮点误差：

- 旧程序：逐小时四舍五入到分再求和
  `old = Σ round_half_up(price[h] × energy[h] / 1000)`
- 新程序：先合计再四舍五入到分
  `new = round_half_up(Σ price[h] × energy[h] / 1000)`

半数向上用整数实现：`(x + 500) // 1000`。

## 切分模型

新程序只可能用在按收款顺序排列的**一个连续段**内（允许整日启用，即整段；
允许整日未启用，即空段）。段内订单按新口径解释，段外按旧口径解释；实收
不等于对应口径应收时，该笔无法解释。

对第 i 单记 `base[i]`（旧口径不可解释为 1）、`d[i]`（新口径不可解释为 1），
令 `a[i] = d[i] − base[i]`。段 `[l,r]` 的无法解释笔数为

```
Σ base + Σ_{[l,r]} a[i]
```

故最少笔数 = 旧口径差异总笔数 + 数组 `a` 的**最小子段和**（Kadane，O(n)，
允许空段，和为 0）。

**必查名单**（在所有最优切法下都无法解释的订单）按四种情形判定：

| 旧口径 | 新口径 | 判定 |
| --- | --- | --- |
| 不可解释 | 不可解释 | 任何切法都无法解释，必查 |
| 可解释 | 不可解释 | 仅当该位置属于**所有**最小段（被迫走新口径）时必查 |
| 不可解释 | 可解释 | 仅当该位置**不被任何**最小段覆盖（只能走旧口径）时必查 |
| 可解释 | 可解释 | 永不必查 |

覆盖关系在一次线性扫描内求出（记录取最小段和的段起点；`m=0` 时空段本身
是最小段，没有位置属于所有最小段）。

## 快速开始

### Docker Compose（推荐）

```bash
docker compose up --build
# 打开 http://localhost:8080
```

SQLite 数据保存在卷 `billing-data`（容器内 `/data/billing.db`）。

### 本地运行

```bash
pip install -r requirements.txt
python -m app.web          # http://localhost:8000
```

### 运行测试

```bash
pip install pytest
python -m pytest tests/ -q
```

## 网页使用

1. **设定电价**：填入 24 个非负整数（分/kWh），JSON 数组或逗号分隔。
2. **上传实收流水 CSV**：表头 `order_id,received`（也接受中文表头
   `订单号,实收金额`），每单一行，**按收款顺序**，实收为非负整数分。
   换报失败（格式错误等）时**不动旧数据，沿用上一份**，页面明示。
3. **上传现行账 CSV**：宽表 `order_id,e0,e1,…,e23`（24 小时用电量，
   非负整数 Wh），或窄表 `order_id,energy`（24 个数用 `;` 或 `|` 分隔）。
   账目更正或同日重导后重新上传即可：**流水保留，名单自动重新生成**。
4. **开始复算**：
   - 流水中有、现行账找不到的订单列入**缺单**，等账目齐备再出名单；
   - 齐备时展示最少无法解释笔数、必查订单名单、一套达到最少笔数的切法
     （段边界订单号，标注整日启用/整日未启用），以及**逐单差额**
     （实收−旧应收、实收−新应收，单位分）供复算。
5. 「填入演示样例 / 一键上传样例三件套」可直接生成一套含真实新程序段与
   差错单的确定性演示数据。

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/state` | 总览：电价、流水版本与订单、现行账订单、操作日志 |
| POST | `/api/prices` | JSON `{prices:[24]}` 设定 24 小时电价 |
| POST | `/api/flow` | 上传流水 CSV（raw body 或 multipart `file`）；失败返回 `kept_previous:true` |
| POST | `/api/ledger` | 上传现行账 CSV；成功且材料齐备时响应内含重新生成的名单 `regenerated` |
| GET | `/api/result` | 复算：缺单（`ready:false`）或完整名单与切法 |
| GET | `/api/sample?n=24` | 确定性演示样例（电价 + 两份 CSV + 构造真值） |

`/api/result` 主要字段：`min_unexplained`、`baseline_unexplained`（整日
未启用时的笔数）、`segment`（`left/right/empty/all_day/left_order/right_order`）、
`must_review`、`orders[*]`（含 `old_bill/new_bill/old_diff/new_diff/program/explained`）。

## 数据与并发

- 电价、流水、现行账三类数据独立存储，各自可整份替换；流水带版本号，
  换报失败时保留旧版本。
- 所有写操作共用一把应用内锁串行执行，SQLite 单写者；每次替换在单事务内
  提交，异常即回滚。
- 现行账重导不触碰流水；重导后用已保存流水立即重新生成名单。

## 目录结构

```
app/
  web.py          # Flask 路由、写锁、事务、复算编排
  solver.py       # 两种口径计费、Kadane 最小子段、必查名单覆盖分析
  validation.py   # 电价/流水 CSV/现行账 CSV 校验
  db.py           # SQLite 模式与读写
  sample_data.py  # 确定性演示样例
  templates/ static/
tests/
  test_solver.py  # 舍入口径、400 例暴力枚举对照最优性与必查名单、覆盖白盒、性能
  test_api.py     # 端到端：校验/缺单/重导重算/换报沿用/样例
```
