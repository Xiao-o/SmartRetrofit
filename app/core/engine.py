"""监控引擎：把抓流、AI 检测、规则判定、报警、MQTT 串起来。"""
from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

import cv2
import psutil

from ..config import SNAP_DIR, SEVERITY, plate_model_dir, resolve_model
from .alarm import AlarmManager
from .ask import AskBrain
from .capture import DeviceStream
from .counting import TrackCounter
from .detector import Detection, Detector, DetectorPool
from .imgio import imwrite as safe_imwrite
from .mqtt_bus import MqttBus
from .plate import PlateOCR, plate_color
from .rules import RuleEngine
from .speed import Calib, SpeedTracker, VEHICLE_CLASSES, calibs_from
from .smoother import BoxSmoother
from .store import Store
from .vlm import build_extra


def _calib_sig(cs: List[Calib]) -> tuple:
    return tuple((int(c.on), round(c.y1, 1), round(c.y2, 1), round(c.meters, 2),
                  c.axis, round(c.limit, 1)) for c in cs)


class _Hit:
    """给 _fire() 用的一次性命中（超速这类没有规则行的事件）。"""
    __slots__ = ("severity", "reason", "det", "rule")

    def __init__(self, severity: str, reason: str, det: Detection, rule: dict):
        self.severity = severity
        self.reason = reason
        self.det = det
        self.rule = rule


class Engine:
    def __init__(self, cfg: dict, store: Store,
                 on_event: Optional[Callable[[dict], None]] = None,
                 on_alert: Optional[Callable[[dict], None]] = None,
                 on_log: Optional[Callable[[str, str], None]] = None,
                 on_ai: Optional[Callable[[dict], None]] = None):
        self.cfg = cfg
        self.store = store
        self.on_event = on_event
        self.on_alert = on_alert
        self.on_log = on_log or (lambda m, lv="info": None)
        self.on_ai = on_ai

        self.streams: Dict[int, DeviceStream] = {}
        self.rules: List[dict] = []
        self.devices: List[dict] = []
        self.detector: Optional[Detector] = None
        self.rule_engine = RuleEngine()
        self.mqtt = MqttBus(cfg.get("mqtt", {}))
        self.mqtt.on_state = lambda ok, msg: self._log(
            f"MQTT {'已连接' if ok else '断开'} {msg}".strip(), "ok" if ok else "warn")
        self.mqtt.on_command = self._on_command
        self.alarm = AlarmManager(lambda: self.cfg)
        self.alarm.on_visual = self._visual

        self.running = False
        self.broker = None
        self._th_detect: Optional[threading.Thread] = None
        self._th_beat: Optional[threading.Thread] = None
        self._last_det: Dict[int, float] = {}
        self._last_global_det = 0.0
        self._prev_det_ts = 0.0   # 本通道上一次检测时刻（算框预测 lead 用）
        self._lock = threading.RLock()
        self._stats = {"infer": 0, "events": 0, "cpu": 0.0, "started_at": time.time()}
        self._local_ip = self._detect_ip()
        self._rules_dirty = True
        self._prev_state: Dict[int, str] = {}
        self._offline_at: Dict[int, float] = {}
        self._offline_notified: set = set()
        # 车牌 + 测速
        self.plate: Optional[PlateOCR] = None
        self._trackers: Dict[int, SpeedTracker] = {}
        self._plate_at: Dict[int, float] = {}
        self._plate_log: Dict[int, tuple] = {}
        self._over_at: Dict[int, float] = {}
        self._last_infer_frame: Dict[int, tuple] = {}
        # 检测框平滑（消除"框拖后/跟不住"），只服务显示，不碰计数/报警
        self._smoothers: Dict[int, BoxSmoother] = {}
        # 通行计数（人去重后落 traffic 表）+ 问答助手（统计 + 大模型润色）
        self.counter = TrackCounter()
        try:
            _da = (self.cfg.get("ask") or {}).get("dir_axis", "auto")
            self.counter.set_dir_axis(_da)
        except Exception:
            pass
        self.asker = AskBrain(self)
        # AI 值班员（离线 VLM）：懒加载，权重没装就不占任何资源
        self.ai = None
        self.vlm_server = None
        self._ai_q: List[tuple] = []
        self._ai_th: Optional[threading.Thread] = None
        self._ai_stop = threading.Event()

    # ---------------------------------------------------------------- 工具
    @staticmethod
    def _detect_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    def _log(self, msg: str, level: str = "info") -> None:
        try:
            self.on_log(msg, level)
        except Exception:
            pass
        # 警告和错误另存一份到磁盘：界面日志一关就没了，现场排查 AI 起不来的
        # 原因时只能靠这个文件。
        if level in ("warn", "err"):
            try:
                from ..config import LOG_DIR
                p = LOG_DIR / "engine.log"
                if p.exists() and p.stat().st_size > 2_000_000:
                    p.write_text("", encoding="utf-8")
                with p.open("a", encoding="utf-8") as f:
                    f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                            f"[{level}] {msg}\n")
            except Exception:
                pass

    def snapshot_url(self, ev_id: int) -> str:
        h = self.cfg.get("http", {})
        port = h.get("port", 8808)
        return f"http://{self._local_ip}:{port}/api/snapshot/{ev_id}.jpg"

    def api_base(self) -> str:
        h = self.cfg.get("http", {})
        return f"http://{self._local_ip}:{h.get('port', 8808)}"

    # ---------------------------------------------------------------- 启动
    def _build_detector(self) -> Detector:
        dcfg = self.cfg.get("detect", {})
        model = resolve_model(dcfg.get("model", "models/yolov8s.onnx"))
        d = DetectorPool.init(
            model_path=str(model),
            conf=float(dcfg.get("conf", 0.35)),
            iou=float(dcfg.get("iou", 0.45)),
            imgsz=int(dcfg.get("imgsz", 640)),
            threads=int(dcfg.get("threads", 4)),
            classes=list(dcfg.get("enabled_classes") or []),
            device=str(dcfg.get("device", "auto")),
            gpu_device=int(dcfg.get("gpu_device", -1) if dcfg.get("gpu_device") is not None else -1),
            tiling=str(dcfg.get("tiling", "auto")),
            pole_filter=str(dcfg.get("pole_filter", "normal")),
        )
        d.model_name = model.name
        self._model_path = str(model)
        if d.mode == "yolo":
            dev = d.info().get("device_label", "CPU 处理器")
            gpu = d.info().get("gpu_name") or ""
            bench = d.benchmark()
            _pf = {"off": "关闭", "strict": "严格", "normal": "标准"}.get(d.pole_filter, d.pole_filter)
            self._log(f"AI 模型已加载：{model.name}（{len(d.names)} 类, {d.imgsz}px, "
                      f"推理后端 {dev}{('　' + gpu) if gpu else ''}）"
                      f"　实测 {bench:.1f} ms/帧　立柱误检抑制：{_pf}", "ok")
            if d.provider_note:
                self._log(d.provider_note, "warn")
            elif bench > 45 and "Dml" in str(d.providers):
                self._log(f"推理偏慢（{bench:.0f} ms/帧），可能是显卡被别的程序占满，"
                          f"或落在核显上；可在系统设置里手动指定显卡", "warn")
            # ARM64（Jetson）机器上把架构、统一内存、缺件一次说清，
            # 现场没有 x86 那套 wmic/GPU 面板可看，日志是唯一线索。
            try:
                from . import archinfo as _ai
                if _ai.IS_ARM64:
                    self._log(f"运行平台：{_ai.summary()}", "info")
                    _bin = None
                    try:
                        from ..config import vlm_bin_dir
                        _bin = vlm_bin_dir()
                    except Exception:
                        pass
                    for w in _ai.warnings(_bin):
                        self._log(w, "warn")
            except Exception:
                pass
        else:
            self._log(f"AI 模型加载失败，降级为运动检测：{d.err}", "warn")
        return d

    # ---------------------------------------------------------------- 车牌 / 测速
    def _ensure_plate(self) -> Optional[PlateOCR]:
        if not (self.cfg.get("plate", {}) or {}).get("enabled", True):
            return None
        if self.plate is None:
            p = PlateOCR(plate_model_dir(), threads=2)
            self.plate = p
            if p.ok:
                self._log(f"车牌识别已就绪（{p.ms:.0f} ms/次，离线模型）", "ok")
            else:
                self._log(f"车牌识别不可用：{p.err or '未知原因'}", "warn")
        return self.plate if self.plate.ok else None

    def calibs_of(self, dev: Optional[dict]) -> List[Calib]:
        """一路通道的**全部**测速线组（同一画面可以有多组不同方向）。"""
        if not dev:
            return []
        if not (self.cfg.get("speed", {}) or {}).get("enabled", True):
            return []
        return calibs_from(dev.get("speed_calib"))

    def calib_of(self, dev: Optional[dict]) -> Calib:
        """兼容旧接口：返回第一组（没有就返回未启用的空标定）。"""
        cs = self.calibs_of(dev)
        return cs[0] if cs else Calib()

    def _tracker(self, did: int, dev: Optional[dict]) -> Optional[SpeedTracker]:
        cs = [c for c in self.calibs_of(dev) if c.valid]
        if not cs:
            self._trackers.pop(did, None)
            return None
        tr = self._trackers.get(did)
        if tr is None or tr.sig() != _calib_sig(cs):
            tr = SpeedTracker(cs)
            self._trackers[did] = tr
        return tr

    def _annotate(self, did: int, dev: dict, dets: list, frame, now: float) -> None:
        """给检测结果补车牌与车速（就地写 Detection.plate / .speed）。"""
        tr = self._tracker(did, dev)
        if tr is not None:
            tr.update(dets, now)
        ocr = self._ensure_plate()
        if ocr is None or not int(dev.get("plate_on", 1) or 0):
            return
        vehs = [d for d in dets if d.cls_name in VEHICLE_CLASSES and (d.xyxy[2] - d.xyxy[0]) >= 40]
        if not vehs:
            return
        vehs.sort(key=lambda d: -d.area_ratio)
        pcfg = self.cfg.get("plate", {})
        ttl = float(pcfg.get("ttl", 6.0) or 6.0)
        interval = float(pcfg.get("interval", 1.5) or 1.5)
        # 先按跟踪结果回填已知车牌（同车 6 秒内不再算）
        for d in vehs:
            if tr is not None:
                p = tr.plate_of(tuple(d.xyxy), now, ttl)
                if p:
                    d.plate = p
        d0 = vehs[0]
        if d0.plate or (tr is not None and not tr.plate_slot(tuple(d0.xyxy), now, ttl)):
            return
        if now - self._plate_at.get(did, 0.0) < interval:
            return
        self._plate_at[did] = now
        r = ocr.read_vehicle(frame, tuple(d0.xyxy), min_conf=float(pcfg.get("min_conf", 0.5) or 0.5))
        if not r:
            return
        d0.plate = r.text
        if tr is not None:
            tr.set_plate(tuple(d0.xyxy), r.text, now)
        # 同一块车牌别刷屏：换了车牌或隔了 1 分钟才记一条
        old = self._plate_log.get(did)
        if old is None or old[0] != r.text or now - old[1] > 60:
            self._plate_log[did] = (r.text, now)
            self._log(f"{dev['name']} 识别车牌 {r.text}（{plate_color(frame, r.box)}牌，"
                      f"置信 {r.conf:.0%}）", "info")

    @staticmethod
    def _limit_of(cs: List[Calib], d) -> float:
        """这台车该按哪组线的限速判：优先它实际跨过的那组，其次任一组填了限速的。"""
        gi = getattr(d, "speed_group", -1)
        c = cs[gi] if 0 <= gi < len(cs) else None
        if c is None or c.limit <= 0:
            c = next((x for x in cs if x.limit > 0), None)
        return float(c.limit) if c else 0.0

    def _check_overspeed(self, did: int, dev: dict, st, dets: list, frame, now: float) -> None:
        cs = self.calibs_of(dev)
        if not any(c.valid and c.limit > 0 for c in cs):
            return
        if now - self._over_at.get(did, 0.0) < 15.0:
            return
        hot = []
        for d in dets:
            lim = self._limit_of(cs, d)
            if lim > 0 and d.speed >= lim:
                hot.append((d, lim))
        if not hot:
            return
        d, lim = max(hot, key=lambda x: x[0].speed)
        self._over_at[did] = now
        rule = {"id": 0, "name": "超速检测", "roles": ["admin", "security", "manager", "maintainer"],
                "actions": {"sound": True, "visual": True, "mqtt": True, "record": True}}
        sev = "critical" if d.speed >= lim * 1.5 else "warning"
        hit = _Hit(sev, f"车辆超速，实测 {d.speed:.0f} km/h（限速 {lim:.0f}）", d, rule)
        self._fire(dev, st, hit, frame, dets)

    def reload_detector(self) -> Detector:
        """设置页换模型/改线程后热重载，不需要重启程序。"""
        with self._lock:
            self.detector = self._build_detector()
        return self.detector

    def start(self) -> None:
        if self.running:
            return
        self.detector = self._build_detector()

        self.reload_rules()
        self.reload_devices()
        # 内置 MQTT Broker：现场无需额外部署消息服务器
        m = self.cfg.get("mqtt", {})
        if m.get("enabled", True) and m.get("embedded", True):
            from .broker import MiniBroker
            self.broker = MiniBroker(host="0.0.0.0", port=int(m.get("port") or 1883),
                                     on_log=lambda s: self._log(s, "ok"))
            if self.broker.start():
                m = dict(m)
                m["host"] = "127.0.0.1"
                self.mqtt.cfg = m
            else:
                self.broker = None
        self.mqtt.start()

        self.running = True
        self._th_detect = threading.Thread(target=self._detect_loop, name="detect", daemon=True)
        self._th_detect.start()
        self._th_beat = threading.Thread(target=self._beat_loop, name="beat", daemon=True)
        self._th_beat.start()
        # AI 值班员：权重齐 + 开关打开才上岗，否则只记一条日志继续跑
        vc = self.cfg.get("vlm") or {}
        if vc.get("enabled", True) and vc.get("auto_start", True):
            try:
                self.start_ai()
            except Exception as e:
                self._log(f"AI 值班员启动失败：{e}", "warn")
        self._log("监控引擎已启动", "ok")

    def stop(self) -> None:
        self.running = False
        try:
            self.stop_ai()
        except Exception:
            pass
        for st in list(self.streams.values()):
            st.stop()
        self.streams.clear()
        self.mqtt.stop()
        if self.broker:
            self.broker.stop()
            self.broker = None
        self.alarm.stop()
        if self._th_detect:
            self._th_detect.join(timeout=3)
        if self._th_beat:
            self._th_beat.join(timeout=2)
        self._log("监控引擎已停止", "warn")

    # ---------------------------------------------------------------- 配置热更
    def reload_devices(self) -> None:
        devs = self.store.devices(only_enabled=False)
        self.devices = devs
        want = {d["id"]: d for d in devs if d.get("enabled")}
        demo_img = str(resolve_model("models/_test.jpg"))
        with self._lock:
            # 停止已删除/禁用的
            for did in list(self.streams.keys()):
                if did not in want:
                    self.streams.pop(did).stop()
            # 新增
            for did, d in want.items():
                if did not in self.streams:
                    st = DeviceStream(d, demo_image=demo_img)
                    st.start()
                    self.streams[did] = st
            # 地址变化 -> 重建；仅改名 -> 就地更新
            for did, st in list(self.streams.items()):
                nd = want[did]
                if (nd.get("rtsp_url") or "") != (st.url or ""):
                    st.stop()
                    st2 = DeviceStream(nd, demo_image=demo_img)
                    st2.start()
                    self.streams[did] = st2
                else:
                    st.set_name(nd.get("name") or st.name)
        self._log(f"设备配置已加载：{len(self.streams)} 路启用", "info")
        self._sync_ai_targets()
        own = [d for d in devs if self.alarm_classes_of(d) and d.get("enabled")]
        if own:
            def _brief(d):
                cs = self.alarm_classes_of(d)
                s = "/".join(cs[:6]) + ("…" if len(cs) > 6 else "")
                return f"{d['name']} 仅对 {s} 报警"
            self._log("　·　" + "；".join(_brief(d) for d in own), "info")
        # 说明：上面这行只影响日志文案，与过滤逻辑无关

    def reload_rules(self) -> None:
        self.rules = self.store.rules(only_enabled=True)
        self._rules_dirty = False

    def apply_config(self, cfg: dict) -> None:
        old = self.cfg.get("mqtt", {})
        self.cfg = cfg
        if old != cfg.get("mqtt", {}):
            self.mqtt.restart(cfg.get("mqtt", {}))
        d = cfg.get("detect", {})
        if not self.detector:
            return
        new_path = str(resolve_model(d.get("model", "models/yolov8s.onnx")))
        need_reload = (new_path != getattr(self, "_model_path", "")
                       or int(d.get("threads", 4)) != self.detector.threads
                       or int(d.get("imgsz", 640)) != self.detector.imgsz
                       or str(d.get("device", "auto")) != getattr(self.detector, "device", "auto"))
        if need_reload:
            self.reload_detector()
        self.detector.conf = float(d.get("conf", 0.35))
        self.detector.iou = float(d.get("iou", 0.45))
        self.detector.classes = set(d.get("enabled_classes") or [])
        self.detector.tiling = str(d.get("tiling", "auto")).lower()

    # ---------------------------------------------------------------- 检测循环
    def _detect_loop(self) -> None:
        while self.running:
            try:
                dcfg = self.cfg.get("detect", {})
                interval = 1.0 / max(1.0, float(dcfg.get("max_fps", 8) or 8))
                if not self.streams or not self.detector:
                    time.sleep(0.2)
                    continue
                now = time.time()
                # 每路独立节流：max_fps 是"每路检测帧率上限"，多路并行互不拖累。
                # 选"距上次检测已超过 interval"的最久未检测流。
                cands = []
                for did, st in list(self.streams.items()):
                    dev = self._dev(did)
                    if not dev or not dev.get("detect"):
                        continue
                    if st.status != "online" or st.frame is None:
                        continue
                    if now - self._last_det.get(did, 0) < interval:
                        continue
                    cands.append((self._last_det.get(did, 0), did))
                if not cands:
                    time.sleep(0.01)
                    continue
                cands.sort()
                did = cands[0][1]
                st = self.streams.get(did)
                if not st:
                    continue
                frame = st.snapshot()
                if frame is None:
                    continue
                # 本通道"上一次检测时刻"——多路轮询时，每路的真实检测间隔
                # 远大于全局 interval（= 全局间隔 × 路数），框预测必须按它外推。
                self._prev_det_ts = self._last_det.get(did, 0.0)
                self._last_det[did] = now
                # 画面几乎没变化时（夜里静场、白天无人的走廊）跳过推理，
                # 直接复用上一轮结果，能把空闲时的 CPU 占用压下来一大半。
                dets = None
                still = False
                # 上一轮有目标时，即使画面变化很小也不判静场——目标可能在缓慢
                # 移动（走动、停车起步），复用旧框会直接造成框滞后/跟不上。
                had_targets = bool(st.get_dets())
                if self._still(did, frame, now) and not had_targets:
                    # 静场：直接复用上一轮**已平滑**的显示框，不再重新平滑。
                    # 若拿"原始框"再喂一次平滑器，平滑器会把旧框当成新检测，
                    # 用残留速度继续外推，框会越推越远（严重滞后/飞出画面）。
                    still = True
                    dets = st.get_dets() or st.get_raw_dets()
                    # 静场复用：清掉速度/时间戳，否则绘制层会拿旧速度继续外推，
                    # 静止场景里框会慢慢飘走。
                    for _d in dets:
                        try:
                            _d.vel = (0.0, 0.0)
                            _d.ts = now
                        except Exception:
                            pass
                if dets is None:
                    dets = self.detector.infer(frame)
                    self._stats["infer"] += 1
                    try:
                        import numpy as _np
                        g = cv2.cvtColor(cv2.resize(frame, (96, 54), interpolation=cv2.INTER_AREA),
                                         cv2.COLOR_BGR2GRAY)
                        self._last_infer_frame[did] = (g, now)
                    except Exception:
                        self._last_infer_frame.pop(did, None)
                # 车牌 / 车速（就地写入 Detection）
                try:
                    self._annotate(did, self._dev(did) or {}, dets, frame, now)
                except Exception as e:
                    self._log(f"车牌/测速异常：{e}", "warn")
                # 显示用检测框做平滑+预测，让框"贴住"画面里的目标，消除拖后/发飘；
                # 计数/报警仍用原始 dets（平滑只影响显示坐标，不改数量）。
                disp = dets
                try:
                    if (self.cfg.get("detect") or {}).get("smooth", True) and not still:
                        sm = self._smoothers.get(did)
                        if sm is None:
                            sm = self._smoothers[did] = BoxSmoother(lead=interval)
                        # lead 用"本通道实际检测间隔"动态修正：多路轮询下每路
                        # 间隔 ≈ 全局 interval × 路数，用固定全局值会让预测不够、
                        # 框继续滞后。取实际间隔（封顶防首次/静场跳变）。
                        _actual = max(interval, min(0.6, now - self._prev_det_ts))
                        sm.lead = _actual
                        disp = []
                        for d in dets:
                            nd = Detection(d.cls_id, d.cls_name, d.conf, d.xyxy)
                            nd.plate = getattr(d, "plate", "")
                            nd.speed = getattr(d, "speed", 0.0)
                            disp.append(nd)
                        sm.smooth(disp, now)
                except Exception as e:
                    self._log(f"框平滑异常：{e}", "warn")
                    disp = dets
                # 画面照常画出所有识别到的目标，是否"能触发报警"由本通道的类别白名单决定
                st.set_dets(disp)
                if not still:
                    st.set_raw_dets(dets)
                dev = self._dev(did)
                # 通行计数：同一个目标只记一次，按分钟桶落库。
                # 这是"过去几个人、几辆车"的唯一可靠来源——事件表只有报警，不含全部通行。
                try:
                    if dev and (self.cfg.get("ask") or {}).get("count", True):
                        add = self.counter.update(did, dets, now)
                        if add:
                            bucket = int(now // 60 * 60)
                            for cls, dirs in add.items():
                                n = int(dirs.get("n", 0) or 0)
                                if n <= 0:
                                    continue
                                for dk in ("in", "out"):
                                    dn = int(dirs.get(dk, 0) or 0)
                                    if dn > 0:
                                        self.store.bump_traffic_dir(
                                            bucket, did, dev.get("name") or "",
                                            cls, dk, dn)
                except Exception as e:
                    self._log(f"通行计数异常：{e}", "warn")
                # 静场复用旧框时不重复跑规则/超速（dets 是上一轮结果，
                # 反复判定会把同一目标刷成连续报警 + 录像反复重启，缩略图/录像全空）。
                if dev and self.rules and not still:
                    t0 = time.time()
                    alarm_dets = self._gate(dev, dets)
                    hits = self.rule_engine.evaluate(dev, alarm_dets, self.rules, now)
                    for h in hits:
                        self._fire(dev, st, h, frame, dets)
                    if time.time() - t0 > 0.5:
                        self._log(f"规则判定耗时 {time.time() - t0:.1f}s，规则较多请精简", "warn")
                if dev and st is not None and not still:
                    try:
                        self._check_overspeed(did, dev, st, dets, frame, now)
                    except Exception as e:
                        self._log(f"超速判定异常：{e}", "warn")
            except Exception as e:
                self._log(f"检测循环异常：{e}", "err")
                time.sleep(0.5)

    def _still(self, did: int, frame, now: float) -> bool:
        """画面基本没动就不重复推理（空场时省 CPU）。"""
        try:
            import numpy as _np
            g = cv2.cvtColor(cv2.resize(frame, (96, 54), interpolation=cv2.INTER_AREA),
                             cv2.COLOR_BGR2GRAY)
        except Exception:
            return False
        last = self._last_infer_frame.get(did)
        if last is None:
            return False
        prev, ts = last
        if now - ts > 1.5:
            return False
        try:
            diff = float(_np.abs(g.astype(_np.int16) - prev.astype(_np.int16)).mean())
        except Exception:
            return False
        return diff < 1.5

    def _dev(self, did: int) -> Optional[dict]:
        for d in self.devices:
            if d["id"] == did:
                return d
        return None

    # ---------------------------------------------------------------- 通道类别白名单
    @staticmethod
    def alarm_classes_of(dev: Optional[dict]) -> List[str]:
        """本通道配置的报警触发类别；空表示不限（全部类别都可触发）。"""
        if not dev:
            return []
        v = dev.get("alarm_classes") or []
        if isinstance(v, str):
            try:
                v = json.loads(v) if v.strip() else []
            except Exception:
                v = []
        return [str(x) for x in v] if isinstance(v, (list, tuple)) else []

    def _gate(self, dev: Optional[dict], dets) -> list:
        """按通道白名单过滤"可触发报警"的目标；画面标注仍用全量结果。"""
        allow = self.alarm_classes_of(dev)
        if not allow:
            return dets
        s = set(allow)
        return [d for d in dets if d.cls_name in s]

    def set_alarm_classes(self, did: int, classes) -> None:
        """单独设置某一路视频流的报警触发类别并立即生效。"""
        self.store.update_device(did, {"alarm_classes": [str(c) for c in (classes or [])]})
        self.reload_devices()

    # ---------------------------------------------------------------- 事件
    @staticmethod
    def _where(frame, xyxy) -> str:
        """目标在画面里的位置与远近，让日志/推送里能看出"在哪儿出的问题"。"""
        try:
            if frame is None or not xyxy:
                return ""
            h, w = frame.shape[:2]
            x1, y1, x2, y2 = [float(v) for v in xyxy[:4]]
            cx = (x1 + x2) / 2.0 / max(1, w)
            side = "画面左" if cx < 0.34 else ("画面中" if cx < 0.67 else "画面右")
            hh = (y2 - y1) / max(1, h)
            near = "近处" if hh > 0.5 else ("中景" if hh > 0.22 else "远处")
            return f"{side}{near}"
        except Exception:
            return ""

    def _fire(self, dev: dict, st: DeviceStream, hit, frame, dets) -> None:
        now = time.time()
        sev = hit.severity
        sev_name = SEVERITY.get(sev, ("一般", "#fff"))[0]
        plate = str(getattr(hit.det, "plate", "") or "")
        speed = float(getattr(hit.det, "speed", 0.0) or 0.0)
        extras = []
        if plate:
            extras.append(f"车牌 {plate}")
        if speed:
            extras.append(f"车速 {speed:.0f} km/h")
        tail = "，".join(extras)
        title = f"{dev['name']} · {hit.reason}"
        if tail:
            title = f"{title}（{tail}）"
        where = self._where(frame, getattr(hit.det, "xyxy", None))
        others = 0
        try:
            others = max(0, len(dets or []) - 1)
        except Exception:
            others = 0
        bits = [f"{hit.det.label}（置信度 {hit.det.conf:.0%}）{hit.reason}"]
        if tail:
            bits.append(tail)
        if where:
            bits.append(f"位置 {where}")
        if others:
            bits.append(f"同帧另有 {others} 个目标")
        bits.append(f"规则「{hit.rule['name']}」触发，级别：{sev_name}")
        detail = "，".join(bits)
        ev = {
            "ts": now,
            "ts_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "device_id": dev["id"],
            "device_name": dev["name"],
            "rule_id": hit.rule["id"],
            "rule_name": hit.rule["name"],
            "severity": sev,
            "obj_class": hit.det.cls_name,
            "obj_label": hit.det.label,
            "conf": float(round(float(hit.det.conf), 4)),
            "bbox": [float(round(float(v), 1)) for v in hit.det.xyxy],
            "detail": detail,
            "behavior": "",
            "ai_desc": "",
            "reason": "",
            "where": where,
            "pushed": 0,
            "topics": "",
            "push_ok": 0,
            "alarm": "",
            "plate": plate,
            "speed": round(speed, 1),
        }
        eid = self.store.add_event(ev)
        ev["id"] = eid
        # 快照（画框后落盘）
        ev["snapshot"] = ""
        ev["snapshot_url"] = ""
        if frame is not None:
            try:
                vis = frame.copy() if dets else frame
                if dets:
                    Detector.draw(vis, dets, thickness=3)
                fn = SNAP_DIR / f"{eid:06d}_{int(now)}.jpg"
                ok = safe_imwrite(str(fn), vis, quality=82)
                if ok and fn.exists() and fn.stat().st_size > 500:
                    ev["snapshot"] = str(fn)
                    ev["snapshot_url"] = self.snapshot_url(eid)
                    self.store.update_event(eid, snapshot=str(fn))
                else:
                    self._log(f"抓拍写盘失败：{fn}（imwrite={ok}, 大小={fn.stat().st_size if fn.exists() else 0}）", "warn")
            except Exception as e:
                self._log(f"抓拍异常：{e}", "warn")
        ev["title"] = title
        ev["roles"] = hit.rule.get("roles") or ["admin", "security", "manager"]
        ev["api"] = self.api_base()

        # 让 AI 补一句人话描述（异步，不阻塞检测循环）
        if (self.cfg.get("vlm") or {}).get("on_alarm", True):
            try:
                self._ai_enqueue(eid, frame, dev, hit.reason)
            except Exception:
                pass

        # 录像片段
        actions = hit.rule.get("actions") or {}
        if (st is not None and actions.get("record", True)
                and self.cfg.get("video", {}).get("record_on_alarm", True)):
            try:
                clip = SNAP_DIR / f"clip_{eid:06d}.mp4"
                st.start_record(str(clip), int(self.cfg.get("video", {}).get("record_seconds", 8)))
                ev["clip"] = str(clip)
                self.store.update_event(eid, clip=str(clip))
            except Exception:
                pass

        # 声光
        alarms = [label for k, label in (("sound", "声音"), ("visual", "界面"),
                                         ("record", "录像")) if actions.get(k, k == "sound")]
        alarm_txt = "+".join(alarms)
        if actions.get("sound", True) or actions.get("visual", True):
            self.alarm.push(sev, ev)
        # MQTT
        n = 0
        topics: List[str] = []
        if actions.get("mqtt", True):
            n = self.mqtt.publish_event(ev)
            topics = self.mqtt.last_topics()
        self.store.update_event(eid, pushed=n, push_ok=1 if n else 0, alarm=alarm_txt,
                               topics=json.dumps(topics, ensure_ascii=False))
        ev["pushed"] = n
        ev["topics"] = topics
        ev["alarm"] = alarm_txt
        ev["push_ok"] = 1 if n else 0
        self._stats["events"] += 1
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:
                pass

    # ---------------------------------------------------------------- AI 值班员
    def _build_ai(self) -> None:
        """装配 llama-server + 大脑 + 值班员。缺文件时干净退化为不可用，不影响原有功能。"""
        if self.ai is not None or getattr(self, "_ai_failed", False):
            return
        vc = self.cfg.get("vlm") or {}
        try:
            from ..config import vlm_dir
            from .aivision import AiDuty
            from .vlm import VlmBrain, VlmServer
        except Exception as e:
            self._ai_failed = True
            self._log(f"AI 模块加载失败：{e}", "warn")
            return
        self.vlm_server = VlmServer(
            vlm_dir(), port=int(vc.get("port") or 8137),
            model=str(vc.get("model") or ""), mmproj=str(vc.get("mmproj") or ""),
            ngl=int(vc.get("ngl") if vc.get("ngl") is not None else 99),
            ctx=int(vc.get("ctx") or 4096),
            threads=int(vc.get("threads") or 0),
            on_log=self._log)
        brain = VlmBrain(self.vlm_server,
                         max_side=int(vc.get("max_side") or 640), on_log=self._log)
        self.ai = AiDuty(brain, self.cfg,
                         get_stream=lambda did: self.streams.get(did),
                         get_dev=self._dev,
                         on_record=self._on_ai_record,
                         on_alert=self._fire_ai,
                         on_log=self._log)
        self.ai.mode = str(vc.get("mode") or "behavior")
        self._sync_ai_targets()

    def _sync_ai_targets(self) -> None:
        if self.ai is None:
            return
        self.ai.set_targets([d["id"] for d in self.devices if d.get("enabled")])

    def ai_probe(self) -> dict:
        """界面用：不启动进程，只报后端/权重齐不齐。"""
        if self.vlm_server is None:
            self._build_ai()
        return self.vlm_server.probe() if self.vlm_server else {"ready": False, "missing": ["AI 模块"]}

    def start_ai(self) -> bool:
        vc = self.cfg.get("vlm") or {}
        if not vc.get("enabled", True):
            self._log("AI 值班员已在设置里关闭", "warn")
            return False
        if self.ai is None:
            self._build_ai()
        if self.ai is None or self.vlm_server is None:
            return False
        info = self.vlm_server.probe()
        if not info.get("ready"):
            self._log("AI 值班员未上岗：models/vlm 下缺少 " + "、".join(info.get("missing") or []), "warn")
            return False
        self._sync_ai_targets()
        self.vlm_server.start(async_=True)
        self.ai.start()
        # 事件描述增强线程
        if not (self._ai_th and self._ai_th.is_alive()):
            self._ai_stop.clear()
            self._ai_th = threading.Thread(target=self._ai_worker, name="ai-enrich", daemon=True)
            self._ai_th.start()
        return True

    def stop_ai(self) -> None:
        self._ai_stop.set()
        if self.ai:
            try:
                self.ai.stop()
            except Exception:
                pass
        if self._ai_th and self._ai_th.is_alive():
            self._ai_th.join(timeout=3)
        self._ai_th = None
        if self.vlm_server:
            try:
                self.vlm_server.stop()
            except Exception:
                pass

    def _on_ai_record(self, rec: dict) -> None:
        """一条"边看边说"字幕。帧不往界面传，只传文本，省内存。"""
        if not self.on_ai:
            return
        try:
            light = {k: v for k, v in rec.items() if k != "frame"}
            self.on_ai(light)
        except Exception:
            pass

    def _fire_ai(self, rec: dict) -> None:
        """AI 判定的关注/报警，落成和规则事件同构的一条事件，走同一套推送。"""
        now = time.time()
        sev = "critical" if rec.get("risk") == "alert" else "warning"
        sev_name = SEVERITY.get(sev, ("一般", "#fff"))[0]
        name = rec.get("device_name") or "通道"
        beh = str(rec.get("behavior") or "异常行为")
        ai_det = str(rec.get("detail") or "")
        reason = str(rec.get("reason") or "")
        people = int(rec.get("people") or 0)
        title = f"{name} · {beh}"
        bits = [f"AI 视频理解判定：{beh}"]
        if ai_det:
            bits.append(f"画面细节：{ai_det}")
        if reason:
            bits.append(f"依据：{reason}")
        if people:
            bits.append(f"画面内 {people} 人")
        bits.append(f"级别：{sev_name}")
        detail = "；".join(bits)
        ev = {
            "ts": now,
            "ts_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "device_id": rec.get("device_id") or 0,
            "device_name": name,
            "rule_id": 0,
            "rule_name": "AI 值班员",
            "severity": sev,
            "obj_class": "person" if people else "",
            "obj_label": f"人员×{people}" if people else "",
            "conf": 0.0,
            "bbox": [],
            "detail": detail,
            "behavior": beh,
            "ai_desc": beh,
            "reason": reason,
            "ai_detail": ai_det,
            "people": people,
            "pushed": 0, "topics": "", "push_ok": 0, "alarm": "",
            "plate": "", "speed": 0.0,
            "snapshot": "", "clip": "",
        }
        try:
            eid = self.store.add_event(ev)
        except Exception as e:
            self._log(f"AI 事件入库失败：{e}", "warn")
            return
        ev["id"] = eid
        frame = rec.get("frame")
        if frame is not None:
            try:
                fn = SNAP_DIR / f"{eid:06d}_{int(now)}.jpg"
                if not safe_imwrite(str(fn), frame, quality=82):
                    self._log(f"AI 事件抓拍写盘失败：{fn}", "warn")
                    fn = None
                if fn is not None:
                    ev["snapshot"] = str(fn)
                    ev["snapshot_url"] = self.snapshot_url(eid)
                    self.store.update_event(eid, snapshot=str(fn))
            except Exception:
                pass
        ev["title"] = title
        ev["roles"] = ["admin", "security", "manager"]
        ev["api"] = self.api_base()
        try:
            self.alarm.push(sev, ev)
        except Exception:
            pass
        n = 0
        topics: List[str] = []
        try:
            n = self.mqtt.publish_event(ev)
            topics = self.mqtt.last_topics()
        except Exception:
            pass
        alarm_txt = "声音+界面"
        try:
            self.store.update_event(eid, pushed=n, push_ok=1 if n else 0,
                                   alarm=alarm_txt,
                                   topics=json.dumps(topics, ensure_ascii=False))
        except Exception:
            pass
        ev.update({"pushed": n, "topics": topics, "alarm": alarm_txt, "push_ok": 1 if n else 0})
        self._stats["events"] += 1
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:
                pass

    def _ai_enqueue(self, eid: int, frame, dev: dict, reason: str) -> None:
        """规则命中后，让 AI 补一句人话。只保留最近 12 条，防止堆积。"""
        if self.ai is None or self.vlm_server is None:
            return
        if frame is None:
            return
        if len(self._ai_q) >= 12:
            self._ai_q.pop(0)
        self._ai_q.append((eid, frame, dev, reason))

    def _ai_worker(self) -> None:
        """串行处理：一条一条问，避免显存被多个请求同时占满。"""
        while not self._ai_stop.is_set():
            if not self._ai_q:
                self._ai_stop.wait(0.4)
                continue
            # 后端还在加载就先等着，不要把队列里的报警丢掉
            if not (self.vlm_server and self.vlm_server.state == "ready"):
                self._ai_stop.wait(1.0)
                continue
            eid, frame, dev, reason = self._ai_q.pop(0)
            try:
                r = self.ai.brain.ask(
                    frame, mode="behavior",
                    extra=build_extra(dev, None, rule=reason,
                                      time_text=time.strftime("%H:%M:%S")))
                if not r.get("ok") or not r.get("behavior"):
                    continue
                old = self.store.event(eid)
                if not old:
                    continue
                beh = r["behavior"]
                add = f"{beh}"
                if r.get("detail"):
                    add += f"（{r['detail']}）"
                if r.get("reason"):
                    add += f"｜依据：{r['reason']}"
                detail = (old["detail"] or "") + "；【AI 理解】" + add
                self.store.update_event(eid, detail=detail)
                old["detail"] = detail
                old["ai_desc"] = beh
                old["behavior"] = beh
                old["ai_detail"] = r.get("detail", "")
                old["reason"] = r.get("reason", "")
                # 首条推送里还没有 AI 的话，补推一条同 id 的更新，手机端覆盖原通知
                self._push_ai_update(old)
                if self.on_event:
                    self.on_event(old)
            except Exception as e:
                self._log(f"AI 描述补充失败：{e}", "warn")

    def _push_ai_update(self, ev: dict) -> None:
        """把 AI 后补的行为描述再推一次（同 id），让手机锁屏上看到的也是"当时在做什么"。"""
        try:
            if not (self.mqtt and self.mqtt.connected):
                return
            n = self.mqtt.publish_update(ev)
            if n:
                old_topics = []
                try:
                    old_topics = json.loads(ev.get("topics") or "[]")
                except Exception:
                    old_topics = []
                merged = list(dict.fromkeys(list(old_topics) + self.mqtt.last_topics()))
                self.store.update_event(
                    ev["id"], topics=json.dumps(merged, ensure_ascii=False),
                    pushed=int(ev.get("pushed") or 0) + n, push_ok=1)
        except Exception as e:
            self._log(f"AI 描述补推失败：{e}", "warn")

    def _visual(self, ev: dict) -> None:
        if self.on_alert:
            try:
                self.on_alert(ev)
            except Exception:
                pass

    def _on_command(self, topic: str, data: dict) -> None:
        """处理手机端下行命令：ack / mute / test。"""
        cmd = (data.get("cmd") or "").lower()
        if cmd == "ack" and data.get("id"):
            self.store.ack_event(int(data["id"]), data.get("by") or "mobile")
            self._log(f"移动端确认事件 #{data['id']}", "info")
        elif cmd == "mute":
            self.alarm.muted = bool(data.get("value", True))
            self._log(f"报警静音：{self.alarm.muted}", "warn")
        elif cmd == "test":
            self.test_alarm()

    def ask(self, q: str, use_llm: bool = True) -> dict:
        """问答入口（同步，调用方自建线程）：统计先行，模型润色。"""
        try:
            return self.asker.answer(q, use_llm=use_llm)
        except Exception as e:
            return {"ok": False, "q": q, "answer": f"问答出错：{e}", "base": "",
                    "facts": {}, "used_llm": False, "err": str(e), "ms": 0}

    def test_alarm(self, severity: str = "critical") -> None:
        """手动触发一条测试报警，便于现场联调。"""
        dev = (self.devices or [{"id": 0, "name": "测试通道"}])[0]
        st = self.streams.get(dev.get("id"))
        frame = st.snapshot() if st else None
        if frame is None:
            import numpy as np
            frame = np.zeros((720, 1280, 3), dtype="uint8")
            cv2.putText(frame, "CAMERA TEST", (420, 380), cv2.FONT_HERSHEY_SIMPLEX, 2,
                        (80, 200, 255), 4, cv2.LINE_AA)
        dets = []
        if self.detector and st is not None:
            dets = self.detector.infer(frame)
        fake = type("H", (), {})()
        fake.rule = {"id": 0, "name": "手动测试", "severity": severity,
                     "roles": ["admin", "security", "manager"],
                     "actions": {"sound": True, "visual": True, "mqtt": True, "record": False}}
        fake.reason = "手动测试报警"
        fake.severity = severity
        from .detector import Detection
        fake.det = dets[0] if dets else Detection(0, "person", 0.99, (100, 100, 400, 600))
        if st is not None:
            self._fire(dev, st, fake, frame, dets)
        else:
            self._fire(dev, None, fake, frame, dets)

    # ---------------------------------------------------------------- 心跳
    def _beat_loop(self) -> None:
        while self.running:
            try:
                online = sum(1 for s in self.streams.values() if s.status == "online")
                try:
                    cpu = psutil.cpu_percent(interval=None)
                except Exception:
                    cpu = 0.0
                self._stats["cpu"] = cpu
                self._stats["online"] = online
                self.mqtt.publish_status({
                    "online": online, "total": len(self.streams),
                    "events": self._stats["events"], "cpu": round(cpu, 1),
                    "infer": self._stats["infer"],
                })
            except Exception:
                pass
            self._check_offline()
            # 每 60 秒清理一次过期事件
            try:
                if int(time.time()) % 60 < 16:
                    days = int(self.cfg.get("storage", {}).get("keep_days", 30))
                    n = self.store.purge(days)
                    if n:
                        self._log(f"清理过期事件 {n} 条", "info")
            except Exception:
                pass
            time.sleep(15)

    # ---------------------------------------------------------------- 设备离线巡检
    def _check_offline(self) -> None:
        """视频流中断超过 60 秒，产生一条"设备离线"事件（同一设备只报一次）。"""
        now = time.time()
        for did, st in list(self.streams.items()):
            prev = self._prev_state.get(did)
            if prev == "online" and st.status == "offline":
                self._offline_at[did] = now
            if st.status == "online":
                self._offline_at.pop(did, None)
                self._offline_notified.discard(did)
            self._prev_state[did] = st.status
            t0 = self._offline_at.get(did)
            if t0 and (now - t0) > 60 and did not in self._offline_notified:
                self._offline_notified.add(did)
                dev = self._dev(did)
                if not dev:
                    continue
                from .detector import Detection
                hit = type("H", (), {})()
                hit.rule = {"id": -1, "name": "设备离线巡检", "severity": "warning",
                            "roles": ["admin", "maintainer"],
                            "actions": {"sound": False, "visual": True,
                                        "mqtt": True, "record": False}}
                hit.reason = "视频流中断"
                hit.severity = "warning"
                hit.det = Detection(0, "offline", 0.0, (0, 0, 0, 0))
                try:
                    self._fire(dev, st, hit, st.snapshot(), [])
                except Exception:
                    pass

    # ---------------------------------------------------------------- 查询
    def status(self) -> dict:
        online = sum(1 for s in self.streams.values() if s.status == "online")
        try:
            import time as _t
            from . import envcheck as _ec
            mq = self.cfg.get("mqtt", {}) or {}
            hp = (self.cfg.get("http", {}) or {}).get("port") or 8808
            need = (int(mq.get("port") or 1883), int(hp))
            # 只读缓存，别在状态接口里跑 netsh（会卡住 UI 线程）
            if _t.time() - _ec._FW_CACHE.get("ts", 0.0) < 20:
                opened = set(_ec._FW_CACHE.get("ports") or ())
                fw = {"blocked": [] if -1 in opened else [p for p in need if p not in opened],
                      "err": _ec._FW_CACHE.get("err", "")}
            else:
                fw = {"blocked": None, "err": "未扫描"}
        except Exception as e:
            fw = {"blocked": [], "err": str(e)}
        try:
            lt = time.localtime()
            t0 = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
            traffic = self.store.traffic_total(t0, time.time())
        except Exception:
            traffic = {}
        return {
            "online": online,
            "total": len(self.streams),
            "traffic_today": traffic,
            "mqtt": self.mqtt.connected,
            "mqtt_error": self.mqtt.last_error,
            "mqtt_pub": self.mqtt.counter,
            "cpu": round(self._stats.get("cpu", 0.0), 1),
            "infer": self._stats["infer"],
            "events": self._stats["events"],
            "fw": fw,
            "ip": self._local_ip,
            "api": self.api_base(),
            "broker": self.broker.stats() if self.broker else {},
            "model": (self.detector.info() if self.detector else {}),
        }
