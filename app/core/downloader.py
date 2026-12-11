# -*- coding: utf-8 -*-
"""分块 + 断点续传下载器。

为什么不用一条流硬拉
------------------
现场网络两种极端：要么 2 MB/s 以上（20 分钟下完），要么 200 KB/s 还老断。
单流断在第 80% 就得从头再来，2.4 GB 根本下不完。所以这里：

- 按 8 MB 切块，4 线程并行拉，各自 seek 写自己那一段；
- 已完成的块索引落在 `xxx.part.json`，中断后重开只补缺的块；
- 服务器不支持 Range（回 200 而不是 206）时自动退回单流覆盖写；
- 每块 4 次重试，整块失败才判失败，不牵连已下好的部分。

线程与 UI 的边界
--------------
本模块不依赖 Qt：进度写在 `done_bytes / speed / state` 上，界面用定时器
轮询即可，避免跨线程信号在打包环境里的偶发丢失。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import List, Optional

CHUNK = 8 << 20          # 8 MB
THREADS = 4
UA = "SmartRetrofit/1.7.4 (Windows)"

_SESS_LOCK = threading.Lock()


def make_session():
    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    s.trust_env = True          # 跟随系统/环境变量代理，现场常靠公司代理出网
    return s


def human(n: float) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def eta(remain: float, speed: float) -> str:
    if speed <= 1 or remain <= 0:
        return "—"
    s = int(remain / speed)
    if s < 60:
        return f"{s} 秒"
    if s < 3600:
        return f"{s // 60} 分 {s % 60} 秒"
    return f"{s // 3600} 小时 {(s % 3600) // 60} 分"


class Downloader:
    """单文件下载器。start() 后由后台线程推进，调用方可随时读状态。"""

    def __init__(self, urls: List[str], dest: Path, size: int = 0,
                 sha256: str = "", threads: int = THREADS, chunk: int = CHUNK,
                 label: str = ""):
        self.urls = [u for u in urls if u]
        self.dest = Path(dest)
        self.part = Path(str(self.dest) + ".part")
        self.meta = Path(str(self.dest) + ".part.json")
        self.total = int(size or 0)
        self.sha256 = (sha256 or "").lower()
        self.threads = max(1, min(int(threads), 8))
        self.chunk = max(1 << 20, int(chunk))
        self.label = label or self.dest.name

        self.state = "idle"      # idle | running | paused | verifying | done | failed | canceled
        self.err = ""
        self.done_bytes = 0
        self.speed = 0.0          # 字节/秒
        self.url_used = ""

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._done_chunks: set = set()
        self._nchunks = 0
        self._win: List[tuple] = []      # (ts, bytes) 用于算速度
        self._thr: Optional[threading.Thread] = None

    # ---------------- 对外 ----------------
    @property
    def progress(self) -> float:
        if not self.total:
            return 0.0
        return min(100.0, self.done_bytes * 100.0 / self.total)

    @property
    def remain(self) -> int:
        return max(0, self.total - self.done_bytes)

    def start(self) -> None:
        if self.state == "running":
            return
        self._stop.clear()
        self._pause.clear()
        self.state = "running"
        self.err = ""
        self._thr = threading.Thread(target=self._run, daemon=True)
        self._thr.start()

    def pause(self) -> None:
        if self.state == "running":
            self._pause.set()
            self._stop.set()
            self.state = "paused"

    def cancel(self) -> None:
        self._stop.set()
        self._pause.clear()
        if self.state in ("running", "paused", "verifying"):
            self.state = "canceled"

    def discard(self) -> None:
        """删掉半截文件与记录（用户点"重新下载"时用）。"""
        self.cancel()
        for p in (self.part, self.meta):
            try:
                p.unlink()
            except Exception:
                pass
        self._done_chunks.clear()
        self.done_bytes = 0

    # ---------------- 内部 ----------------
    def _add(self, n: int) -> None:
        with self._lock:
            self.done_bytes += n
            # 速度按"最近 4 秒内累计字节的差 / 实际跨度"算。
            # 直接用每份样本的字节数除以样本间隔，会在同一毫秒涌入多个
            # 分块时把间隔算成 0，速度瞬间飙到几百万 MB/s。
            now = time.time()
            self._win.append((now, self.done_bytes))
            cut = now - 4.0
            self._win = [(t, b) for t, b in self._win if t >= cut]
            if len(self._win) >= 2:
                span = self._win[-1][0] - self._win[0][0]
                if span >= 0.8:
                    self.speed = (self._win[-1][1] - self._win[0][1]) / span

    def _load_meta(self) -> None:
        self._done_chunks = set()
        try:
            d = json.loads(self.meta.read_text(encoding="utf-8"))
            if int(d.get("size") or 0) == self.total and d.get("url"):
                self._done_chunks = {int(x) for x in d.get("done") or []}
                self.url_used = d["url"]
        except Exception:
            pass
        self.done_bytes = sum(self._chunk_size(i) for i in self._done_chunks)

    def _save_meta(self, url: str) -> None:
        try:
            self.meta.write_text(json.dumps(
                {"url": url, "size": self.total,
                 "done": sorted(self._done_chunks)}, ensure_ascii=False),
                encoding="utf-8")
        except Exception:
            pass

    def _chunk_size(self, idx: int) -> int:
        s = idx * self.chunk
        return max(0, min(self.chunk, self.total - s))

    def _probe(self, sess, url: str):
        """返回 (size, accept_ranges)。拿不到大小返回 (0, False)。"""
        try:
            r = sess.get(url, headers={"Range": "bytes=0-0"}, stream=True, timeout=(15, 30))
            if r.status_code == 206:
                cr = r.headers.get("Content-Range") or ""
                total = 0
                if "/" in cr:
                    try:
                        total = int(cr.rsplit("/", 1)[-1])
                    except Exception:
                        total = 0
                r.close()
                return total, True
            if r.status_code == 200:
                cl = int(r.headers.get("Content-Length") or 0)
                r.close()
                return cl, False
            r.close()
            return 0, False
        except Exception:
            return 0, False

    def _run(self) -> None:
        try:
            import requests  # noqa: F401
        except Exception as e:
            self.state, self.err = "failed", f"缺少网络组件 requests：{e}"
            return

        # 选一个能连上的源：探测大小顺带确认可用性
        sess = make_session()
        url, size, ranged = "", 0, False
        last = ""
        for u in self.urls:
            s, rg = self._probe(sess, u)
            if s:
                url, size, ranged = u, s, rg
                break
            last = u
        if not url:
            self.state = "failed"
            self.err = (f"所有下载源都连不上（共 {len(self.urls)} 个）。"
                        "请确认能打开 modelscope.cn；公司网络若需代理，"
                        "请先设置系统代理再重试，或把安装包带到有网的机器上补下。")
            return
        self.url_used = url
        if not self.total:
            self.total = size
        if self.total and size and abs(size - self.total) > 1024:
            # 已知大小与服务器不一致：以服务器为准，避免死等
            self.total = size

        try:
            self.dest.parent.mkdir(parents=True, exist_ok=True)
            free = 0
            try:
                import shutil
                free = shutil.disk_usage(str(self.dest.parent)).free
            except Exception:
                pass
            if free and free < self.total * 1.02:
                self.state = "failed"
                self.err = (f"磁盘空间不足：需要约 {human(self.total)}，"
                            f"{self.dest.parent} 只剩 {human(free)}")
                return

            if ranged:
                self._download_ranged(sess, url)
            else:
                self._download_stream(sess, url)
        except Exception as e:
            if self.state not in ("canceled", "paused"):
                self.state = "failed"
                self.err = f"{type(e).__name__}: {e}"

    # ---- 单流（服务器不支持 Range 时的兜底）----
    def _download_stream(self, sess, url: str) -> None:
        self.done_bytes = 0
        with open(self.part, "wb") as f:
            r = sess.get(url, stream=True, timeout=(20, 120))
            r.raise_for_status()
            for buf in r.iter_content(1 << 20):
                if self._stop.is_set():
                    self.state = "paused" if self._pause.is_set() else "canceled"
                    return
                if not buf:
                    continue
                f.write(buf)
                self._add(len(buf))
        self._finalize()

    # ---- 分块并行 ----
    def _download_ranged(self, sess, url: str) -> None:
        self._nchunks = (self.total + self.chunk - 1) // self.chunk
        # 半截文件：长度不对就重建
        need_new = True
        try:
            if self.part.exists() and self.part.stat().st_size == self.total:
                need_new = False
        except Exception:
            pass
        if need_new:
            with open(self.part, "wb") as f:
                f.truncate(self.total)
            self._done_chunks.clear()
        self._load_meta()
        todo = [i for i in range(self._nchunks) if i not in self._done_chunks]
        if not todo:
            self._finalize()
            return

        q = list(todo)
        qlock = threading.Lock()
        fails: List[str] = []
        flak = threading.Lock()

        def worker():
            s = make_session()
            while not self._stop.is_set():
                with qlock:
                    if not q:
                        return
                    idx = q.pop(0)
                start = idx * self.chunk
                end = start + self._chunk_size(idx) - 1
                ok = False
                err = ""
                for attempt in range(4):
                    if self._stop.is_set():
                        return
                    try:
                        r = s.get(url, headers={"Range": f"bytes={start}-{end}"},
                                  stream=True, timeout=(20, 60))
                        if r.status_code != 206:
                            err = f"HTTP {r.status_code}"
                            r.close()
                            raise RuntimeError(err)
                        got = 0
                        with open(self.part, "r+b") as f:
                            f.seek(start)
                            for buf in r.iter_content(1 << 18):
                                if self._stop.is_set():
                                    r.close()
                                    return
                                if not buf:
                                    continue
                                f.write(buf)
                                got += len(buf)
                                self._add(len(buf))
                        want = end - start + 1
                        if got != want:
                            # 少收了字节：这段不可信，回退已记账的进度再重试
                            self._add(-got)
                            err = f"只收到 {got}/{want} 字节"
                            raise RuntimeError(err)
                        ok = True
                        break
                    except Exception as e:
                        err = f"{type(e).__name__}: {e}" if not err else err
                        time.sleep(0.8 * (attempt + 1))
                if ok:
                    with self._lock:
                        self._done_chunks.add(idx)
                    self._save_meta(url)
                else:
                    with flak:
                        fails.append(err or "未知错误")
                    return

        ths = [threading.Thread(target=worker, daemon=True) for _ in range(self.threads)]
        for t in ths:
            t.start()
        while any(t.is_alive() for t in ths):
            if self._stop.is_set():
                break
            time.sleep(0.2)
        if self._stop.is_set():
            self.state = "paused" if self._pause.is_set() else "canceled"
            return
        if fails:
            self.state = "failed"
            self.err = (f"有 {len(fails)} 个分块下载失败：{fails[0]}"
                        f"（已下 {human(self.done_bytes)}，续传时会跳过）")
            return
        self._finalize()

    # ---- 收尾：校验 + 改名 ----
    def _finalize(self) -> None:
        self.state = "verifying"
        try:
            if self.total and self.part.stat().st_size != self.total:
                raise RuntimeError(f"文件大小不符：{self.part.stat().st_size} != {self.total}")
            if self.sha256:
                h = hashlib.sha256()
                with open(self.part, "rb") as f:
                    while True:
                        b = f.read(16 << 20)
                        if not b:
                            break
                        h.update(b)
                if h.hexdigest() != self.sha256:
                    raise RuntimeError("校验值与官方不一致，文件可能在传输中损坏")
            if self.dest.exists():
                try:
                    self.dest.unlink()
                except Exception:
                    pass
            os.replace(self.part, self.dest)
            try:
                self.meta.unlink()
            except Exception:
                pass
            self.done_bytes = self.total
            self.state = "done"
        except Exception as e:
            self.state = "failed"
            self.err = str(e)
