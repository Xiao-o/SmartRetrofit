"""把一条事件的 detail 压成"表格里一眼能看完"的一句话。

detail 是给人读的完整判定文字，写给手机推送、CSV、双击详情用，
塞进表格一列必然被截断。表格里通道、规则名、目标、置信度、级别都有独立列，
所以这里只保留那些列看不到的信息：画面位置、动作、车牌/车速、AI 读出来的行为。
"""
from __future__ import annotations

import re

AI_TAG = "【AI 理解】"


def short_desc(ev: dict) -> str:
    ai = str(ev.get("ai_desc") or "").strip()
    if ai:
        return ai

    full = str(ev.get("detail") or "")
    if AI_TAG in full:
        _, tail = full.split(AI_TAG, 1)
        return tail.split("；")[0].strip()
    if full.startswith("AI 视频理解判定"):
        return full.replace("AI 视频理解判定：", "", 1)

    parts = []
    m = re.search(r"位置 ([^，]+)", full)
    if m:
        parts.append(m.group(1).strip())
    m = re.search(r"（置信度 [\d.]+%）([^，]*)", full)
    if m and m.group(1).strip():
        parts.append(m.group(1).strip())
    if ev.get("plate"):
        parts.append(f"车牌 {ev['plate']}")
    if ev.get("speed"):
        try:
            parts.append(f"{float(ev['speed']):.0f} km/h")
        except (TypeError, ValueError):
            pass
    m = re.search(r"检出 (\d+) 个目标", full)
    if m:
        parts.append(f"检出 {m.group(1)} 个目标")
    if parts:
        return " · ".join(parts)
    return full
