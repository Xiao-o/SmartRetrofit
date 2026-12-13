"""SQLite 持久化：设备、规则、事件、系统设置。"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import DB_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS devices(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  ip TEXT NOT NULL,
  port INTEGER DEFAULT 554,
  protocol TEXT DEFAULT 'rtsp',
  rtsp_url TEXT,
  username TEXT DEFAULT '',
  password TEXT DEFAULT '',
  brand TEXT DEFAULT '',
  model TEXT DEFAULT '',
  channel TEXT DEFAULT '',
  group_name TEXT DEFAULT '默认分组',
  enabled INTEGER DEFAULT 1,
  detect INTEGER DEFAULT 1,
  alarm_classes TEXT DEFAULT '',
  plate_on INTEGER DEFAULT 1,
  speed_calib TEXT DEFAULT '',
  last_online TEXT DEFAULT '',
  last_error TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS rules(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  enabled INTEGER DEFAULT 1,
  device_ids TEXT DEFAULT '[]',
  classes TEXT DEFAULT '["person"]',
  severity TEXT DEFAULT 'warning',
  conf REAL DEFAULT 0.45,
  min_area REAL DEFAULT 0.0,
  zone TEXT DEFAULT '',
  line TEXT DEFAULT '',
  dwell INTEGER DEFAULT 0,
  cooldown INTEGER DEFAULT 60,
  weekdays TEXT DEFAULT '1,2,3,4,5,6,7',
  time_start TEXT DEFAULT '00:00',
  time_end TEXT DEFAULT '23:59',
  actions TEXT DEFAULT '{"sound":true,"visual":true,"mqtt":true,"record":true}',
  roles TEXT DEFAULT '["admin","security","manager"]',
  remark TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  ts_text TEXT NOT NULL,
  device_id INTEGER,
  device_name TEXT,
  rule_id INTEGER,
  rule_name TEXT,
  severity TEXT,
  obj_class TEXT,
  obj_label TEXT,
  conf REAL,
  bbox TEXT,
  snapshot TEXT,
  clip TEXT,
  detail TEXT,
  ack INTEGER DEFAULT 0,
  ack_by TEXT DEFAULT '',
  ack_at TEXT DEFAULT '',
  pushed INTEGER DEFAULT 0,
  topics TEXT DEFAULT '',
  push_ok INTEGER DEFAULT 0,
  alarm TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
-- 通行台账：每分钟每个点位每个类别有多少个"去重后的目标"。
-- 事件表只记"报警过的事"，回答"过去几个人、几辆车"必须靠这张表。
CREATE TABLE IF NOT EXISTS traffic(
  ts INTEGER NOT NULL,
  dev INTEGER DEFAULT 0,
  dev_name TEXT DEFAULT '',
  cls TEXT NOT NULL,
  n INTEGER DEFAULT 0,
  dir TEXT DEFAULT '',
  PRIMARY KEY(ts, dev, cls, dir)
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_sev ON events(severity);
CREATE INDEX IF NOT EXISTS idx_traffic_ts ON traffic(ts DESC);
"""


class Store:
    def __init__(self, path: Optional[Path] = None):
        self.path = str(path or DB_PATH)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
            self._migrate()

    def _migrate(self) -> None:
        """老版本数据库补字段，升级不丢历史事件/设备配置。"""
        adds = (("topics", "TEXT DEFAULT ''"),
                ("push_ok", "INTEGER DEFAULT 0"),
                ("alarm", "TEXT DEFAULT ''"),
                ("plate", "TEXT DEFAULT ''"),
                ("speed", "REAL DEFAULT 0"))
        try:
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(events)")}
        except Exception:
            cols = set()
        for name, ddl in adds:
            if name not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE events ADD COLUMN {name} {ddl}")
                except Exception:
                    pass
        # v1.4：每路视频流可单独指定触发报警的模型类别
        try:
            dcols = {r["name"] for r in self._conn.execute("PRAGMA table_info(devices)")}
            for name, ddl in (("alarm_classes", "TEXT DEFAULT ''"),
                              ("plate_on", "INTEGER DEFAULT 1"),
                              ("speed_calib", "TEXT DEFAULT ''")):
                if dcols and name not in dcols:
                    self._conn.execute(f"ALTER TABLE devices ADD COLUMN {name} {ddl}")
        except Exception:
            pass
        # v1.8：通行台账增加方向维度。旧表主键是 (ts,dev,cls)，无法放方向，
        # 需整体重建（历史行 dir 补 ''，计数不受影响，只是老数据"不分方向"）。
        try:
            tcols = {r["name"] for r in self._conn.execute("PRAGMA table_info(traffic)")}
            if tcols and "dir" not in tcols:
                self._conn.execute("ALTER TABLE traffic RENAME TO traffic_old")
                self._conn.execute(
                    "CREATE TABLE traffic("
                    "ts INTEGER NOT NULL, dev INTEGER DEFAULT 0, dev_name TEXT DEFAULT '',"
                    "cls TEXT NOT NULL, n INTEGER DEFAULT 0, dir TEXT DEFAULT '',"
                    "PRIMARY KEY(ts, dev, cls, dir))")
                self._conn.execute(
                    "INSERT INTO traffic(ts,dev,dev_name,cls,n,dir) "
                    "SELECT ts,dev,dev_name,cls,n,'' FROM traffic_old")
                self._conn.execute("DROP TABLE traffic_old")
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_traffic_ts ON traffic(ts DESC)")
        except Exception:
            pass
        self._conn.commit()

    # ---------- 通用 ----------
    def q(self, sql: str, args: tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            cur = self._conn.execute(sql, args)
            return cur.fetchall()

    def x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur.lastrowid or cur.rowcount

    # ---------- 设备 ----------
    @staticmethod
    def _dev_out(row) -> Dict[str, Any]:
        """设备行转字典，顺带把各类 JSON 字段解成 Python 对象。"""
        d = dict(row)
        v = d.get("alarm_classes")
        if isinstance(v, str):
            try:
                d["alarm_classes"] = json.loads(v) if v.strip() else []
            except Exception:
                d["alarm_classes"] = []
        elif v is None:
            d["alarm_classes"] = []
        if not isinstance(d["alarm_classes"], list):
            d["alarm_classes"] = []
        sc = d.get("speed_calib")
        if isinstance(sc, str):
            try:
                d["speed_calib"] = json.loads(sc) if sc.strip() else {}
            except Exception:
                d["speed_calib"] = {}
        elif not isinstance(sc, dict):
            d["speed_calib"] = {}
        d["plate_on"] = int(d.get("plate_on") or 0)
        return d

    @staticmethod
    def _val(v):
        if isinstance(v, (list, tuple, dict)):
            return json.dumps(list(v) if isinstance(v, tuple) else v, ensure_ascii=False)
        return v

    def add_device(self, d: Dict[str, Any]) -> int:
        cols = ("name", "ip", "port", "protocol", "rtsp_url", "username", "password",
                "brand", "model", "channel", "group_name", "enabled", "detect",
                "alarm_classes", "plate_on", "speed_calib")
        vals = []
        for c in cols:
            if c == "plate_on":                       # 默认开：现场几乎都要车牌
                vals.append(int(d.get(c, 1) if d.get(c) is not None else 1))
            elif c in ("port", "enabled", "detect"):
                vals.append(int(d.get(c, 0) or 0))
            else:
                vals.append(self._val(d.get(c, "")))
        return self.x(f"INSERT INTO devices({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                      tuple(vals))

    def update_device(self, did: int, d: Dict[str, Any]) -> None:
        keys = [k for k in d if k not in ("id", "created_at")]
        if not keys:
            return
        self.x(f"UPDATE devices SET {','.join(f'{k}=?' for k in keys)} WHERE id=?",
               tuple(self._val(d[k]) for k in keys) + (did,))

    def delete_device(self, did: int) -> None:
        self.x("DELETE FROM devices WHERE id=?", (did,))

    def devices(self, only_enabled: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM devices" + (" WHERE enabled=1" if only_enabled else "") + " ORDER BY id"
        return [self._dev_out(r) for r in self.q(sql)]

    def device(self, did: int) -> Optional[Dict[str, Any]]:
        r = self.q("SELECT * FROM devices WHERE id=?", (did,))
        return self._dev_out(r[0]) if r else None

    # ---------- 规则 ----------
    def add_rule(self, r: Dict[str, Any]) -> int:
        cols = ("name", "enabled", "device_ids", "classes", "severity", "conf", "min_area",
                "zone", "line", "dwell", "cooldown", "weekdays", "time_start", "time_end",
                "actions", "roles", "remark")
        vals = []
        for c in cols:
            v = r.get(c, "")
            if isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False, default=str)
            vals.append(v)
        return self.x(f"INSERT INTO rules({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                      tuple(vals))

    def update_rule(self, rid: int, r: Dict[str, Any]) -> None:
        keys = [k for k in r if k not in ("id", "created_at")]
        vals = []
        for k in keys:
            v = r[k]
            if isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False, default=str)
            vals.append(v)
        self.x(f"UPDATE rules SET {','.join(f'{k}=?' for k in keys)} WHERE id=?", tuple(vals) + (rid,))

    def delete_rule(self, rid: int) -> None:
        self.x("DELETE FROM rules WHERE id=?", (rid,))

    def rules(self, only_enabled: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM rules" + (" WHERE enabled=1" if only_enabled else "") + " ORDER BY id"
        out = []
        for r in self.q(sql):
            d = dict(r)
            for k, dv in (("device_ids", []), ("classes", []), ("actions", {}), ("roles", [])):
                try:
                    d[k] = json.loads(d.get(k) or json.dumps(dv))
                except Exception:
                    d[k] = dv
            out.append(d)
        return out

    # ---------- 事件 ----------
    def add_event(self, e: Dict[str, Any]) -> int:
        cols = ("ts", "ts_text", "device_id", "device_name", "rule_id", "rule_name", "severity",
                "obj_class", "obj_label", "conf", "bbox", "snapshot", "clip", "detail", "pushed",
                "topics", "push_ok", "alarm", "plate", "speed")
        vals = []
        for c in cols:
            v = e.get(c, "")
            if isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False, default=str)
            vals.append(v)
        return self.x(f"INSERT INTO events({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                      tuple(vals))

    def update_event(self, eid: int, **kw) -> None:
        if not kw:
            return
        self.x(f"UPDATE events SET {','.join(f'{k}=?' for k in kw)} WHERE id=?",
               tuple(kw.values()) + (eid,))

    def events(self, limit: int = 200, severity: str = "", keyword: str = "",
               only_unack: bool = False, device_id: int = 0, since: float = 0.0,
               only_pushed: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM events WHERE 1=1"
        args: list = []
        if severity:
            sql += " AND severity=?"
            args.append(severity)
        if only_unack:
            sql += " AND ack=0"
        if device_id:
            sql += " AND device_id=?"
            args.append(int(device_id))
        if since:
            sql += " AND ts>=?"
            args.append(float(since))
        if only_pushed:
            sql += " AND push_ok=1"
        if keyword:
            sql += " AND (device_name LIKE ? OR rule_name LIKE ? OR obj_label LIKE ? OR detail LIKE ?)"
            args += [f"%{keyword}%"] * 4
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(int(limit))
        return [dict(r) for r in self.q(sql, tuple(args))]

    def clear_events(self, before: float = 0.0) -> int:
        """清空触发日志（before=0 表示全清），返回删除条数。"""
        if before:
            rows = self.q("SELECT id, snapshot FROM events WHERE ts<?", (before,))
            self.x("DELETE FROM events WHERE ts<?", (before,))
        else:
            rows = self.q("SELECT id, snapshot FROM events")
            self.x("DELETE FROM events")
        for r in rows:
            if r["snapshot"]:
                try:
                    Path(r["snapshot"]).unlink(missing_ok=True)
                except Exception:
                    pass
        return len(rows)

    def event(self, eid: int) -> Optional[Dict[str, Any]]:
        r = self.q("SELECT * FROM events WHERE id=?", (eid,))
        return dict(r[0]) if r else None

    def ack_event(self, eid: int, by: str = "operator") -> None:
        self.x("UPDATE events SET ack=1, ack_by=?, ack_at=? WHERE id=?",
               (by, time.strftime("%Y-%m-%d %H:%M:%S"), eid))

    def stats_today(self) -> Dict[str, int]:
        t0 = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        rows = self.q("SELECT severity, COUNT(*) c FROM events WHERE ts>=? GROUP BY severity", (t0,))
        out = {k: 0 for k in ("critical", "warning", "info")}
        for r in rows:
            out[r["severity"]] = r["c"]
        out["total"] = sum(out.values())
        out["unack"] = int(self.q("SELECT COUNT(*) c FROM events WHERE ack=0")[0]["c"])
        return out

    def purge(self, keep_days: int) -> int:
        if keep_days <= 0:
            return 0
        limit = time.time() - keep_days * 86400
        rows = self.q("SELECT id, snapshot FROM events WHERE ts<?", (limit,))
        for r in rows:
            if r["snapshot"]:
                try:
                    Path(r["snapshot"]).unlink(missing_ok=True)
                except Exception:
                    pass
        self.x("DELETE FROM events WHERE ts<?", (limit,))
        # 台账跟着一起清，防止库无限长；保留天数至少 30 天，方便回顾月度通行量
        self.x("DELETE FROM traffic WHERE ts<?", (time.time() - max(keep_days, 30) * 86400,))
        return len(rows)

    # ---------- 通行台账 ----------
    def bump_traffic(self, bucket: int, dev: int, dev_name: str, cls: str,
                     n: int = 1) -> None:
        """往某个分钟桶里累加计数（同一目标只会在出现时记一次）。"""
        self.x("INSERT INTO traffic(ts,dev,dev_name,cls,n,dir) VALUES(?,?,?,?,?,'') "
               "ON CONFLICT(ts,dev,cls,dir) DO UPDATE SET n=n+excluded.n, "
               "dev_name=excluded.dev_name",
               (int(bucket), int(dev), dev_name or "", str(cls), int(n)))

    def bump_traffic_dir(self, bucket: int, dev: int, dev_name: str, cls: str,
                         direction: str = "in", n: int = 1) -> None:
        """带方向的通行计数（v1.8）。direction: 'in' / 'out'。

        方向作为一个独立维度写进台账，因此按 (ts,dev,cls,dir) 去重；
        dir='' 的老数据仍走原 bump_traffic，互不干扰。
        """
        d = str(direction or "in")
        self.x("INSERT INTO traffic(ts,dev,dev_name,cls,n,dir) VALUES(?,?,?,?,?,?) "
               "ON CONFLICT(ts,dev,cls,dir) DO UPDATE SET n=n+excluded.n, "
               "dev_name=excluded.dev_name",
               (int(bucket), int(dev), dev_name or "", str(cls), int(n), d))

    def traffic_dir(self, t0: float, t1: float, dev: int = 0) -> Dict[str, Dict[str, int]]:
        """统计 [t0,t1) 内每类别、每方向（in/out）的通行数。"""
        sql = ("SELECT cls, dir, SUM(n) n FROM traffic "
               "WHERE ts>=? AND ts<?")
        args: list = [int(t0), int(t1)]
        if dev:
            sql += " AND dev=?"
            args.append(int(dev))
        sql += " GROUP BY cls, dir"
        out: Dict[str, Dict[str, int]] = {}
        for r in self.q(sql, tuple(args)):
            c = r["cls"]
            d = r["dir"] or "in"
            out.setdefault(c, {"in": 0, "out": 0})
            out[c][d] = int(r["n"] or 0)
        return out

    def traffic(self, t0: float, t1: float, dev: int = 0) -> List[Dict[str, Any]]:
        """统计 [t0, t1) 内每类别、每点位的通行数。"""
        sql = ("SELECT dev, dev_name, cls, SUM(n) n FROM traffic "
               "WHERE ts>=? AND ts<?")
        args: list = [int(t0), int(t1)]
        if dev:
            sql += " AND dev=?"
            args.append(int(dev))
        sql += " GROUP BY dev, cls ORDER BY n DESC"
        return [dict(r) for r in self.q(sql, tuple(args))]

    def traffic_total(self, t0: float, t1: float, dev: int = 0) -> Dict[str, int]:
        sql = "SELECT cls, SUM(n) n FROM traffic WHERE ts>=? AND ts<?"
        args: list = [int(t0), int(t1)]
        if dev:
            sql += " AND dev=?"
            args.append(int(dev))
        sql += " GROUP BY cls"
        return {r["cls"]: int(r["n"] or 0) for r in self.q(sql, tuple(args))}

    def traffic_since(self, t0: float) -> float:
        """台账里最早一条记录的时间（用来判断"这个时段到底有没有计数数据"）。"""
        r = self.q("SELECT MIN(ts) m FROM traffic WHERE ts>=?", (int(t0),))
        return float(r[0]["m"]) if r and r[0]["m"] else 0.0

    # ---------- 设置 ----------
    def get(self, key: str, default: Any = None) -> Any:
        r = self.q("SELECT value FROM settings WHERE key=?", (key,))
        if not r:
            return default
        try:
            return json.loads(r[0]["value"])
        except Exception:
            return r[0]["value"]

    def put(self, key: str, value: Any) -> None:
        self.x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=?",
               (key, json.dumps(value, ensure_ascii=False, default=str), json.dumps(value, ensure_ascii=False, default=str)))

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
