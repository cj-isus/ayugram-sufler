"""Build the ordinary, single-file .plugin consumed by AyuGram Full's Android engine."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ROOT / "android" / "plugin_ui.py",
    ROOT / "android" / "sheet.py",
    ROOT / "android" / "progress.py",
    ROOT / "android" / "composer_actions.py",
    ROOT / "android" / "composer_button.py",
    ROOT / "android" / "preferences.py",
    ROOT / "android" / "reply_styles.py",
    ROOT / "android" / "conversation.py",
    ROOT / "android" / "history.py",
    ROOT / "android" / "history_ui.py",
    ROOT / "android" / "session_transport.py",
    ROOT / "android" / "recommendation.py",
    ROOT / "android" / "chat_memory.py",
    ROOT / "android" / "quick_reply.py",
    ROOT / "android" / "draft_actions.py",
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
