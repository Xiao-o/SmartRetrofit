"""网页端（浏览器工作台）：静态资源服务 + 网页专用 REST 接口。

设计意图
--------
桌面端是 PySide6 写的，现场有一半人希望在浏览器里操作（值班室另一台机器、
平板、领导临时看一眼）。本模块把桌面端的八个页面完整搬到浏览器里：
实时监控 / AI 值班员 / 智能问答 / 设备管理 / 规则策略 / 事件中心 / 触发日志 / 系统设置。

前端是纯静态三件套（index.html + app.css + app.js，无框架、无 CDN），
由内置的 ApiServer 直接吐出去，所以离线环境、内网环境都能用；
所有数据接口都是 JSON，复用 httpapi.py 已有的 /api/* 能力，本文件只补
桌面端"能改"的那部分（设备增删改、规则启停、配置读写、AI 启停、运行日志）。

约定：`route()` 返回 (code, body_bytes, content_type)；返回 None 表示
"这条请求不归我管"，交回 httpapi.py 继续走原有分支。
"""
from __future__ import annotations

import json
import mimetypes
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional, Tuple

from ..config import (APP_NAME, APP_VER, CLASS_ZH, COCO_NAMES, SEVERITY,
                      load_config, save_config)

#: 运行日志环形缓冲（桌面端日志只到界面，网页端要能翻）
_LOGS: "deque[dict]" = deque(maxlen=400)
_LOG_LOCK = threading.Lock()
_LOG_HOOKED = False

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".map": "application/json",
}


# ------------------------------------------------------------------ 静态资源
def web_dir() -> Path:
    """找前端目录：源码运行 / PyInstaller 打包 / 程序目录旁都能命中。"""
    here = Path(__file__).resolve()
    cands = [
        here.parent.parent / "web",               # app/core/../web  = app/web
        here.parent / "web",
    ]
    try:
        from ..config import app_dir, res_dir
        cands += [res_dir() / "app" / "web", app_dir() / "app" / "web",
                  res_dir() / "web", app_dir() / "web"]
    except Exception:
        pass
    for c in cands:
        if (c / "index.html").exists():
            return c
    return cands[0]


def static_file(rel: str) -> Optional[Tuple[int, bytes, str]]:
    """读取 app/web 下的静态文件（已做路径穿越防护）。"""
    rel = (rel or "").split("?")[0].lstrip("/")
    if rel in ("", "web", "web/"):
        rel = "index.html"
    if rel.startswith("web/"):
        rel = rel[4:]
    base = web_dir()
    p = (base / rel).resolve()
    try:
        if base.resolve() not in p.parents and p != base.resolve():
            return None
        if not p.is_file():
            return None
    except Exception:
        return None
    ctype = _MIME.get(p.suffix.lower())
    if ctype is None:
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    try:
        data = p.read_bytes()
    except Exception:
        return None
    # HTML/CSS/JS 不缓存，改了立刻生效；图片等可以缓存
    return 200, data, ctype


# ------------------------------------------------------------------ 日志缓冲
def hook_logs(engine) -> None:
    """把引擎的日志回调包一层，网页端就能看到与桌面一致的运行日志。"""
    global _LOG_HOOKED
    if _LOG_HOOKED:
        return
    orig = getattr(engine, "on_log", None)

    def _spy(msg, level="info"):
        try:
            with _LOG_LOCK:
                _LOGS.append({"ts": time.strftime("%H:%M:%S"),
                              "level": level, "msg": str(msg)})
        except Exception:
            pass
        if callable(orig):
            try:
                orig(msg, level)
            except Exception:
                pass

    try:
        engine.on_log = _spy
        _LOG_HOOKED = True
    except Exception:
        pass


def _logs(limit: int = 200) -> list:
    with _LOG_LOCK:
        items = list(_LOGS)
    return items[-max(1, min(400, limit)):]


# ------------------------------------------------------------------ 工具
def _j(obj, code: int = 200):
    return code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"), \
        "application/json; charset=utf-8"


def _err(msg: str, code: int = 400):
    return _j({"ok": False, "error": msg}, code)


def _dev_public(d: dict) -> dict:
    """设备信息给网页：不回传摄像头密码。"""
    if not d:
        return {}
    return {k: v for k, v in d.items() if k not in ("password",)}


def _sev_list() -> list:
    return [{"key": k, "text": v[0], "color": v[1]} for k, v in SEVERITY.items()]


def _classes() -> list:
    out = []
    for n in COCO_NAMES:
        out.append({"key": n, "zh": CLASS_ZH.get(n, n)})
    return out


def _cfg_public(cfg: dict) -> dict:
    """脱敏配置：去掉密码类字段，只保留网页端要展示/修改的部分。"""
    import copy
    c = copy.deepcopy(cfg or {})
    for k in ("mqtt",):
        if isinstance(c.get(k), dict):
            c[k].pop("password", None)
            c[k].pop("username", None)
    return c


#: 网页端允许修改的配置项白名单（点分路径）。其余一律只读，
#: 免得浏览器里一次误操作把摄像头密码、模型路径改坏。
_WRITABLE = {
    "detect": {"conf", "iou", "max_fps", "threads", "tiling", "pole_filter",
               "smooth", "device", "enabled_classes", "model", "imgsz"},
    "alarm": {"sound", "sound_repeat", "visual", "fullscreen_flash", "webhook"},
    "video": {"record_on_alarm", "record_seconds", "pre_seconds", "transport", "buffer"},
    "storage": {"keep_days", "max_snapshots"},
    "ask": {"enabled", "llm", "dir_axis"},
    "vlm": {"interval", "cooldown"},
    "ui": {"theme", "accent"},
}


def _apply_cfg_patch(engine, patch: dict) -> tuple:
    """按白名单把网页提交的改动合并进配置并生效。返回 (ok, 说明)。"""
    if not isinstance(patch, dict):
        return False, "参数格式不对"
    cfg = load_config()
    changed = []
    for sec, vals in patch.items():
        if sec not in _WRITABLE or not isinstance(vals, dict):
            continue
        if not isinstance(cfg.get(sec), dict):
            cfg[sec] = {}
        for k, v in vals.items():
            if k not in _WRITABLE[sec]:
                continue
            try:
                old = cfg[sec].get(k)
                if isinstance(old, bool):
                    v = bool(v)
                elif isinstance(old, int):
                    v = int(v)
                elif isinstance(old, float):
                    v = float(v)
            except Exception:
                return False, f"{sec}.{k} 的值不合法"
            if cfg[sec].get(k) != v:
                cfg[sec][k] = v
                changed.append(f"{sec}.{k}")
    if not changed:
        return True, "没有变化"
    try:
        save_config(cfg)
    except Exception as e:
        return False, f"保存失败：{e}"
    try:
        engine.apply_config(cfg)
    except Exception as e:
        return False, f"已保存但生效失败：{e}"
    return True, "、".join(changed)


# ------------------------------------------------------------------ 路由
def route(engine, method: str, path: str, qs: dict, body: dict):
    """网页端专用路由。返回 None 表示交回 httpapi 原有分支。"""
    if path == "/web" or path.startswith("/web/"):
        return static_file(path)
    # 根路径直接就是工作台：现场让人记 http://ip:8808 就够了，不用记 /web
    if path in ("/", "/index.htm"):
        return static_file("index.html")

    # -------------------------------------------------- 一次性拿全量首屏数据
    if path == "/api/web/bootstrap":
        cfg = load_config()
        devs = engine.store.devices()
        streams = []
        for d in devs:
            st = engine.streams.get(d["id"])
            streams.append({
                "id": d["id"], "name": d.get("name") or f"通道{d['id']}",
                "status": (st.status if st else "stopped"),
                "fps": round(st.fps, 1) if st else 0.0,
                "error": getattr(st, "error", "") if st else "",
                "alarm_classes": engine.alarm_classes_of(d),
                "enabled": int(d.get("enabled") or 0),
            })
        status = engine.status()
        # 桌面端状态栏会显示"跑在哪台机器上、用的是哪个后端"，网页端照抄一份
        try:
            from .archinfo import summary as _arch_summary
            status["platform"] = _arch_summary()
        except Exception:
            status["platform"] = ""
        return _j({
            "ok": True,
            "app": APP_NAME, "ver": APP_VER,
            "now": time.strftime("%Y-%m-%d %H:%M:%S"),
            "status": status,
            "devices": [_dev_public(d) for d in devs],
            "streams": streams,
            "rules": engine.store.rules(),
            "events": _events_brief(engine, 30),
            "stats": engine.store.stats_today(),
            "config": _cfg_public(cfg),
            "severity": _sev_list(),
            "classes": _classes(),
            "ai": _ai_state(engine),
        })

    # -------------------------------------------------- 运行日志
    if path == "/api/web/logs":
        try:
            n = int((qs.get("limit") or ["200"])[0])
        except Exception:
            n = 200
        return _j({"items": _logs(n)})

    # -------------------------------------------------- 设备
    if path == "/api/web/devices" and method == "POST":
        return _save_device(engine, body)

    if path.startswith("/api/web/devices/"):
        m = path[len("/api/web/devices/"):].strip("/").split("/")
        try:
            did = int(m[0])
        except Exception:
            return _err("设备编号不对")
        act = m[1] if len(m) > 1 else ""
        if act == "delete" and method == "POST":
            if not engine.store.device(did):
                return _err("设备不存在", 404)
            engine.store.delete_device(did)
            engine.reload_devices()
            return _j({"ok": True, "msg": f"已删除通道 {did}"})
        if act == "toggle" and method == "POST":
            d = engine.store.device(did)
            if not d:
                return _err("设备不存在", 404)
            v = 1 - int(d.get("enabled") or 0)
            engine.store.update_device(did, {"enabled": v})
            engine.reload_devices()
            return _j({"ok": True, "enabled": v})
        return None

    # -------------------------------------------------- 规则启停
    if path.startswith("/api/web/rules/") and method == "POST":
        m = path[len("/api/web/rules/"):].strip("/").split("/")
        try:
            rid = int(m[0])
        except Exception:
            return _err("规则编号不对")
        if len(m) > 1 and m[1] == "toggle":
            rs = [r for r in engine.store.rules() if r["id"] == rid]
            if not rs:
                return _err("规则不存在", 404)
            v = 1 - int(rs[0].get("enabled") or 0)
            engine.store.update_rule(rid, {"enabled": v})
            engine.reload_rules()
            return _j({"ok": True, "enabled": v})
        return None

    # -------------------------------------------------- 配置读写
    if path == "/api/web/config":
        if method == "GET":
            return _j({"ok": True, "config": _cfg_public(load_config())})
        if method == "POST":
            ok, msg = _apply_cfg_patch(engine, body.get("patch") or body)
            return _j({"ok": ok, "msg": msg, "config": _cfg_public(load_config())},
                      200 if ok else 400)

    # -------------------------------------------------- AI 值班员
    if path == "/api/web/ai":
        return _j(_ai_state(engine))
    if path == "/api/web/ai/start" and method == "POST":
        ok = engine.start_ai()
        return _j({"ok": bool(ok), "ai": _ai_state(engine),
                   "msg": "AI 已启动" if ok else "启动失败，见运行日志"})
    if path == "/api/web/ai/stop" and method == "POST":
        engine.stop_ai()
        return _j({"ok": True, "ai": _ai_state(engine), "msg": "AI 已停止"})

    # -------------------------------------------------- 事件补充分页（简单游标）
    if path == "/api/web/events":
        try:
            limit = int((qs.get("limit") or ["50"])[0])
        except Exception:
            limit = 50
        sev = (qs.get("severity") or [""])[0]
        kw = (qs.get("q") or [""])[0]
        items = engine.store.events(limit=limit, severity=sev, keyword=kw,
                                    only_unack=(qs.get("unack") or ["0"])[0] in ("1", "true"))
        return _j({"items": _events_full(engine, items), "count": len(items)})

    # -------------------------------------------------- 单条事件详情
    if path.startswith("/api/web/event/"):
        try:
            eid = int(path[len("/api/web/event/"):].strip("/"))
        except Exception:
            return _err("事件编号不对")
        ev = engine.store.event(eid)
        if not ev:
            return _err("事件不存在", 404)
        full = _events_full(engine, [ev])[0]
        full["report"] = (ev.get("detail") or "")
        return _j({"ok": True, "event": full})

    # -------------------------------------------------- 首页横幅信息
    if path == "/api/web/ticker":
        st = engine.status()
        return _j({"ok": True, "status": st, "stats": engine.store.stats_today(),
                   "streams": _streams_brief(engine)})

    return None


# ------------------------------------------------------------------ 组装
def _streams_brief(engine) -> list:
    out = []
    for d in engine.store.devices():
        st = engine.streams.get(d["id"])
        out.append({"id": d["id"], "name": d.get("name") or f"通道{d['id']}",
                    "status": st.status if st else "stopped",
                    "fps": round(st.fps, 1) if st else 0.0,
                    "alarm_classes": engine.alarm_classes_of(d)})
    return out


def _events_brief(engine, limit: int) -> list:
    return _events_full(engine, engine.store.events(limit=limit))


def _events_full(engine, items) -> list:
    out = []
    for e in items or []:
        d = dict(e)
        if d.get("snapshot"):
            d["snapshot_url"] = f"/api/snapshot/{d['id']}.jpg"
        try:
            d["topics"] = json.loads(d["topics"]) if isinstance(d.get("topics"), str) \
                and d["topics"].strip().startswith("[") else (d.get("topics") or [])
        except Exception:
            d["topics"] = []
        out.append(d)
    return out


def _ai_state(engine) -> dict:
    cfg = load_config()
    vc = cfg.get("vlm") or {}
    st = {"enabled": bool(vc.get("enabled", True)), "running": False,
          "backend": "", "port": int(vc.get("port") or 8137),
          "ready": False, "missing": [], "model": vc.get("model", ""),
          "interval": vc.get("interval", 3.0), "records": 0, "last": ""}
    try:
        st["running"] = bool(engine._ai_alive()) if hasattr(engine, "_ai_alive") else False
    except Exception:
        pass
    try:
        v = getattr(engine, "vlm_server", None)
        if v is not None:
            st["running"] = bool(getattr(v, "running", False))
            st["backend"] = str(getattr(v, "backend", "") or "")
            st["port"] = int(getattr(v, "port", st["port"]) or st["port"])
    except Exception:
        pass
    try:
        pr = engine.ai_probe()
        st["ready"] = bool(pr.get("ready"))
        st["missing"] = pr.get("missing") or []
        st["backend"] = st["backend"] or str(pr.get("backend") or "")
    except Exception as e:
        st["missing"] = [str(e)]
    # 最近的 AI 分析记录（事件里带 AI 结论的那些）
    try:
        rows = engine.store.events(limit=60)
        ai = [r for r in rows if (r.get("detail") or "").find("AI") >= 0 or
              "AI" in (r.get("rule_name") or "")]
        st["records"] = len(ai)
        if ai:
            st["last"] = (ai[0].get("detail") or "")[:160]
    except Exception:
        pass
    return st


# ------------------------------------------------------------------ 设备保存
def _save_device(engine, body: dict):
    if not isinstance(body, dict):
        return _err("参数格式不对")
    name = (body.get("name") or "").strip()
    url = (body.get("rtsp_url") or "").strip()
    if not name:
        return _err("通道名称不能为空")
    if not url:
        return _err("播放地址不能为空（rtsp://… 或本地演示文件路径）")

    did = int(body.get("id") or 0)
    rec = {
        "name": name,
        "rtsp_url": url,
        "ip": (body.get("ip") or "").strip(),
        "port": int(body.get("port") or 0) or 554,
        "protocol": (body.get("protocol") or "rtsp").strip() or "rtsp",
        "channel": int(body.get("channel") or 1),
        "group_name": (body.get("group_name") or "").strip(),
        "brand": (body.get("brand") or "").strip(),
        "model": (body.get("model") or "").strip(),
        "enabled": 1 if body.get("enabled", True) else 0,
        "detect": 1 if body.get("detect", True) else 0,
        "plate_on": 1 if body.get("plate_on", True) else 0,
        "alarm_classes": [c for c in (body.get("alarm_classes") or []) if isinstance(c, str)],
    }
    # 用户名/密码：留空表示"不修改"，避免网页端把已存的密码冲掉
    if body.get("username"):
        rec["username"] = str(body["username"])
    if body.get("password"):
        rec["password"] = str(body["password"])
    if not rec["ip"]:
        # 从 rtsp://user:pass@1.2.3.4:554/... 里补出 IP，列表里好认
        try:
            from urllib.parse import urlparse
            rec["ip"] = urlparse(url).hostname or ""
        except Exception:
            rec["ip"] = ""

    try:
        if did:
            if not engine.store.device(did):
                return _err("设备不存在", 404)
            engine.store.update_device(did, rec)
            msg = "已保存修改"
        else:
            did = engine.store.add_device(rec)
            msg = "已新增通道"
        engine.reload_devices()
    except Exception as e:
        return _err(f"保存失败：{e}", 500)
    return _j({"ok": True, "msg": msg, "id": did,
               "devices": [_dev_public(d) for d in engine.store.devices()]})
