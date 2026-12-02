"""离屏渲染挂件的三种状态，生成文档截图（不需要真的弹窗口）。

用法：
    python examples\\render_widget_preview.py docs\\screenshots\\widget.png

需要可选依赖 PyQt6；素材优先用包内 assets/spark.png，可用 --asset 覆盖。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    parser = argparse.ArgumentParser(description="渲染火花挂件三态预览图")
    parser.add_argument("out", help="输出 PNG 路径")
    parser.add_argument("--asset", default=None, help="自定义素材图")
    parser.add_argument("--cell", type=int, default=240, help="单格边长（默认 240）")
    args = parser.parse_args()

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QColor, QFont, QImage, QPainter
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        print("需要 PyQt6：pip install PyQt6")
        return 1

    from wecom_triage.flame import fill_ratio, state_of
    from wecom_triage.widget_qt import make_painter

    app = QApplication.instance() or QApplication([])

    # PyQt6 的 wheel 不带字体目录，offscreen 下字体库是空的；
    # 手动注册系统字体，否则标签会画成方块。
    from PyQt6.QtGui import QFontDatabase

    if not QFontDatabase.families():
        for candidate in (r"C:\Windows\Fonts\msyh.ttc",
                          r"C:\Windows\Fonts\simhei.ttf",
                          "/System/Library/Fonts/PingFang.ttc",
                          "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            if os.path.isfile(candidate):
                QFontDatabase.addApplicationFont(candidate)
    cell_w = args.cell
    cell_h = int(cell_w * 1.18)
    label_h = 36
    states = [(0, "没有未读：只有轮廓，中间透明"),
              (2, "少量未读：暗"),
              (6, "较多未读：变亮"),
              (10, "填满：开始燃烧")]
    capacity = 10

    canvas = QImage(cell_w * len(states), cell_h + label_h, QImage.Format.Format_ARGB32)
    canvas.fill(QColor("#f6f7f9"))
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    font = QFont("Microsoft YaHei", 9)

    for index, (unread, caption) in enumerate(states):
        flame = make_painter(cell_w, cell_h, args.asset)
        x = index * cell_w
        painter.save()
        painter.translate(x, 0)
        flame.paint(painter, fill_ratio(unread, capacity), 0.18,
                    state_of(unread, capacity), unread, False)
        painter.restore()
        painter.setFont(font)
        painter.setPen(QColor("#3b4252"))
        painter.drawText(QRectF(x, cell_h + 2, cell_w, label_h),
                         Qt.AlignmentFlag.AlignCenter, caption)

    painter.end()
    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    canvas.save(args.out)
    print(f"已生成 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
