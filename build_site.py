# -*- coding: utf-8 -*-
"""
购买力顶底模型 · 公开站生成器
拉取上证月线 + 官方M2 → 计算购买力通道 → 生成 index.html（自包含）+ data.json

用法：python build_site.py
"""
import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 北京时间（UTC+8）。GitHub Actions 运行在 UTC，必须显式换算，
# 否则云端生成的时间戳会比北京时间慢 8 小时，页面显示的时间看起来像没更新。
BJ_TZ = timezone(timedelta(hours=8))


def now_bj():
    """返回北京时间的当前时间（带时区信息）。"""
    return datetime.now(BJ_TZ)


# A股 15:00 收盘。15:00 之后行情即定型，无需再等缓冲——
# 原先写死「15:30 之后才算收盘」是拍脑袋的钟点假设，导致 15:00~15:30
# 之间点更新会白跑一趟（2026-12-24 就是 15:07 点，退回 12-23 没更新）。
# 现在改为看实时行情里的「行情时间戳」是否已过 15:00，不再按钟点猜。
CLOSE_MINUTE = 15 * 60          # 15:00
QUOTE_STALE_MINUTES = 10        # 行情时间戳超过这么久没动，视为休市
_UNSET = object()               # 区分「未传参」与「显式传 None」


def quote_snapshot():
    """取上证实时快照：{"close", "quote_time"(datetime), "prev_close"}。

    腾讯 qt.gtimg.cn 返回 GBK，第 3 位是当前价、第 4 位昨收、
    第 30 位是行情时间戳（格式 YYYYMMDDHHMMSS，如 20261224151300）。
    该接口不可用时返回 None，由调用方退化为钟点判断。
    """
    try:
        req = urllib.request.Request(
            QUOTE_API, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/",
                                "Accept": "*/*", "Connection": "close"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
        txt = raw.decode("gbk", errors="replace")
        body = txt.split('"')[1] if '"' in txt else ""
        f = body.split("~")
        if len(f) < 31:
            return None
        ts = f[30].strip()
        if len(ts) < 14:
            return None
        return {
            "close": float(f[3]),
            "prev_close": float(f[4]),
            "quote_time": datetime.strptime(ts[:14], "%Y%m%d%H%M%S").replace(tzinfo=BJ_TZ),
        }
    except Exception:
        return None


def day_is_settled(day, now=None, quote=_UNSET):
    """判断某交易日 day（YYYY-MM-DD）是否已确定收盘。

    优先级：
      1. day 早于今天              -> 已收盘
      2. day 晚于今天              -> 未收盘
      3. 实时行情时间戳就在 day 当天：
         已过 15:00 -> 已收盘（15:00 一过行情就定型，不用等 15:30 那种假设缓冲）
         未到 15:00 -> 未收盘
      4. 实时行情时间戳停在更早日期  -> 未收盘（该日没开市，不能拿旧价格冒充）
      5. 拿不到实时行情            -> 退化为钟点判断：当天需过 15:00

    quote 参数用于测试注入；不传则内部去取，显式传 None 表示「确认拿不到」。
    """
    now = now or now_bj()
    today = now.date().isoformat()
    if day < today:
        return True
    if day > today:
        return False

    qt = quote_snapshot() if quote is _UNSET else quote
    if qt:
        if qt["quote_time"].date().isoformat() == day:
            qm = qt["quote_time"].hour * 60 + qt["quote_time"].minute
            return qm >= CLOSE_MINUTE
        # 有行情但停在其他日期：说明这天没有成交数据，不能当已收盘
        return False

    # 拿不到实时行情：按钟点保守判断
    return now.hour * 60 + now.minute >= CLOSE_MINUTE


def last_settled_trade_date():
    """返回「最近一个已确定收盘」的交易日（YYYY-MM-DD，北京时间口径）。

    为什么不看钟点、只看数据：
    GitHub 免费版 schedule 延迟 3~9 小时是常态（2026-12-22 六个计划时段
    全部漂移到次日凌晨），按「运行当刻」判断必然出错——凌晨跑就整日漏更，
    盘中跑就把盘中价当收盘价（11-24 事故：上午取到 3569.23，真实收盘
    3548.37）。

    这里改为用日线数据本身反推：取最近若干根日K，最后一个「已确定收盘」
    的日期就是截止日。是否已收盘由 day_is_settled 用实时行情时间戳判定，
    而不是写死 15:30 缓冲。
    数据源没更新到今天的收盘（例如刚过 15:00 接口还没刷新）时，自动退回
    上一交易日，宁可少更一天也不写错数据，下一次运行会自然补上。
    """
    today = now_bj().date().isoformat()
    try:
        days = fetch_sse_days()
    except Exception as e:
        # 日线接口异常时退化为按星期推算，保证流程不中断
        print(f"      警告：日线接口异常（{e}），改用日历推算截止日")
        return _settled_by_calendar()

    qt = quote_snapshot()
    for d in reversed(days):
        if day_is_settled(d, quote=qt):
            return d
        if d < today:
            return d
    return days[0] if days else _settled_by_calendar()


def _settled_by_calendar():
    """按星期推算最近已收盘交易日（日线接口不可用时的退化方案）。"""
    now = now_bj()
    d = now.date()
    if d.weekday() <= 4 and now.hour * 60 + now.minute >= CLOSE_MINUTE:
        return d.isoformat()
    d = d - timedelta(days=1)
    while d.weekday() > 4:
        d = d - timedelta(days=1)
    return d.isoformat()

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
HERE = Path(__file__).resolve().parent

# ---------------- GDP 年度值（万亿元） ----------------
GDP_Y = {
    1999: 8.967, 2000: 9.921, 2001: 10.966, 2002: 12.033, 2003: 13.742,
    2004: 16.184, 2005: 18.732, 2006: 21.943, 2007: 27.023, 2008: 31.952,
    2009: 34.909, 2010: 41.212, 2011: 48.794, 2012: 53.861, 2013: 59.296,
    2014: 64.356, 2015: 68.886, 2016: 74.640, 2017: 83.204, 2018: 91.928,
    2019: 98.652, 2020: 101.357, 2021: 114.924, 2022: 120.472, 2023: 129.427,
    2024: 134.807, 2025: 140.188,
}
GDP_EST = {2026: 147.0}

# ---------------- M2 年末官方值（万亿元，央行《金融统计数据报告》） ----------------
# 东财宏观接口只提供 2008-01 以后的月度值，2000-2007 年用年末官方值几何插值补全
M2_EOP = {
    1999: 11.76, 2000: 13.46, 2001: 15.83, 2002: 18.32, 2003: 21.92,
    2004: 25.01, 2005: 29.88, 2006: 34.56, 2007: 40.34, 2008: 47.52,
    2009: 60.62, 2010: 72.58, 2011: 85.16, 2012: 97.42, 2013: 110.65,
    2014: 122.84, 2015: 139.23, 2016: 155.01, 2017: 167.68, 2018: 182.67,
    2019: 198.65, 2020: 218.68, 2021: 238.29, 2022: 266.43, 2023: 292.27,
    2024: 313.50, 2025: 338.10, 2026: 364.11,
}
# 2008 年以前可得的零散官方月度值（央行公告），优先于插值
M2_OFF_EARLY = {
    "2005-06": 27.59, "2007-10": 39.42,
}

# ---------------- 模型锚点 ----------------
# 顶线锚点：三轮流动性牛市顶（月份, 指数）
TOP_ANCHORS = [("2007-10", 6124.04), ("2015-06", 5178.19), ("2026-05", 4170.0)]
# 底线锚点：五轮历史大底（月份, 指数）
BOT_ANCHORS = [("2008-10", 1664.93), ("2013-06", 1849.65), ("2016-01", 2638.30),
               ("2019-01", 2440.91), ("2024-09", 2689.70)]


KLINE_API = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"
QUOTE_API = "https://qt.gtimg.cn/q=sh000001"


def http_json(url, referer="https://gu.qq.com/"):
    """带 UA 与 Referer 的取数。腾讯接口缺 Referer 会被 WAF 拦成 501。"""
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Referer": referer,
                      "Accept": "*/*", "Connection": "close"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_sse_day_rows(n=320):
    """腾讯上证日线：最近 n 个交易日，升序。

    每项：{"d": 日期, "c": 收盘, "h": 最高, "l": 最低}

    说明：2026-12 起腾讯旧接口 appstock/app/fqkline/get 已被 WAF 封禁（恒返 501），
    改用同一家的 appstock/app/kline/kline（不传 fq 参数）。该接口单次最多约 2000 根，
    这里只取最近 320 根（约 15 个月），足以覆盖「当月 + 上月」，不用于长历史。
    """
    j = http_json(f"{KLINE_API}?param=sh000001,day,,,{n}")
    arr = j["data"]["sh000001"].get("day")
    if not arr:
        raise RuntimeError("日线数据为空")
    return [{"d": r[0], "c": float(r[2]), "h": float(r[3]), "l": float(r[4])}
            for r in arr]


def fetch_sse_days(n=12):
    """最近 n 个交易日日期列表（升序，YYYY-MM-DD）。"""
    return [r["d"] for r in fetch_sse_day_rows(n)][-n:]


def fetch_sse_months(start="1999-01-01", end=None):
    """腾讯上证月线：{YYYY-MM: (high, low, close)}

    end 传入「最近已收盘交易日」（见 last_settled_trade_date）。

    旧版接口支持按 end 截止聚合（当月K线只累计到 end 当日）。2026-12 起该接口
    被 WAF 封禁，新接口不支持 end，返回的当月K线恒为「截至此刻」（盘中即盘中价）。
    因此改为两步：
      1. 取月线全量，作为历史月份的来源；
      2. 当月（end 所在月）用日线自行聚合到 end 当日，保证拿到的是真实收盘价，
         而不是盘中价。跨月首日、end 恰好是月末时同样成立。
    """
    if end is None:
        end = last_settled_trade_date()

    j = http_json(f"{KLINE_API}?param=sh000001,month,,,400")
    arr = j["data"]["sh000001"].get("month")
    if not arr:
        raise RuntimeError("月线数据为空")

    out = {}
    for row in arr:
        d = row[0]
        out[d[:7]] = (float(row[3]), float(row[4]), float(row[2]))

    # 用日线重算当月，截断到 end 当日
    month = end[:7]
    days = [r for r in fetch_sse_day_rows(320) if r["d"][:7] == month and r["d"] <= end]
    if not days:
        raise RuntimeError(f"日线中没有 {month} 截至 {end} 的记录")
    out[month] = (max(r["h"] for r in days),
                  min(r["l"] for r in days),
                  days[-1]["c"])
    return out


def verify_last_close(sse, asof):
    """交叉校验：月线「当月」收盘价 必须等于 截止日 当天的日线收盘价。

    当月K线已由日线聚合得出，这里再做一次独立对账：日线里 asof 当天的收盘
    必须存在且与月线一致。数据源偶发异常（缓存滞后、跨月边界）时能立刻发现
    并中止本次生成，宁可晚更新，也不写错数据。
    """
    month = asof[:7]
    if month not in sse:
        raise RuntimeError(f"月线中缺少当月 {month} 数据")
    m_close = sse[month][2]

    rows = fetch_sse_day_rows(320)
    day_close = next((r["c"] for r in rows if r["d"] == asof), None)
    if day_close is None:
        raise RuntimeError(f"日线中找不到截止日 {asof} 的记录")
    if abs(m_close - day_close) > 0.005:
        raise RuntimeError(
            f"当月收盘价不一致：月线 {m_close} / 日线 {day_close}（截止日 {asof}）")
    print(f"      校验通过：{asof} 收盘 {day_close}（月线与日线一致）")


def fetch_m2_official():
    """东财宏观接口（央行口径）：{YYYY-MM: M2余额(万亿元)}"""
    url = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
           "reportName=RPT_ECONOMY_CURRENCY_SUPPLY&columns=ALL"
           "&pageSize=240&sortColumns=REPORT_DATE&sortTypes=-1")
    j = http_json(url, referer="https://data.eastmoney.com/")
    out = {}
    for it in j["result"]["data"]:
        m = it["REPORT_DATE"][:7]
        v = it.get("BASIC_CURRENCY")
        if v is not None:
            out[m] = round(v / 10000.0, 2)
    return out


def gdp_at(y, m):
    gy = GDP_Y.get(y) or GDP_EST.get(y)
    prev = GDP_Y.get(y - 1) or GDP_EST.get(y - 1)
    if gy is None:
        last = max(list(GDP_Y) + list(GDP_EST))
        base = GDP_Y.get(last) or GDP_EST.get(last)
        n = y - last
        gy = base * 1.05 ** n
        prev = base * 1.05 ** (n - 1)
    return prev + (gy - prev) * m / 12.0


def geo(v0, v1, k, n):
    return v0 * (v1 / v0) ** (k / n)


def ols(pts):
    n = len(pts)
    sx = sum(q[0] for q in pts)
    sy = sum(q[1] for q in pts)
    sxx = sum(q[0] ** 2 for q in pts)
    sxy = sum(a * b for a, b in pts)
    k = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    return k, (sy - k * sx) / n


def build_rows(sse, m2off):
    """生成 2000-01 至今的月度行

    未公布月份的 M2 处理：
      1) 前后均有官方值 -> 几何插值
      2) 只有历史官方值   -> 按最近12个月同比增速几何外推（避免 X 冻结导致顶线漂移）
    """
    rows = []
    months = sorted([d for d in sse if d >= "2000-01"])
    last_off = max(m2off)

    def eop_interp(d):
        """用年末官方 M2 做几何插值（2008 年以前的补全方式）"""
        y, m = int(d[:4]), int(d[5:7])
        v0 = M2_EOP.get(y - 1)
        v1 = M2_EOP.get(y)
        if v0 and v1:
            return round(geo(v0, v1, m, 12), 2), "年末插值"
        if v1 and m == 12:
            return round(v1, 2), "年末插值"
        return None, None

    # 最近12个月同比增速（用于外推）
    def yoy_growth():
        ly, lm = int(last_off[:4]), int(last_off[5:7])
        prev_key = f"{ly-1}-{lm:02d}"
        if prev_key in m2off and m2off[prev_key] > 0:
            return m2off[last_off] / m2off[prev_key]
        return 1.08

    grow = yoy_growth()

    for d in months:
        h, l, c = sse[d]
        if d in m2off:
            m2v, tag = m2off[d], "官方"
        elif d in M2_OFF_EARLY:
            m2v, tag = M2_OFF_EARLY[d], "官方"
        else:
            prev_off = max([k for k in m2off if k < d], default=None)
            nxt_off = min([k for k in m2off if k > d], default=None)
            if prev_off and nxt_off:
                p0 = datetime.strptime(prev_off + "-01", "%Y-%m-%d")
                p1 = datetime.strptime(nxt_off + "-01", "%Y-%m-%d")
                cur = datetime.strptime(d + "-01", "%Y-%m-%d")
                w = (cur - p0).days / max((p1 - p0).days, 1)
                m2v = geo(m2off[prev_off], m2off[nxt_off], w * 12, 12)
                tag = "插值"
            elif prev_off:
                # 距最新官方值几个月，按同比增速折算
                ly, lm = int(last_off[:4]), int(last_off[5:7])
                dy = int(d[:4]) - ly
                dm = int(d[5:7]) - lm
                steps = dy * 12 + dm
                m2v = m2off[prev_off] * (grow ** (steps / 12.0))
                tag = "外推"
            else:
                # 早于接口覆盖范围：用年末官方值插值
                m2v, tag = eop_interp(d)
                if m2v is None:
                    continue
        y, m = int(d[:4]), int(d[5:7])
        gdpv = gdp_at(y, m)
        x = m2v / gdpv * 10000
        rows.append({"m": d, "h": round(h, 2), "l": round(l, 2), "c": round(c, 2),
                     "m2": round(m2v, 2), "gdp": round(gdpv, 4),
                     "x": round(x, 2), "t": tag})
    return rows


def main():
    # 数据截止日 = 最近一个确定已收盘的交易日。
    # 用它在源头上保证：无论云端几点运行（含调度延迟到凌晨/周末），
    # 拿到的都是真实收盘价，而不是盘中价，也不会出现「整日漏更」。
    asof = last_settled_trade_date()
    print(f"[0/4] 数据截止日（最近已收盘交易日）：{asof}")

    print("[1/4] 拉取上证月线 ...")
    sse = fetch_sse_months(start="1999-01-01", end=asof)
    print(f"      {len(sse)} 个月，最新 {max(sse)}")
    if max(sse) > asof[:7]:
        print(f"      警告：月线包含超出截止日的月份 {max(sse)}")

    # 交叉校验：月线当月收盘价应等于截止日当天的日线收盘价。
    # 数据源偶发异常（缓存滞后/盘中值混入）时，这里能立刻发现并中止，
    # 避免把错误价格写进线上页面。
    try:
        verify_last_close(sse, asof)
    except Exception as e:
        print(f"      页面数据校验未通过：{e}")
        raise SystemExit(2)

    print("[2/4] 拉取官方 M2 ...")
    m2off = fetch_m2_official()
    print(f"      {len(m2off)} 个月官方值，最新 {max(m2off)} = {m2off[max(m2off)]} 万亿")

    print("[3/4] 计算模型 ...")
    rows = build_rows(sse, m2off)
    xmap = {r["m"]: r["x"] for r in rows}

    top_pts = [(xmap[m], p) for m, p in TOP_ANCHORS if m in xmap]
    bot_pts = [(xmap[m], p) for m, p in BOT_ANCHORS if m in xmap]
    Kt, Bt = ols(top_pts)
    Kb, Bb = ols(bot_pts)

    for r in rows:
        top = Kt * r["x"] + Bt
        bot = Kb * r["x"] + Bb
        r["top"] = round(top, 1)
        r["bot"] = round(bot, 1)
        r["pos"] = round((r["c"] - bot) / (top - bot), 4) if top > bot else None
        r["posH"] = round((r["h"] - bot) / (top - bot), 4) if top > bot else None
        r["posL"] = round((r["l"] - bot) / (top - bot), 4) if top > bot else None

    last = rows[-1]
    pos = last["pos"]
    if pos >= 0.9:
        zone = "贴顶 · 顶部区"
    elif pos >= 0.7:
        zone = "上部区"
    elif pos >= 0.3:
        zone = "中部区"
    elif pos >= 0.15:
        zone = "下部区"
    else:
        zone = "贴底 · 底部区"

    prev = rows[-2] if len(rows) > 1 else None
    trend = ""
    if prev and prev["pos"] is not None:
        dp = pos - prev["pos"]
        if dp > 0.05:
            trend = "较上月上行"
        elif dp < -0.05:
            trend = "较上月下行"
        else:
            trend = "较上月基本持平"

    incomplete = (last["m"] == now_bj().strftime("%Y-%m"))

    data = {
        "generated": now_bj().strftime("%Y-%m-%d %H:%M"),
        "asOf": asof,
        "incomplete": incomplete,
        "params": {"Kt": round(Kt, 6), "Bt": round(Bt, 4),
                   "Kb": round(Kb, 6), "Bb": round(Bb, 4)},
        "state": {"month": last["m"], "close": last["c"], "high": last["h"],
                  "low": last["l"], "x": last["x"], "top": last["top"],
                  "bot": last["bot"], "pos": pos, "zone": zone, "trend": trend,
                  "tag": last["t"] + ("· 未完月" if incomplete else "")},
        "anchors": {"top": TOP_ANCHORS, "bot": BOT_ANCHORS},
        "rows": rows,
        "gdpNote": "GDP 2026 为估算值（147.0 万亿），国家统计局初步核算值公布后更新",
    }

    (HERE / "data.json").write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    print("[4/4] 生成本月结论 ...")
    print(f"      {last['m']} 收盘 {last['c']:.0f} | 顶线 {last['top']:.0f} | "
          f"底线 {last['bot']:.0f} | 位置 {pos*100:.0f}%（{zone}）")

    html = (HERE / "template.html").read_text(encoding="utf-8")
    html = html.replace("/*__DATA__*/null", json.dumps(data, ensure_ascii=False,
                                                       separators=(",", ":")))
    (HERE / "index.html").write_text(html, encoding="utf-8")
    print(f"      已生成 index.html ({len(html)/1024:.1f} KB)")


if __name__ == "__main__":
    main()
