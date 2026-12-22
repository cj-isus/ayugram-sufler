"""Check a single-file exteraGram Python plugin without executing it or accessing a phone.

Optional --apk reads the arm64 SDK module list and version from an AyuGram Full APK.
Optional --stubs reads the official stubs.zip for the SDK release being targeted.
"""

import argparse
import ast
import hashlib
import io
import json
import operator
from pathlib import Path
import re
import sys
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parents[1]
METADATA = {"__id__", "__name__", "__version__", "__app_version__", "__sdk_version__",
            "__description__", "__author__", "__category__", "__icon__", "__requirements__"}
LOCAL_MODULES = {"plugin_plan", "plugin_core", "plugin_ui", "sheet", "conversation", "preferences", "assistant_core", "style_profile",
                 "plan_client", "assistant_window", "runtime", "reply_styles", "history", "history_ui", "composer_button",
                 "chat_memory", "quick_reply", "draft_actions", "session_transport", "progress", "recommendation",
                 "composer_actions"}
SDK_ROOTS = {"base_plugin", "plugin_settings", "android_utils", "client_utils", "file_utils",
             "ui", "hook_utils", "extera_utils", "elyxcore", "markdown_utils", "intents", "log_utils"}
COMPARISONS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt, "==": operator.eq}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def module_name(filename):
    parts = filename.rsplit(".", 1)[0].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def read_abi(apk):
    with ZipFile(apk) as outer:
        version = outer.read("assets/plugins_pysdk/v.txt").decode("ascii").strip()
        sdk = outer.read("assets/plugins_pysdk/sdk-arm64-v8a.zip")
    with ZipFile(io.BytesIO(sdk)) as archive:
        modules = {module_name(p) for p in archive.namelist() if p.endswith((".so", ".py"))}
    return version, modules


def read_stubs(path):
    with ZipFile(path) as outer:
        inner = outer.read("pyi-files.zip")
    with ZipFile(io.BytesIO(inner)) as archive:
        return {module_name(p): archive.read(p).decode("utf-8")
                for p in archive.namelist() if p.endswith(".pyi")}


def declared_names(code):
    names = set()
    for item in ast.parse(code).body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(item.name)
        elif isinstance(item, (ast.Import, ast.ImportFrom)):
            names.update(alias.asname or alias.name for alias in item.names)
        elif isinstance(item, (ast.AnnAssign, ast.Assign)):
            targets = item.targets if isinstance(item, ast.Assign) else [item.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def version_tuple(value):
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", value), f"Expected a numeric dotted version: {value}")
    parts = [int(v) for v in value.split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def check_version(name, expression, installed):
    if expression is None:
        return
    match = re.fullmatch(r"(>=|<=|==|>|<)(.+)", expression) if isinstance(expression, str) else None
    require(match, f"Invalid {name} expression: {expression!r}")
    if installed:
        operation, value = match.groups()
        require(COMPARISONS[operation](version_tuple(installed), version_tuple(value.strip())),
                f"The package requires {name} {expression}, target has {installed}")


def check(path, apk=None, stubs=None, app_version=None):
    require(path.suffix == ".plugin", "Expected a .plugin file")
    raw = path.read_bytes()
    syntax = ast.parse(raw.decode("utf-8"), filename=path.name, feature_version=(3, 11))
    compile(syntax, str(path), "exec")  # Includes scope checks; the code is never executed.
    metadata = {}
    for item in syntax.body:
        if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
            name = item.targets[0].id
            if name in METADATA:
                require(name not in metadata, f"Repeated metadata: {name}")
                metadata[name] = ast.literal_eval(item.value)
    plugin_id = metadata.get("__id__")
    require(isinstance(plugin_id, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{1,31}", plugin_id),
            "Missing or invalid literal __id__")
    require(isinstance(metadata.get("__name__"), str) and metadata["__name__"].strip(),
            "Missing or empty literal __name__")
    sdk_version, modules = read_abi(apk) if apk else (None, None)
    signatures = read_stubs(stubs) if stubs else None
    sdk_roots = SDK_ROOTS | {m.split(".")[0] for m in (modules or ())} | {m.split(".")[0] for m in (signatures or {})}
    require(plugin_id not in sys.stdlib_module_names | sdk_roots, "Plugin id conflicts with a module")
    check_version("app", metadata.get("__app_version__"), app_version)
    check_version("SDK", metadata.get("__sdk_version__"), sdk_version)
    imports = set()
    base_aliases = set()
    for node in ast.walk(syntax):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.ImportFrom):
            require(node.level == 0, f"Relative import in a single-file plugin at line {node.lineno}")
            imported = [node.module]
            if node.module == "base_plugin":
                base_aliases.update(a.asname or a.name for a in node.names if a.name == "BasePlugin")
        else:
            imported = [a.name for a in node.names]
        for module in imported:
            root = module.split(".")[0]
            require(root not in LOCAL_MODULES, f"Unbundled local import at line {node.lineno}: {module}")
            if root not in sdk_roots:
                continue
            imports.add(module)
            if modules is not None:
                require(module in modules, f"SDK module is absent from the supplied APK: {module}")
            if signatures is not None and isinstance(node, ast.ImportFrom):
                require(module in signatures, f"No type stub for SDK module: {module}")
                symbols = declared_names(signatures[module])
                for alias in node.names:
                    require(alias.name in symbols or module + "." + alias.name in signatures,
                            f"SDK stub does not declare {module}.{alias.name} (line {node.lineno})")
    classes = [node.name for node in syntax.body if isinstance(node, ast.ClassDef) and
               any(isinstance(base, ast.Name) and base.id in base_aliases for base in node.bases)]
    require(len(classes) == 1, "Expected one top-level direct subclass of the imported BasePlugin")
    return {"id": plugin_id, "class": classes[0], "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "sdk_imports": sorted(imports), "apk_sdk": sdk_version, "app_version": app_version,
            "sdk_stub_imports_checked": signatures is not None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, default=ROOT / "output" / "ayugram" / "sufler.plugin")
    parser.add_argument("--apk", type=Path)
    parser.add_argument("--stubs", type=Path)
    parser.add_argument("--app-version", help="Host version string, for example 13.1.1")
    args = parser.parse_args()
    try:
        report = check(args.file, args.apk, args.stubs, args.app_version)
    except (OSError, ValueError, SyntaxError, KeyError, BadZipFile) as exc:
        parser.exit(1, f"Package check failed: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
