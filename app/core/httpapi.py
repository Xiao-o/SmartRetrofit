"""内置 HTTP API：供手机端、第三方系统拉取事件与快照。"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from ..config import APP_NAME, APP_VER, SNAP_DIR

#: MJPEG 帧编码缓存：(通道, 宽, 质量, 画框, 类别白名单) → (帧时间戳, JPEG)
#: 手机 + 浏览器同时看同一路时，只压一次图，CPU 直接省一半。
_enc_cache: dict = {}
_enc_lock = threading.Lock()
_ENC_MAX = 12


class ApiServer:
    def __init__(self, engine, host: str = "0.0.0.0", port: int = 8808):
        self.engine = engine
        self.host = host
        self.port = int(port)
        self._want = int(port)          # 配置里想要的端口（实际端口见 self.port）
        self._srv: Optional[ThreadingHTTPServer] = None
        self._th: Optional[threading.Thread] = None
        self._make = None
        self._stop: Optional[threading.Event] = None

    def start(self) -> bool:
        if self._srv:
            return True
        eng = self.engine
        try:
            from .webui import hook_logs
            hook_logs(eng)          # 网页端「触发日志」要能看到运行日志
        except Exception:
            pass

        class Handler(BaseHTTPRequestHandler):
            server_version = "CamSys/1.0"

            def log_message(self, *a):  # 静默
                pass

            # ---------- utils ----------
            def _send(self, code: int, body: bytes, ctype: str):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "*")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except Exception:
                    pass

            def _json(self, obj, code: int = 200):
                self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

            # ---------- 实时视频（MJPEG） ----------
            def _mjpeg(self, did: int, qs: dict):
                """把某一路的最新画面以 multipart/x-mixed-replace 连续推出去。

                选 MJPEG 而不是 RTSP 转发的原因：桌面端已经解好码了，直接拿
                numpy 帧转 JPEG 即可，手机端不用解 H.264/H.265、不用碰摄像头
                账号密码，也不用担心老设备的编码兼容性。代价是带宽比 H.264 高，
                所以默认压到 640px / 质量 60 / 10fps，约 2-3 Mbps。
                """
                import cv2

                st = eng.streams.get(did)
                if st is None:
                    self._json({"error": "通道未启用或不存在", "id": did}, 404)
                    return
                try:
                    w = max(160, min(1920, int((qs.get("w") or ["640"])[0])))
                    q = max(20, min(95, int((qs.get("q") or ["60"])[0])))
                    fps = max(1.0, min(25.0, float((qs.get("fps") or ["10"])[0])))
                except Exception:
                    w, q, fps = 640, 60, 10.0
                # boxes=0 可关掉识别框，只看原始画面
                draw_boxes = (qs.get("boxes") or ["1"])[0] not in ("0", "false", "no")
                # 本通道的报警类别：不在其中的目标在手机上也画成灰色，和电脑端一致
                try:
                    allow = set(eng.alarm_classes_of(eng._dev(did)))
                except Exception:
                    allow = set()

                self.send_response(200)
                self.send_header("Content-Type",
                                 "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

                interval = 1.0 / fps
                last_ts = -1.0
                try:
                    while True:
                        t0 = time.time()
                        # 帧没更新就等着，避免同一张图反复压、反复占带宽
                        if st.frame_ts == last_ts:
                            time.sleep(0.01)
                            continue
                        img = st.snapshot()
                        if img is not None:
                            last_ts = st.frame_ts
                            key = (did, w, q, draw_boxes, tuple(sorted(allow)))
                            data = None
                            with _enc_lock:
                                c = _enc_cache.get(key)
                            if c and c[0] == st.frame_ts:
                                data = c[1]
                            if data is None:
                                h, ww = img.shape[:2]
                                sx = 1.0
                                if ww > w:
                                    nh = max(2, int(h * w / float(ww)))
                                    sx = w / float(ww)
                                    img = cv2.resize(img, (w, nh), interpolation=cv2.INTER_AREA)
                                if draw_boxes:
                                    _draw_boxes(cv2, img, st.get_dets(), sx, allow)
                                ok, buf = cv2.imencode(
                                    ".jpg", img,
                                    [int(cv2.IMWRITE_JPEG_QUALITY), q])
                                if ok:
                                    data = buf.tobytes()
                                    with _enc_lock:
                                        if len(_enc_cache) > _ENC_MAX:
                                            _enc_cache.clear()
                                        _enc_cache[key] = (st.frame_ts, data)
                            if data:
                                self.wfile.write(
                                    b"--frame\r\nContent-Type: image/jpeg\r\n"
                                    b"Content-Length: " + str(len(data)).encode()
                                    + b"\r\n\r\n")
                                self.wfile.write(data)
                                self.wfile.write(b"\r\n")
                                self.wfile.flush()
                        dt = time.time() - t0
                        if dt < interval:
                            time.sleep(interval - dt)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                except OSError:
                    pass
                except Exception:
                    pass

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "*")
                self.end_headers()

            # ---------- routes ----------
            def do_GET(self):
                u = urlparse(self.path)
                qs = parse_qs(u.query)
                p = u.path
                # 网页工作台（app/core/webui.py）：静态页面 + 网页专用接口。
                # 命中就直接返回，没命中交回下面的老分支，老接口行为完全不变。
                try:
                    from .webui import route as _web
                    r = _web(eng, "GET", p, qs, {})
                    if r is not None:
                        self._send(*r)
                        return
                except Exception as e:
                    self._json({"ok": False, "error": f"web: {e}"}, 500)
                    return
                if p in ("/api/help",):
                    self._send(200, _INDEX.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if p in ("/index.html",):
                    self._send(200, _INDEX.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if p == "/api/health":
                    self._json({"ok": True, "app": APP_NAME, "ver": APP_VER,
                                "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                    return
                if p == "/api/status":
                    self._json(eng.status())
                    return
                if p == "/api/devices":
                    out = []
                    for d in eng.store.devices():
                        st = eng.streams.get(d["id"])
                        out.append({
                            "id": d["id"], "name": d["name"], "ip": d["ip"],
                            "url": d["rtsp_url"], "group": d.get("group_name"),
                            "status": st.status if st else "stopped",
                            "fps": round(st.fps, 1) if st else 0,
                        })
                    self._json({"items": out})
                    return
                if p == "/api/events":
                    limit = int((qs.get("limit") or ["50"])[0])
                    sev = (qs.get("severity") or [""])[0]
                    kw = (qs.get("q") or [""])[0]
                    unack = (qs.get("unack") or ["0"])[0] in ("1", "true")
                    items = eng.store.events(limit=limit, severity=sev, keyword=kw, only_unack=unack)
                    for it in items:
                        if it.get("snapshot"):
                            it["snapshot_url"] = eng.snapshot_url(it["id"])
                    self._json({"items": items, "count": len(items)})
                    return
                if p == "/api/stats":
                    self._json(eng.store.stats_today())
                    return
                # 智能问答：手机端/网页端直接问"刚才发生了什么"
                if p == "/api/ask":
                    q = ((qs.get("q") or [""])[0] or "").strip()
                    if not q:
                        self._json({"ok": False, "error": "缺少 q 参数"}, 400)
                        return
                    llm = (qs.get("llm") or ["1"])[0] not in ("0", "false", "no")
                    r = eng.ask(q, use_llm=llm)
                    f = r.get("facts") or {}
                    self._json({"ok": r.get("ok"), "q": q, "answer": r.get("answer"),
                                "used_llm": r.get("used_llm"), "err": r.get("err"),
                                "ms": r.get("ms"),
                                "window": f.get("win_text"), "device": f.get("device"),
                                "traffic": f.get("traffic"), "events": f.get("event_total")})
                    return
                if p == "/api/traffic":
                    now = time.time()
                    t1 = float((qs.get("end") or [now])[0] or now)
                    t0 = float((qs.get("start") or [t1 - 3600])[0])
                    self._json({"start": t0, "end": t1,
                                "items": eng.store.traffic(t0, t1),
                                "total": eng.store.traffic_total(t0, t1)})
                    return
                if p == "/api/streams":
                    out = []
                    for d in eng.store.devices():
                        st = eng.streams.get(d["id"])
                        if st is None:
                            continue
                        out.append({
                            "id": d["id"], "name": d["name"], "ip": d["ip"],
                            "status": st.status, "fps": round(st.fps, 1),
                            "alarm_classes": d.get("alarm_classes") or [],
                            "url": f"/stream/{d['id']}",
                        })
                    self._json({"items": out, "count": len(out)})
                    return
                if p == "/live":
                    self._send(200, _live_page(eng).encode("utf-8"),
                               "text/html; charset=utf-8")
                    return
                m = re.match(r"^/stream/(\d+)$", p)
                if m:
                    self._mjpeg(int(m.group(1)), qs)
                    return
                m = re.match(r"^/api/snapshot/(\d+)\.jpg$", p)
                if m:
                    eid = int(m.group(1))
                    ev = eng.store.event(eid)
                    f = Path(ev["snapshot"]) if ev and ev.get("snapshot") else None
                    if f and f.exists():
                        self._send(200, f.read_bytes(), "image/jpeg")
                    else:
                        self._send(404, b"no snapshot", "text/plain")
                    return
                self._json({"error": "not found"}, 404)

            def do_POST(self):
                p = urlparse(self.path).path
                ln = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}") if ln else {}
                except Exception:
                    body = {}
                try:
                    from .webui import route as _web
                    r = _web(eng, "POST", p, parse_qs(urlparse(self.path).query), body)
                    if r is not None:
                        self._send(*r)
                        return
                except Exception as e:
                    self._json({"ok": False, "error": f"web: {e}"}, 500)
                    return
                m = re.match(r"^/api/events/(\d+)/ack$", p)
                if m:
                    eng.store.ack_event(int(m.group(1)), body.get("by") or "web")
                    self._json({"ok": True})
                    return
                if p == "/api/test":
                    eng.test_alarm(body.get("severity") or "critical")
                    self._json({"ok": True})
                    return
                self._json({"error": "not found"}, 404)

        # 端口可能被别的程序当临时端口占掉（Windows 会直接拒绝绑定），
        # 所以依次试 8808、8809…8817；再起一个"自愈"线程，服务线程意外退出时自动重建。
        def make():
            # Windows 下 SO_REUSEADDR 允许"抢占绑定"，端口被别人当临时端口用时会直接
            # 报 10013（拒绝访问）；关掉它，绑定失败就是失败，靠顺延逻辑换端口。
            ThreadingHTTPServer.allow_reuse_address = (os.name != "nt")
            last = None
            # 先在本端口上重试几次：刚重启时上一个实例的连接可能还在 TIME_WAIT
            for _ in range(5):
                try:
                    ThreadingHTTPServer.allow_reuse_address = (os.name != "nt")
                    s = ThreadingHTTPServer((self.host, self._want), Handler)
                    s.daemon_threads = True
                    return s, self._want
                except Exception as e:  # noqa: PERF203
                    last = e
                    time.sleep(0.6)
            for p in [self._want + i for i in range(1, 10)]:
                try:
                    ThreadingHTTPServer.allow_reuse_address = (os.name != "nt")
                    s = ThreadingHTTPServer((self.host, p), Handler)
                    s.daemon_threads = True
                    return s, p
                except Exception as e:  # noqa: PERF203
                    last = e
            raise last if last else OSError("bind failed")

        self._make = make
        try:
            self._srv, port = make()
        except Exception as e:
            self._srv = None
            eng._log(f"HTTP 服务启动失败（端口 {self._want}～{self._want + 9} 都被占用）：{e}", "err")
            return False
        if port != self._want:
            self.port = port
            eng._log(f"端口 {self._want} 被其它程序占用，视频服务改用 {port}；"
                     f"手机端「视频端口」请改成 {port}", "warn")
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._loop, daemon=True, name="http")
        self._th.start()
        eng._log(f"HTTP/视频服务已启动：{self.host}:{self.port}　"
                 f"网页工作台 http://{eng._local_ip}:{self.port}/", "info")
        return True

    def _loop(self) -> None:
        """守护 HTTP 服务：异常退出就隔 2 秒重建，别让手机端突然连不上。"""
        while not self._stop.is_set():
            srv = self._srv
            if srv is None:
                try:
                    srv, port = self._make()
                    self._srv = srv
                    if port != self._want:
                        self.port = port
                except Exception:
                    self._stop.wait(3)
                    continue
            try:
                srv.serve_forever(poll_interval=0.5)
            except Exception as e:
                self.engine._log(f"HTTP 服务线程异常：{e}，2 秒后自动重启", "warn")
            if self._stop.is_set():
                break
            try:
                srv.server_close()
            except Exception:
                pass
            self._srv = None
            self._stop.wait(2)

    def stop(self) -> None:
        if getattr(self, "_stop", None):
            self._stop.set()
        if self._srv:
            try:
                self._srv.shutdown()
                self._srv.server_close()
            except Exception:
                pass
            self._srv = None


def _draw_boxes(cv2, img, dets, sx: float, allow=None) -> None:
    """在帧上画识别框（手机端也能看到 AI 标了什么）。

    坐标来自原始帧，所以要乘 sx 对齐缩放后的画面；类别名用英文，
    因为 cv2.putText 画不了中文（会变成问号）。
    allow 非空时，不属于该通道报警类别的目标画成灰色细框。
    """
    if not dets:
        return
    h, w = img.shape[:2]
    th = max(1, int(round(w / 420.0)))
    fs = max(0.34, w / 1500.0)
    color = (0, 210, 90)  # BGR 偏绿
    for d in dets:
        try:
            x1, y1, x2, y2 = [int(round(float(v) * sx)) for v in d.xyxy]
            name = getattr(d, "cls_name", "obj")
            conf = float(d.conf)
        except Exception:
            continue
        x1 = max(0, min(w - 2, x1))
        x2 = max(x1 + 1, min(w - 1, x2))
        y1 = max(0, min(h - 2, y1))
        y2 = max(y1 + 1, min(h - 1, y2))
        muted = bool(allow) and name not in allow
        col = (150, 150, 150) if muted else color
        cv2.rectangle(img, (x1, y1), (x2, y2), col, max(1, th - 1) if muted else th)
        txt = "%s %d%%" % (name, int(round(conf * 100)))
        try:
            (tw, tht), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, fs, 1)
            top = max(0, y1 - tht - 6)
            cv2.rectangle(img, (x1, top), (x1 + tw + 6, y1), col, -1)
            cv2.putText(img, txt, (x1 + 3, max(tht + top, y1 - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, fs, (16, 20, 16), 1, cv2.LINE_AA)
        except Exception:
            pass
        # 车牌 / 车速（手机端也看得到；中文画不了，用省份缩写）
        tags = []
        plate = getattr(d, "plate", "") or ""
        if plate:
            try:
                from .plate import plate_ascii
                tags.append(plate_ascii(plate))
            except Exception:
                tags.append("")
        spd = float(getattr(d, "speed", 0.0) or 0.0)
        if spd > 0:
            tags.append("%dkm/h" % int(round(spd)))
        tags = [t for t in tags if t]
        if tags:
            try:
                t2 = " ".join(tags)
                (tw2, th2), _ = cv2.getTextSize(t2, cv2.FONT_HERSHEY_SIMPLEX, fs, 1)
                yy = min(h - 2, y2 + th2 + 5)
                cv2.rectangle(img, (x1, yy - th2 - 3), (x1 + tw2 + 6, yy + 2), (10, 10, 10), -1)
                cv2.putText(img, t2, (x1 + 3, yy - 1), cv2.FONT_HERSHEY_SIMPLEX, fs,
                            (60, 230, 255), 1, cv2.LINE_AA)
            except Exception:
                pass


def _live_page(eng) -> str:
    """给浏览器用的实时监控页：手机/平板/电脑打开 http://电脑IP:8808/live 即可看。"""
    cards = []
    for d in eng.store.devices():
        st = eng.streams.get(d["id"])
        if st is None:
            continue
        name = (d.get("name") or f"通道{d['id']}").replace("<", "&lt;")
        cards.append(
            f'<div class="cam" onclick="zoom(this)">'
            f'<img src="/stream/{d["id"]}?w=480&q=55&fps=6" alt="{name}">'
            f'<span class="tag">{name}</span></div>')
    if not cards:
        cards.append('<p class="empty">还没有启用的监控通道，请先在桌面端「设备管理」里添加。</p>')
    return _LIVE_TPL.replace("{{CARDS}}", "".join(cards)).replace(
        "{{N}}", str(len(cards))).replace("{{VER}}", APP_VER)


_LIVE_TPL = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>实时监控</title><style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:#05070b;color:#d7dee8;font-family:system-ui,-apple-system,"Microsoft YaHei"}
header{position:sticky;top:0;z-index:9;display:flex;align-items:center;gap:10px;
padding:10px 14px;background:rgba(11,14,20,.92);backdrop-filter:blur(8px);
border-bottom:1px solid #1b2330}
h1{font-size:15px;margin:0;color:#4fd1ff;font-weight:600}
.meta{font-size:12px;color:#7f8b9c}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:8px;padding:8px}
.cam{position:relative;background:#0b0e14;border:1px solid #1b2330;border-radius:10px;
overflow:hidden;aspect-ratio:16/9;display:flex;align-items:center;justify-content:center}
.cam img{width:100%;height:100%;object-fit:contain;display:block}
.tag{position:absolute;left:8px;top:8px;background:rgba(0,0,0,.62);color:#cfe6ff;
font-size:12px;padding:3px 8px;border-radius:6px;pointer-events:none}
.cam.zoom{position:fixed;inset:0;z-index:99;border-radius:0;aspect-ratio:auto}
.empty{color:#7f8b9c;font-size:13px;padding:24px;grid-column:1/-1}
footer{padding:10px 14px 24px;color:#5c6779;font-size:11px;text-align:center}
</style></head><body>
<header><h1>实时监控</h1><span class="meta">{{N}} 路 · v{{VER}}</span></header>
<div class="grid">{{CARDS}}</div>
<footer>点画面可全屏，再点一次还原 · 画面由桌面端解码后转发，手机不直连摄像头</footer>
<script>
function zoom(el){
  var z=document.querySelector('.cam.zoom');
  if(z===el){el.classList.remove('zoom');return;}
  if(z)z.classList.remove('zoom');
  el.classList.add('zoom');
  document.body.style.overflow='hidden';
  el.onclick=function(e){e.stopPropagation();el.classList.remove('zoom');document.body.style.overflow='';};
}
</script></body></html>"""


_INDEX = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>监控改造平台 API</title>
<style>body{background:#0b0e14;color:#d7dee8;font-family:system-ui,-apple-system,"Microsoft YaHei";margin:0;padding:24px}
h1{font-size:20px;color:#4fd1ff}code{background:#151b26;padding:2px 6px;border-radius:4px;color:#8be9fd}
li{margin:6px 0;font-size:14px}a{color:#4fd1ff}</style></head><body>
<h1>老旧监控智能化改造平台 · 接口服务</h1>
<p style="color:#8b98a8;font-size:13px">服务运行中，以下接口可供手机端 / 第三方系统调用：</p>
<ul>
<li><a href="/live"><code>GET /live</code></a> <b style="color:#4fd1ff">实时监控画面（浏览器直接看）</b></li>
<li><code>GET /api/streams</code> 可看通道列表</li>
<li><code>GET /stream/{id}?w=640&amp;q=60&amp;fps=10</code> MJPEG 实时流</li>
<li><code>GET /api/health</code> 健康检查</li>
<li><code>GET /api/status</code> 运行状态</li>
<li><code>GET /api/events?limit=50&amp;severity=critical</code> 事件列表</li>
<li><code>GET /api/snapshot/{id}.jpg</code> 事件抓图</li>
<li><code>POST /api/events/{id}/ack</code> 确认事件</li>
<li><code>POST /api/test</code> 触发测试报警</li>
<li><code>GET /api/stats</code> 当日统计</li>
</ul></body></html>"""
