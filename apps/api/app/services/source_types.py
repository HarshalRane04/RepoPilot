"""Source types shared by indexing, import validation and patch capture."""
from pathlib import PurePath

# Allow known manifests by exact name without admitting arbitrary .cfg,
# .ini or .mod files. The CLI and file picker have matching boundary tests.
PYTHON_ROOTS = ("pyproject.toml", "pytest.ini", "pytest.toml", "tox.ini", "setup.cfg", "requirements.txt")
PROJECT_FILES = ("package.json", *PYTHON_ROOTS, "go.mod")
JS_MODULES = (".js", ".jsx", ".cjs", ".mjs")
TS_MODULES = (".ts", ".tsx", ".cts", ".mts")
SOURCE_EXTENSIONS = {".py", ".rs", ".go", ".java", *JS_MODULES, *TS_MODULES}
DOC_EXTENSIONS = {".md", ".txt"}
CONFIG_EXTENSIONS = {".json", ".toml", ".yaml", ".yml"}
TEXT_EXTENSIONS = SOURCE_EXTENSIONS | DOC_EXTENSIONS | CONFIG_EXTENSIONS


def supported_text(path: PurePath) -> bool:
    return path.suffix.lower() in TEXT_EXTENSIONS or path.name in PROJECT_FILES
