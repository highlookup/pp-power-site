# -*- coding: utf-8 -*-
"""收盘窗口检查：只在交易时段（可能取到盘中价）阻止提交。

历史教训（11-24 事故）：腾讯月线接口对「当月未完成的 K 线」，close 字段
返回的是盘中最新价而非收盘价。盘中运行若直接提交，页面会长期显示错误价格。

旧版逻辑（已废弃）：只判断"当前北京时间是否过 15:30"。
问题：GitHub 免费版 schedule 延迟 3~9 小时（2026-12-22 六个时段全部漂移到
次日凌晨），凌晨运行全部被 15:30 门槛拒绝 -> 白天算好的收盘数据永远提交
不上去，页面停留旧版本，形成死循环。

新版逻辑：只在可能取到盘中价的时段阻止提交——
  - 交易时段（周一至周五 09:15~15:30，含集合竞价）：月线当月 close 是
    盘中价，绝不能提交；
  - 其余时段（每日 15:30 之后、周末、节假日夜间/凌晨）：最近一个交易日
    已收盘，月线 close 就是真实收盘价，稳定可靠，允许提交。

注：数据源（腾讯月线）本身不做节假日区分，周末拉到的当月 close 是最近
交易日收盘价；若周六运行时数据源尚未更新周五收盘，产生的差异会在下一次
运行中被纠正（幂等重算），不会造成长期错误。
另外保留旧版兜底：万一 GitHub 调度把运行漂移到交易时段（如延迟到上午
10 点），依然会被本检查拦住，与旧版行为一致。

退出码 0 = 允许提交；1 = 交易时段，跳过提交。
"""
import sys
from datetime import datetime, timezone, timedelta

BJ = timezone(timedelta(hours=8))

# 交易时段（北京时间，周一~周五）：09:15 集合竞价 ~ 15:30（15:00 收盘
# 留 30 分钟给数据源更新）。此窗口内月线 close 为盘中价，禁止提交。
BLOCK_FROM_MIN = 9 * 60 + 15   # 09:15
BLOCK_TO_MIN = 15 * 60 + 30    # 15:30


def main():
    now = datetime.now(BJ)
    minutes = now.hour * 60 + now.minute
    weekday = now.weekday()  # 0=周一 ... 6=周日

    in_trading_window = weekday <= 4 and BLOCK_FROM_MIN <= minutes < BLOCK_TO_MIN

    if in_trading_window:
        print(f"北京时间 {now:%H:%M} 处于交易时段（09:15~15:30），"
              f"当日收盘数据尚未确定，跳过提交")
        return 1

    print(f"北京时间 {now:%H:%M}（周{'一二三四五六日'[weekday]}）"
          f"不在交易时段，最近交易日已收盘，允许提交")
    return 0


if __name__ == "__main__":
    sys.exit(main())
