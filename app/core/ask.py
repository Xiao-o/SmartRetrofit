"""问答助手：直接问"刚才发生了什么、过去几个人"，不用翻日志。

三层结构，缺一层也能用
----------------------
1. **通行台账**（counting.py 写入 traffic 表）——回答"几个"的唯一可靠来源；
2. **统计汇总**（本文件 collect/render）——纯 SQL + 模板中文，零资源、秒回；
3. **大模型润色**（复用已有 llama-server 纯文本对话）——把干巴巴的统计说成人话。
   模型没启动、显卡被占、正在看画面时，第 2 层照样给出准确数字，不会"问不出话"。

为什么强调"数字只能来自台账"
----------------------------
大模型最擅长编数字。这里把统计结果当成唯一事实源，提示词里明确禁止估算，
界面同时把"数据依据"折叠展示出来，对不上就能立刻发现。
"""
from __future__ import annotations

import re
import threading
import time
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from ..config import CLASS_ZH

#: 类别中文名与量词（"12 人 / 5 辆轿车 / 3 只猫"）
_UNIT = {"person": "人", "car": "辆", "truck": "辆", "bus": "辆",
         "motorcycle": "辆", "bicycle": "辆", "dog": "只", "cat": "只"}
_ZH = {"person": "人员", "car": "轿车", "truck": "卡车", "bus": "公交车",
       "motorcycle": "摩托车", "bicycle": "自行车", "dog": "狗", "cat": "猫",
       "VEH": "车辆"}


def cls_zh(cls: str) -> str:
    return _ZH.get(cls) or CLASS_ZH.get(cls) or cls


def fmt_count(cls: str, n: int) -> str:
    """12 人 / 5 辆轿车 / 3 只猫。"""
    unit = _UNIT.get(cls, "个")
    zh = cls_zh(cls)
    if cls == "person":
        return f"{int(n)} 人"
    if unit == "辆":
        return f"{int(n)} 辆{zh}"
    return f"{int(n)} {unit}{zh}"


# ------------------------------------------------------------------ 时间窗

def _midnight(ts: float, back_days: int = 0) -> float:
    lt = time.localtime(ts)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)) \
        - back_days * 86400


def parse_window(q: str, now: Optional[float] = None) -> Tuple[float, float, str]:
    """问题 → (开始, 结束, 中文说明)。默认"过去 1 小时"。"""
    now = now or time.time()
    q = q or ""
    mid = _midnight(now)
    if "昨天" in q or "昨日" in q:
        return mid - 86400, mid, "昨天"
    if "今天" in q or "今日" in q or "当天" in q:
        return mid, now, "今天"
    if "过去一周" in q or "最近一周" in q or "7天" in q or "七天" in q:
        return now - 7 * 86400, now, "过去 7 天"
    if "本周" in q or "这周" in q or "这个星期" in q or "一周" in q:
        wd = time.localtime(now).tm_wday
        return mid - wd * 86400, now, "本周"
    m = re.search(r"(\d+)\s*(分钟|分|小时|钟头|h|min)", q)
    if m:
        n = max(1, int(m.group(1)))
        mins = n if m.group(2) in ("分钟", "分", "min") else n * 60
        mins = max(1, min(mins, 60 * 24 * 7))
        text = f"过去 {mins} 分钟" if mins < 60 else f"过去 {mins // 60} 小时"
        return now - mins * 60, now, text
    if "半小时" in q or "半个小时" in q:
        return now - 1800, now, "过去半小时"
    if "刚才" in q or "刚刚" in q or "刚才那" in q or "这会儿" in q:
        return now - 900, now, "刚才（近 15 分钟）"
    if "现在" in q or "当前" in q or "眼下" in q or "此刻" in q:
        return now - 900, now, "当前（近 15 分钟）"
    return now - 3600, now, "过去 1 小时"


# ------------------------------------------------------------------ 类别

_CLS_WORDS = (
    (("自行车", "单车"), ("bicycle",)),
    (("电动车", "电瓶车"), ("motorcycle", "bicycle")),
    (("摩托车", "摩托"), ("motorcycle",)),
    (("公交车", "公交", "大巴", "客车"), ("bus",)),
    (("货车", "卡车", "大货"), ("truck",)),
    (("轿车", "小汽车", "小轿车", "私家车", "汽车"), ("car",)),
    (("车", "辆"), ("car", "truck", "bus", "motorcycle", "bicycle")),
    (("狗",), ("dog",)),
    (("猫",), ("cat",)),
    (("人", "行人", "人员"), ("person",)),
)


_VEH = ("car", "truck", "bus", "motorcycle", "bicycle")


def parse_class(q: str) -> Tuple[Tuple[str, ...], str]:
    """问题里提到哪一类就只统计哪一类；没提就全部。"""
    for words, classes in _CLS_WORDS:
        if any(w in (q or "") for w in words):
            if tuple(classes) == _VEH:
                return classes, "车辆"
            return classes, "、".join(cls_zh(c) for c in classes)
    return tuple(), "全部目标"


def match_device(device_list: List[dict], q: str) -> Optional[dict]:
    """问题里直接点了点位名（"门口"、"停车场"）就只算这一路。"""
    for d in device_list or []:
        name = str(d.get("name") or "").strip()
        if name and name in (q or ""):
            return d
    return None


# ------------------------------------------------------------------ 汇总

def collect(engine, q: str, now: Optional[float] = None) -> Dict[str, Any]:
    """把问题翻译成一次 SQL 统计。返回可直接渲染、也可喂给大模型的事实包。"""
    now = now or time.time()
    store = engine.store
    t0, t1, win_text = parse_window(q, now)
    classes, cls_text = parse_class(q)
    dev = match_device(getattr(engine, "devices", []) or [], q)
    dev_id = int(dev["id"]) if dev else 0
    allow = set(classes) if classes else None

    # 1) 通行台账
    rows = store.traffic(t0, t1, dev_id)
    if allow:
        rows = [r for r in rows if r["cls"] in allow]
    by_cls: Dict[str, int] = {}
    by_dev: Dict[str, Counter] = {}
    for r in rows:
        n = int(r["n"] or 0)
        if n <= 0:
            continue
        by_cls[r["cls"]] = by_cls.get(r["cls"], 0) + n
        by_dev.setdefault(r["dev_name"] or "未命名", Counter())[r["cls"]] += n
    # 方向（进/出），v1.8 起台账分方向记录
    by_dir: Dict[str, Dict[str, int]] = {}
    try:
        by_dir = store.traffic_dir(t0, t1, dev_id)
        if allow:
            by_dir = {k: v for k, v in by_dir.items() if k in allow}
    except Exception:
        by_dir = {}

    # 2) 报警事件（规则命中 + AI 判定）
    evs = store.events(limit=400, since=t0, device_id=dev_id)
    evs = [e for e in evs if float(e.get("ts") or 0) < t1]
    if allow:
        evs = [e for e in evs if (e.get("obj_class") or "") in allow]
    sev_c = Counter(str(e.get("severity") or "") for e in evs)
    rules = Counter(str(e.get("rule_name") or "") for e in evs)
    plates: List[str] = []
    for e in evs:
        p = str(e.get("plate") or "").strip()
        if p and p not in plates:
            plates.append(p)
    speeds = [float(e.get("speed") or 0) for e in evs if float(e.get("speed") or 0) > 0]

    # 3) 此刻画面（用跟踪器的"已锁定在场目标数"，去重，不再用裸检测框数）
    #    裸框数是"4 个人显示成 6 个"的根因：同目标跨帧重复 + NMS 漏检 + 抖动
    #    都会让 get_dets() 里同一人出现多框。锁定轨迹才是真实在场目标。
    live: Counter = Counter()
    try:
        counter = getattr(engine, "counter", None)
        if counter is not None:
            raw = counter.live(dev_id if dev_id else 0)
            for c, n in (raw or {}).items():
                if allow is None or c in allow:
                    live[c] += n
    except Exception:
        live = Counter()
    # 兜底：跟踪器不可用时退回裸框数（但尽量不误导）
    if not live:
        try:
            for did, st in (getattr(engine, "streams", {}) or {}).items():
                if dev_id and did != dev_id:
                    continue
                for d in (st.get_dets() or []):
                    c = str(getattr(d, "cls_name", "") or "")
                    if c and (allow is None or c in allow):
                        live[c] += 1
        except Exception:
            pass

    earliest = store.traffic_since(t0)
    return {
        "q": q, "t0": t0, "t1": t1, "win_text": win_text,
        "cls_text": cls_text, "classes": list(classes),
        "device": dev.get("name") if dev else "",
        "traffic": by_cls, "by_dev": {k: dict(v) for k, v in by_dev.items()},
        "by_dir": by_dir,
        "live": dict(live), "events": evs[:8], "event_total": len(evs),
        "severity": {"critical": sev_c.get("critical", 0),
                     "warning": sev_c.get("warning", 0),
                     "info": sev_c.get("info", 0)},
        "top_rules": rules.most_common(3),
        "plates": plates[:8], "max_speed": max(speeds) if speeds else 0.0,
        "earliest": earliest,
        "live_focus": any(w in (q or "") for w in ("现在", "当前", "此刻", "眼下", "目前")),
        # 台账里这个时段一条记录都没有 → 说明计数没跑起来，而不是"真的没人"
        "count_missing": not rows,
    }


def _short_ev(e: dict) -> str:
    """一条事件的极简描述：16:02 门口 · 人员徘徊。"""
    ts = str(e.get("ts_text") or "")
    hhmm = ts[11:16] if len(ts) >= 16 else ts
    who = str(e.get("device_name") or "")
    what = str(e.get("rule_name") or "")
    if what == "AI 值班员":
        det = str(e.get("detail") or "")
        m = re.search(r"AI 视频理解判定：([^；]*)", det)
        what = "AI：" + (m.group(1) if m else "画面异常")
    elif str(e.get("obj_label") or ""):
        what = f"{what}（{e.get('obj_label')}）"
    plate = str(e.get("plate") or "")
    if plate:
        what += f" {plate}"
    sp = float(e.get("speed") or 0)
    if sp > 0:
        what += f" {sp:.0f}km/h"
    return f"{hhmm} {who} · {what}"


def render(f: Dict[str, Any]) -> str:
    """把事实包渲染成中文回答（第一句是结论，后面是明细）。"""
    win = f["win_text"]
    traffic = f["traffic"]
    total_obj = sum(traffic.values())
    sev = f["severity"]
    ev_total = f["event_total"]

    # ---- 结论句 ----
    if f.get("live_focus"):
        # 问"现在"就以画面实时框数为结论，别拿十五分钟的统计糊弄人
        if f["live"]:
            lead = ("此刻画面里 " + "、".join(fmt_count(c, n) for c, n in
                                             sorted(f["live"].items(), key=lambda kv: -kv[1]))
                    + ("。" if f["device"] else "（全部点位，已去重）。"))
        else:
            lead = "此刻画面里没有检测到目标。"
    elif ev_total:
        worst = "紧急" if sev["critical"] else ("重要" if sev["warning"] else "一般")
        lead = f"{win}共 {ev_total} 条报警（最高级别：{worst}）"
        if traffic:
            lead += "；通行 " + "、".join(fmt_count(c, n) for c, n in
                                         sorted(traffic.items(), key=lambda kv: -kv[1]))
        lead += "。"
    elif traffic:
        lead = (f"{win}没有报警；通行 " +
                "、".join(fmt_count(c, n) for c, n in
                         sorted(traffic.items(), key=lambda kv: -kv[1])) + "。")
    elif f["count_missing"]:
        lead = (f"{win}没有报警。通行计数在这个时段还没有记录"
                f"（计数随本版本开始累计，历史时段查不到）——"
                f"如果要看人数/车数，等计数跑起来再问一次。")
    else:
        lead = f"{win}没有报警，也没有检测到目标通行。"

    lines = [lead]

    # ---- 通行明细 ----
    if traffic:
        cnt = "、".join(fmt_count(c, n) for c, n in
                       sorted(traffic.items(), key=lambda kv: -kv[1]))
        extra = "" if f["device"] else "（同一点位同一目标只计 1 次）"
        lines.append(f"· 通行：共 {total_obj} 个目标——{cnt}{extra}")
        # 方向明细：进/出（有方向数据才显示）
        bd = f.get("by_dir") or {}
        if bd:
            dp = []
            for c, dd in sorted(bd.items(), key=lambda kv: -(sum(kv[1].values()))):
                inc = dd.get("in", 0); outc = dd.get("out", 0)
                if inc or outc:
                    dp.append(f"{cls_zh(c)} 进 {inc} / 出 {outc}")
            if dp:
                lines.append("· 方向：" + "；".join(dp))
        if len(f["by_dev"]) > 1:
            parts = []
            for name, c in sorted(f["by_dev"].items(),
                                  key=lambda kv: -sum(kv[1].values()))[:5]:
                parts.append(f"{name} " + "/".join(fmt_count(k, v) for k, v in
                                                  sorted(c.items(), key=lambda kv: -kv[1])))
            lines.append("· 分点位：" + "；".join(parts))

    # ---- 报警明细 ----
    if ev_total:
        lines.append(f"· 级别：紧急 {sev['critical']} / 重要 {sev['warning']} / 一般 {sev['info']}")
        if f["top_rules"]:
            lines.append("· 主要触发：" + "、".join(f"{k}×{v}" for k, v in f["top_rules"]))
        for e in f["events"][:4]:
            lines.append("· " + _short_ev(e))
        if f["plates"]:
            lines.append("· 车牌：" + "、".join(f["plates"]))
        if f["max_speed"]:
            lines.append(f"· 最高车速：{f['max_speed']:.0f} km/h")

    # ---- 此刻画面（问"现在"时已经写进结论句，不重复） ----
    if f["live"] and not f.get("live_focus"):
        lines.append("· 此刻画面：" + "、".join(fmt_count(c, n) for c, n in
                                              sorted(f["live"].items(), key=lambda kv: -kv[1]))
                     + "（已锁定目标，去重后）")

    if f["device"]:
        lines.insert(1, f"· 统计范围：仅「{f['device']}」这一路")
    return "\n".join(lines)


def facts_text(f: Dict[str, Any]) -> str:
    """给大模型的事实清单：只给数字，不给结论，避免模型照抄模板。"""
    out = [f"时段：{f['win_text']}（{time.strftime('%H:%M', time.localtime(f['t0']))}"
           f"–{time.strftime('%H:%M', time.localtime(f['t1']))}）",
           f"统计范围：{f['device'] or '全部点位'}；类别：{f['cls_text']}"]
    if f["traffic"]:
        out.append("通行数（同一目标只计一次）：" +
                   "；".join(f"{cls_zh(c)} {n}" for c, n in f["traffic"].items()))
        if len(f["by_dev"]) > 1:
            out.append("分点位：" + "；".join(
                f"{name}：" + "、".join(f"{cls_zh(c)} {v}" for c, v in c.items())
                for name, c in list(f["by_dev"].items())[:5]))
    else:
        out.append("通行数：该时段无计数记录" +
                   ("（计数功能刚启用，历史不存在）" if f["count_missing"] else ""))
    out.append(f"报警事件：{f['event_total']} 条（紧急 {f['severity']['critical']}，"
               f"重要 {f['severity']['warning']}，一般 {f['severity']['info']}）")
    if f["top_rules"]:
        out.append("触发原因：" + "、".join(f"{k} {v} 次" for k, v in f["top_rules"]))
    for e in f["events"][:5]:
        out.append("事件：" + _short_ev(e))
    if f["plates"]:
        out.append("车牌：" + "、".join(f["plates"]))
    if f["max_speed"]:
        out.append(f"最高车速：{f['max_speed']:.0f} km/h")
    if f["live"]:
        out.append("当前画面实时框数（未去重）：" +
                   "；".join(f"{cls_zh(c)} {n}" for c, n in f["live"].items()))
    return "\n".join(out)


SYS_PROMPT = """你是监控值守台的问答助手，正在回答值班人员的问题。

规则（必须遵守）：
1. 只能用「统计数据」里出现的数字和事实，禁止估算、禁止推测、禁止编造时间/车牌/身份。
2. 用户问"几个/几辆"时，直接给统计里的数字，并用"人/辆"作单位。
3. 数据里没有的内容，就回答"这个时段没有相关记录"，不要补充其它信息。
4. 回答 3 句话以内，中文，先说结论再说依据；不要用 markdown、不要列大段清单。
5. 通行数是"去重后的目标数"，不是精确客流；如果用户问得很细可以说"按画面目标去重统计"。"""


class AskBrain:
    """问答入口：统计先行，模型润色；模型不可用就只给统计。"""

    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.Lock()
        self.last: Dict[str, Any] = {}

    # -- 大模型（复用 AI 值班员的 llama-server，不额外占显存） --
    def _brain(self):
        eng = self.engine
        try:
            if getattr(eng, "ai", None) is not None:
                return eng.ai.brain
        except Exception:
            pass
        srv = getattr(eng, "vlm_server", None)
        if srv is not None:
            try:
                from .vlm import VlmBrain
                return VlmBrain(srv)
            except Exception:
                return None
        return None

    def answer(self, q: str, use_llm: bool = True) -> Dict[str, Any]:
        q = (q or "").strip()
        t0 = time.time()
        if not q:
            return {"ok": False, "q": q, "answer": "请输入问题。", "err": "空问题",
                    "facts": {}, "used_llm": False, "ms": 0}
        facts = collect(self.engine, q)
        base = render(facts)
        res = {"ok": True, "q": q, "answer": base, "base": base,
               "facts": facts, "used_llm": False, "err": "", "ms": 0}
        acfg = (self.engine.cfg.get("ask") or {})
        if use_llm and acfg.get("llm", True):
            brain = self._brain()
            ok_ready = bool(getattr(getattr(self.engine, "vlm_server", None), "state", "") == "ready")
            if brain is None or not ok_ready:
                res["err"] = "AI 大脑未启动，以下为统计直答"
            else:
                with self._lock:
                    r = brain.chat_text(
                        SYS_PROMPT,
                        "统计数据：\n" + facts_text(facts) + "\n\n值班员的问题：" + q,
                        max_tokens=int(acfg.get("max_tokens") or 200),
                        timeout=float(acfg.get("timeout") or 90))
                if r.get("ok") and len(str(r.get("text") or "").strip()) >= 4:
                    res["answer"] = str(r["text"]).strip()
                    res["used_llm"] = True
                    res["err"] = ""
                else:
                    res["err"] = f"AI 未回答（{r.get('err') or '空回复'}），以下为统计直答"
        res["ms"] = int((time.time() - t0) * 1000)
        self.last = res
        return res
