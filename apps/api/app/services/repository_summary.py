"""Lightweight repository display metadata computed once per index."""

from collections import Counter
from collections.abc import Iterable
from pathlib import PurePosixPath

from app.services.source_types import JS_MODULES, TS_MODULES


LANGUAGES = {
    **dict.fromkeys(JS_MODULES, "JavaScript"),
    **dict.fromkeys(TS_MODULES, "TypeScript"),
    ".py": "Python", ".go": "Go", ".rs": "Rust", ".java": "Java", ".yaml": "YAML", ".yml": "YAML",
}
FRAMEWORKS = {
    "FastAPI": ("from fastapi", "import fastapi"),
    "Next.js": ('"next"', "'next'", 'from "next'),
    "Astro": ("astro",),
    "GitHub Actions": ("github actions", ".github/workflows/"),
}


def _is_test(path: str) -> bool:
    name = path.lower()
    return "/test" in name or name.startswith("test") or any(m in name for m in (".test.", ".spec.", "_test.py", "_test.go"))


def summarize_files(paths: Iterable[str], excerpts: Iterable[str]) -> dict:
    files = sorted(set(paths))
    languages = Counter(
        LANGUAGES[suffix] for file in files if (suffix := PurePosixPath(file).suffix.lower()) in LANGUAGES
    )
    frameworks = list(FRAMEWORKS)
    best = len(frameworks)
    for excerpt in excerpts:
        text = excerpt[:1200].lower()
        for index, framework in enumerate(frameworks[:best]):
            if any(marker in text for marker in FRAMEWORKS[framework]):
                best = index
                break
        if not best:
            break
    return {
        "test_file_count": sum(_is_test(path) for path in files),
        "language": languages.most_common(1)[0][0] if languages else None,
        "framework": frameworks[best] if best < len(frameworks) else None,
    }
