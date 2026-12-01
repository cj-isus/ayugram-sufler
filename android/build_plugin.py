"""Build the ordinary, single-file .plugin consumed by AyuGram Full's Android engine."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ROOT / "android" / "plugin_ui.py",
    ROOT / "runtime" / "assistant_core.py",
    ROOT / "android" / "plugin_plan.py",
)
PACKAGE = ROOT / "output" / "ayugram" / "sufler.plugin"


def build():
    source = "\n\n\n".join(path.read_text(encoding="utf-8").strip() for path in SOURCES) + "\n"
    compile(source, PACKAGE.name, "exec")
    PACKAGE.parent.mkdir(parents=True, exist_ok=True)
    PACKAGE.write_bytes(source.encode("utf-8"))
    return PACKAGE


if __name__ == "__main__":
    print(build())
