"""可自由拖拽列宽 / 行高的表格。

QTableWidget 默认把列宽设成 Fixed 之后就没法手工拖动，行高也锁在默认值上，
实际用起来"想看看完整那行内容"只能改代码。这里统一换成一个子类：

* 每一列的宽都能拖表头边界改；
* 左侧显示一条窄行号，拖动行号之间的边界即可改行高（双击边界可单独复位某行）；
* 用户没拖过之前，最后一列自动吃掉右侧空白，窗口变化也跟着撑，不会留白条。
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QTableWidget

MIN_COL_W = 40
MIN_ROW_H = 22


class TableX(QTableWidget):
    """列宽、行高全部可手工拖拽的表格。"""

    ROW_NUM_W = 34

    def __init__(self, rows: int = 0, cols: int = 0, parent=None):
        super().__init__(rows, cols, parent)
        self._prog = False          # 正在程序化设宽（此时不算"用户拖过"）
        self._user_sized = False    # 用户是否手工调过列宽
        self._absorb = -1           # 由哪一列吃掉右侧空白（-1 表示最后一列）
        self._auto_row = False      # 是否按内容自动定行高（文字多的表打开）

        hh = self.horizontalHeader()
        hh.setMinimumSectionSize(MIN_COL_W)
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setHighlightSections(False)
        hh.sectionResized.connect(self._on_h_resized)
        hh.setToolTip("拖动列标题之间的边界可调整列宽；双击边界自动适应内容")

        vh = self.verticalHeader()
        vh.setVisible(True)
        vh.setFixedWidth(self.ROW_NUM_W)
        vh.setMinimumSectionSize(MIN_ROW_H)
        vh.setSectionResizeMode(QHeaderView.Interactive)
        vh.setDefaultAlignment(Qt.AlignCenter)
        vh.sectionResized.connect(self._on_v_resized)
        vh.setToolTip("拖动行号之间的边界可调整行高；双击边界按内容自动定高")

        self.horizontalHeader().setSectionsClickable(True)
        self.setWordWrap(True)
        self.setCornerButtonEnabled(False)

    # ------------------------------------------------------------ 外部接口
    def set_widths(self, widths) -> None:
        """批量设默认列宽：传 dict 或 list。设完让最后一列补满空白。"""
        pairs = widths.items() if isinstance(widths, dict) else enumerate(widths)
        self._prog = True
        for i, w in pairs:
            if 0 <= int(i) < self.columnCount():
                self.setColumnWidth(int(i), int(w))
        self._prog = False
        self._fill_tail()

    def set_row_heights(self, heights) -> None:
        """按行号批量设行高。"""
        pairs = heights.items() if isinstance(heights, dict) else enumerate(heights)
        for i, h in pairs:
            if 0 <= int(i) < self.rowCount():
                self.setRowHeight(int(i), int(h))

    def set_auto_row_height(self, on: bool = True) -> None:
        """按内容自动定行高：适合详情可能折成好几行的表。"""
        self._auto_row = bool(on)
        if self._auto_row:
            self.resizeRowsToContents()

    def set_absorb(self, col: int) -> None:
        """指定由哪一列吃掉右侧空白，默认最后一列。"""
        self._absorb = int(col)
        self._fill_tail()

    def fill_tail(self) -> None:
        """重新让最后一列补满右侧空白（用户手工拖过列宽后不再自动补）。"""
        self._fill_tail()

    # ------------------------------------------------------------ 内部
    def _on_h_resized(self, *_) -> None:
        if not self._prog:
            self._user_sized = True

    def _on_v_resized(self, *_) -> None:
        # 行高拖过就按用户设的来，但不要把行压到看不见文字
        pass

    def _fill_tail(self) -> None:
        n = self.columnCount()
        if n == 0 or self._user_sized:
            return
        avail = self.viewport().width()
        if avail <= 0:
            return
        total = sum(self.columnWidth(i) for i in range(n))
        if total == avail:
            return
        idx = self._absorb if 0 <= self._absorb < n else n - 1
        new = self.columnWidth(idx) + (avail - total)
        # 既要能撑满，也要能收窄：默认列宽按设计稿给的，窗口比设计稿窄时
        # 光靠"扩不出就出滚动条"会让底部横条一直挂着，很难看。
        if new < MIN_COL_W:
            return
        self._prog = True
        self.setColumnWidth(idx, new)
        self._prog = False

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fill_tail()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self._auto_row:
            self.resizeRowsToContents()
