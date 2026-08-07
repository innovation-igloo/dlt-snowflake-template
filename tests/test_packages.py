"""Guards on the runner-package split. No dlt, no Snowflake, no network.

The split only holds if three invariants hold, and all three fail silently:

    1. The packages' SUPPORTED_SOURCES partition ALL_SOURCES exactly. A source claimed
       by nobody is unreachable through the dispatcher; a source claimed by two makes
       dispatch depend on tuple order.
    2. No runner package imports a sibling runner package. That is the whole point of
       pipelines.common, and an accidental import compiles fine.
    3. Each package's registries/ only holds pipelines it can actually build. A YAML
       file in the wrong directory would otherwise fail much later, at dispatch.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent.resolve()

pytest.importorskip("yaml")

from pipelines.common.models import (  # noqa: E402
    ALL_SOURCES,
    REGISTRY_PACKAGES,
    RegistryError,
    load_registry,
    registry_dir,
)


def _package_sources() -> dict[str, tuple[str, ...]]:
    """Read each package's SUPPORTED_SOURCES without importing dlt.

    Parsed from the AST rather than imported because importing a runner module pulls in
    pipelines.common.runner, which imports dlt. This test is meant to run in the same
    dependency-free environment as the task generator.
    """
    found: dict[str, tuple[str, ...]] = {}
    for package in REGISTRY_PACKAGES:
        path = _ROOT / "pipelines" / package / "run.py"
        assert path.is_file(), f"{package} declares no run.py at {path}"
        tree = ast.parse(path.read_text())
        for node in tree.body:
            targets = (
                [node.target] if isinstance(node, ast.AnnAssign) else getattr(node, "targets", [])
            )
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if "SUPPORTED_SOURCES" in names and node.value is not None:
                found[package] = tuple(ast.literal_eval(node.value))
                break
        else:  # pragma: no cover - only reachable if a package is malformed
            pytest.fail(f"{package}/run.py declares no SUPPORTED_SOURCES")
    return found


def test_packages_partition_all_sources() -> None:
    """Every known source is claimed exactly once."""
    per_package = _package_sources()
    claimed = [s for sources in per_package.values() for s in sources]

    duplicates = {s for s in claimed if claimed.count(s) > 1}
    assert not duplicates, (
        f"source(s) {sorted(duplicates)} are claimed by more than one runner package; "
        "dispatch would depend on package order"
    )

    assert set(claimed) == set(ALL_SOURCES), (
        "the packages' SUPPORTED_SOURCES must partition models.ALL_SOURCES exactly. "
        f"unclaimed: {sorted(set(ALL_SOURCES) - set(claimed))}, "
        f"unknown: {sorted(set(claimed) - set(ALL_SOURCES))}"
    )


def _imported_modules(path: Path) -> set[str]:
    """Return every module name imported by *path*, including deferred imports.

    Walks the AST rather than matching text, because a docstring is allowed to name a
    sibling package (they cross-reference each other on purpose) while an import is
    not. An earlier version of this test grepped the file and failed on prose, which
    would have pushed us to delete a useful comment to satisfy a test.
    """
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_no_runner_package_imports_a_sibling() -> None:
    """A runner package may import pipelines.common, never another runner package."""
    for package in REGISTRY_PACKAGES:
        siblings = [p for p in REGISTRY_PACKAGES if p != package]
        for path in (_ROOT / "pipelines" / package).rglob("*.py"):
            for module in _imported_modules(path):
                for sibling in siblings:
                    assert not module.startswith(f"pipelines.{sibling}"), (
                        f"{path.relative_to(_ROOT)} imports {module}. A runner package "
                        "must not import a sibling; shared code belongs in "
                        "pipelines/common/."
                    )


def test_each_registry_only_declares_sources_its_package_builds() -> None:
    """A registry file in the wrong package is rejected at load time, not at dispatch."""
    per_package = _package_sources()
    for package, supported in per_package.items():
        directory = registry_dir(package)
        if not directory.is_dir():
            continue
        # Raises RegistryError if any entry declares a source this package cannot build.
        registry = load_registry(directory, supported=supported)
        assert registry.pipelines, f"{directory} has no pipelines"
        for spec in registry.pipelines:
            assert spec.source in supported


def test_wrong_package_registry_is_rejected(tmp_path: Path) -> None:
    """The negative case: the check above must actually be able to fail."""
    bad = tmp_path / "wrong-registry.yml"
    bad.write_text(
        "pipelines:\n"
        "  - name: misplaced\n"
        "    source: sql_database\n"
        "    config:\n"
        "      credentials: 'sqlite:///dummy.db'\n"
    )
    with pytest.raises(RegistryError, match="not supported here"):
        load_registry(bad, supported=("rest_api", "sample"))


def test_pipeline_names_are_unique_across_packages() -> None:
    """One control table, one primary key on `name`, so uniqueness spans packages."""
    from pipelines.common.models import load_all_registries  # noqa: PLC0415

    names = [s.name for s in load_all_registries().pipelines]
    assert len(names) == len(set(names)), f"duplicate pipeline name(s) across packages: {names}"
