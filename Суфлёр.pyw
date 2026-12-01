"""Double-click launcher for the local Windows trial window."""

import sys
from pathlib import Path


def launch():
    sys.path.insert(0, str(Path(__file__).resolve().parent / "runtime"))
    from assistant_window import main
    main()


if __name__ == "__main__":
    try:
        launch()
    except Exception as exc:
        # Also works if this Python installation lacks Tk itself.
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None,
            "Не удалось открыть Суфлёр. Проверьте, что установлен Python с Tcl/Tk "
            "и рядом с файлом запуска находится папка runtime.\n\n" + str(exc),
            "Суфлёр", 0x10,
        )
