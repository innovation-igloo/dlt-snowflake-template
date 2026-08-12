"""Keep the runbooks honest about the Makefile.

Documentation that names a target which was renamed is worse than no documentation: it
sends somebody to a command that fails, and nothing in a normal test run notices. These
two checks are cheap and catch the whole class.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
DOCS = (
    "README.md",
    "AGENTS.md",
    "MAKE-COMMANDS.md",
    "MAKE-COMMANDS-SPCS.md",
    "MAKE-COMMANDS-PROD.md",
    # A gate record is exactly the kind of document that rots: it names targets and
    # files as they were at the time of writing. Enforced for the same reason as the
    # runbooks.
    "WORKFLOW-1.md",
)


@pytest.fixture(scope="module")
def make_targets() -> set[str]:
    targets = set(re.findall(r"(?m)^([a-zA-Z0-9_.-]+):", (ROOT / "Makefile").read_text()))
    assert "run-local" in targets, "sanity: failed to parse the Makefile"
    return targets


_MAKE_CALL = re.compile(r"\bmake\s+([a-z][a-z0-9-]*)")
_FENCE = re.compile(r"```.*?```", re.S)
_INLINE = re.compile(r"`[^`\n]+`")


def _documented_make_targets(text: str) -> set[str]:
    """Make targets named inside code regions: fenced blocks and inline spans.

    Scanning the whole document instead would pick up `make` as an ordinary English
    verb. In a narrative document that is most of the matches: WORKFLOW-1.md alone
    yields "make target", "make the" and "make this". The docs-site check above hit the
    same problem in JSX and solved it the same way.

    Extracting the code regions first, rather than tightening the pattern, is what keeps
    this from losing real references. Two live examples that a stricter single regex
    misses: `eval "$(make snow-env CONN=my-conn)"` is mid-line inside a fence, and
    `make lint && make test && make emit` puts three calls in one inline span. Measured
    across all of DOCS, this finds every target the loose pattern does and no prose.
    """
    regions = "\n".join(_FENCE.findall(text) + _INLINE.findall(text))
    return set(_MAKE_CALL.findall(regions))


@pytest.mark.parametrize("doc", DOCS)
def test_documented_make_targets_exist(doc: str, make_targets: set[str]) -> None:
    referenced = _documented_make_targets((ROOT / doc).read_text())
    missing = sorted(referenced - make_targets)
    assert not missing, (
        f"{doc} documents make target(s) that do not exist: {missing}. "
        "Either the target was renamed or the doc has a typo."
    )


def _docs_site_sources() -> list[Path]:
    site = ROOT / "docs" / "development-gameplan" / "src"
    return sorted(p for p in site.rglob("*.ts*") if p.is_file()) if site.exists() else []


# In JSX, `make` is also an ordinary English verb ("make every pipeline observable"), so a
# bare `make \w+` match is mostly prose. The site writes commands two ways, and only these
# two count: inside a <code> element, or at the start of a line in a code template literal.
_SITE_MAKE = re.compile(r"<code>make\s+([a-z][a-z0-9-]*)|^\s*make\s+([a-z][a-z0-9-]*)", re.M)


def test_docs_site_make_targets_exist(make_targets: set[str]) -> None:
    """The docs site is the first thing a customer reads, so its commands must work.

    This check was originally scoped to the four root markdown files, and the docs site
    drifted behind the F1 target renames unchecked as a direct result.
    """
    bad: list[str] = []
    for path in _docs_site_sources():
        found = {a or b for a, b in _SITE_MAKE.findall(path.read_text())}
        for target in sorted(found - make_targets):
            bad.append(f"{path.relative_to(ROOT)} -> make {target}")
    assert not bad, "docs site names make target(s) that do not exist:\n  " + "\n  ".join(bad)


# Dotted module paths that no longer resolve. `pipelines.batch.run` is not a filesystem
# path, so the slashed-path scan below cannot see it -- which is exactly how the whole
# docs site kept referencing a deleted module while the suite stayed green.
DEAD_MODULE_PATHS = (
    "pipelines.batch",
    "pipelines.models",
    "pipelines.registry_store",
    "pipelines.observability",
    "pipelines.snowflake_session",
    "pipelines.runner",
)

# Bare filenames removed by this port. Without a directory prefix these escape the
# slashed-path scan.
#
# `registry.yml` is SCOPED, not global: the CDC subsystem still has a real
# pipelines/cdc/config/registry.yml, so a bare mention inside pipelines/cdc/ is correct.
# What is stale is prose describing the BATCH registry, which became per-package
# registries/*.yml in A2. Test fixtures that write their own registry.yml are fine too.
DEAD_FILENAMES: dict[str, tuple[str, ...]] = {
    "registry.yml": ("pipelines/cdc/", "tests/"),  # exempt prefixes
    "job.yaml": (),
    "service.yaml": (),
}


def _scannable() -> list[Path]:
    out = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in SCAN_EXTS:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        # This file names the dead strings in order to look for them.
        if path.resolve() == Path(__file__).resolve():
            continue
        out.append(path)
    return out


def test_no_dead_dotted_module_paths() -> None:
    """`python -m pipelines.batch.run` must not appear anywhere.

    A dotted module path is the form that shows up in documented commands, and it is the
    form a filesystem check cannot see. The entire docs site referenced a deleted module
    while the suite stayed green, purely because nothing looked for this shape.
    """
    hits: list[str] = []
    for path in _scannable():
        for line_no, line in enumerate(path.read_text().splitlines(), 1):
            for dead in DEAD_MODULE_PATHS:
                if dead in line:
                    hits.append(f"{path.relative_to(ROOT)}:{line_no} -> {dead}")
    assert not hits, "reference(s) to a module that no longer exists:\n  " + "\n  ".join(hits)


def test_no_references_to_deleted_files() -> None:
    """Bare filenames of files this port deleted, which all still read as current."""
    hits: list[str] = []
    for path in _scannable():
        rel = path.relative_to(ROOT).as_posix()
        for dead, exempt in DEAD_FILENAMES.items():
            if path.name == dead or rel.startswith(exempt):
                continue
            for line_no, line in enumerate(path.read_text().splitlines(), 1):
                # `<name>-registry.yml` and `registries/*.yml` are current and legitimate,
                # so require the match not to be part of a longer path or hyphenated name.
                if re.search(rf"(?<![\w*/-]){re.escape(dead)}", line):
                    hits.append(f"{rel}:{line_no} -> {dead}")
    assert not hits, (
        "reference(s) to a deleted file:\n  " + "\n  ".join(hits) + "\n"
        "registry.yml -> pipelines/<pkg>/registries/*.yml; job.yaml and service.yaml were removed."
    )



@pytest.mark.parametrize("doc", DOCS)
def test_relative_links_resolve(doc: str) -> None:
    # Skips anchors and absolute URLs; only checks links to files in the repo.
    links = set(re.findall(r"\]\((?!https?://|#)([^)]+)\)", (ROOT / doc).read_text()))
    broken = sorted(link for link in links if not (ROOT / link.split("#")[0]).exists())
    assert not broken, f"{doc} has broken relative link(s): {broken}"


# Paths that legitimately do not exist in this repo, with the reason. Anything NOT
# listed here and not on disk is drift.
ALLOWED_MISSING = {
    # Illustrative output of `make new-source NAME=weather`, which the reader has not run.
    "pipelines/api_batch/registries/weather-registry.yml",
}

SCAN_EXTS = {".py", ".yml", ".yaml", ".sql", ".toml", ".md", ".tsx", ".ts"}
SKIP_DIRS = {
    ".venv", ".git", "build", "node_modules", "__pycache__", "dist",
    ".pytest_cache", ".dlt-update-template", ".snowflake",
    ".docs",  # vendored third-party docs; their paths describe other repos
}


def test_no_stale_module_paths() -> None:
    """Comments and docs must not name a module or registry file that does not exist.

    Scoped to in-repo `.py` / `.yml` paths under the source directories, which is where
    reorganisations actually leave prose behind. Broader patterns pick up external URLs
    and UI route names and would need an allowlist bigger than the problem.

    A reference to a file that exists nowhere at any path is the worst kind of comment:
    it cannot be followed, and it makes a reader distrust the ones that are correct.

    The lookbehind matters. `\\b` alone also matches after a slash, so a correct nested
    path such as one under `ops-dashboard/api/tests/` would have its tail extracted as
    though it began at `tests/`, which resolves nowhere and fails the test for naming
    the file correctly. Anchoring to a true path start is what lets deeper trees be
    checked at all rather than allowlisted away.
    """
    pattern = re.compile(
        r"(?<![A-Za-z0-9_./-])"
        r"((?:pipelines|deploy|tools|tests|ops-dashboard)/[A-Za-z0-9_./-]+\.(?:py|yml|yaml))"
    )
    stale: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in SCAN_EXTS:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        for ref in sorted(set(pattern.findall(text))):
            if ref in ALLOWED_MISSING or (ROOT / ref).exists():
                continue
            stale.append(f"{path.relative_to(ROOT)} -> {ref}")

    assert not stale, "stale path reference(s):\n  " + "\n  ".join(stale)
