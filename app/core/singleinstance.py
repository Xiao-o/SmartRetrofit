"""单实例控制：同一台机器只允许跑一个本程序。

为什么要做这件事：
    现场双击图标时，用户常连点几下或从快捷方式、任务栏、桌面各点一次，
    结果开出好几个进程。这些进程共用同一个 SQLite 库和 config.json，
    会互相覆盖配置、抢占 8808 端口、重复推送报警，托盘里也堆一堆图标。

做法：
    用 QLocalServer（Windows 下是命名管道）占一个名字。
      · 抢到名字 → 我是唯一实例，继续启动；
      · 抢不到   → 说明已有实例在跑，连上去发一句 "show"，
                  让对方把自己的主窗口从托盘/最小化状态捞回前台，然后自己退出。
    走 Qt 自己的通道而不是 Win32 API，是因为关闭按钮是"隐藏到托盘"（hide()），
    从外部进程调 ShowWindow 只能显示原生窗口，Qt 内部仍认为是隐藏的，
    界面上就会处于半死状态；让原实例自己 showNormal() 才干净。
"""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

# 名字带上产品线，避免和同机其他程序的管道撞名
PIPE_NAME = "CamSys.SmartRetrofit.SingleInstance.v1"

_MSG_SHOW = b"show\n"


class SingleInstance(QObject):
    """持有 QLocalServer；收到别的实例的请求时发 activated 信号。"""

    activated = Signal()

    def __init__(self, name: str = PIPE_NAME, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._name = name
        self._server: QLocalServer | None = None
        self._pending = False      # 窗口还没建好就先收到请求时，记下来补发
        self._last_emit = 0.0

    # ------------------------------------------------------------ 启动
    def start(self) -> bool:
        """返回 True 表示自己是唯一实例；False 表示已有实例在跑（已叫醒）。"""
        # 先尝试叫醒已有实例。多试几轮：对方可能刚启动、管道还没建好
        for _ in range(12):
            if self._notify_existing():
                return False
            srv = QLocalServer(self)
            srv.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
            if srv.listen(self._name):
                srv.newConnection.connect(self._on_connection)
                self._server = srv
                return True
            # 端口被占但连不上：可能是上次异常退出留下的同名管道
            QLocalServer.removeServer(self._name)
            self._sleep(120)
        return False

    def _notify_existing(self) -> bool:
        sock = QLocalSocket()
        sock.connectToServer(self._name)
        if not sock.waitForConnected(250):
            sock.abort()
            return False
        try:
            sock.write(_MSG_SHOW)
            sock.flush()
            sock.waitForBytesWritten(400)
            sock.disconnectFromServer()
            if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
                sock.waitForDisconnected(200)
        except Exception:
            pass
        finally:
            sock.abort()
            sock.deleteLater()
        return True

    @staticmethod
    def _sleep(ms: int) -> None:
        from PySide6.QtCore import QThread
        QThread.msleep(ms)

    # ------------------------------------------------------------ 收消息
    def _on_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            conn.readyRead.connect(lambda c=conn: self._consume(c))
            conn.disconnected.connect(conn.deleteLater)
            # 对方可能只连不发，1 秒后按"叫醒"处理也不亏
            self._request()

    def _consume(self, conn) -> None:
        try:
            data = bytes(conn.readAll())
        except Exception:
            data = b""
        if not data or _MSG_SHOW in data:
            self._request()

    def _request(self) -> None:
        # 一次连接会先后触发 newConnection 和 readyRead，抖一下避免窗口被连抛两次
        now = time.monotonic()
        if now - self._last_emit < 0.5:
            return
        self._last_emit = now
        self._pending = True
        self.activated.emit()

    # ------------------------------------------------------------ 取用
    def take_pending(self) -> bool:
        """取走"启动期间收到的叫醒请求"，用于窗口建好之后补一次。"""
        p, self._pending = self._pending, False
        return p

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            self._server = None
