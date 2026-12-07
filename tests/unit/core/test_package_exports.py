"""The public names of each lazily exported ``hachi.core`` subpackage stay consistent.

A subpackage that uses ``lazy_exports`` lists each public name three times: in its
``TYPE_CHECKING`` imports (for type checkers), in ``_EXPORTS`` (for the runtime),
and in ``__all__``. These tests keep the three in step and check that the runtime
lookup behaves like importing from the private module.
"""

import ast
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from hachi.core._lazy_exports import lazy_exports

ROOT = Path(__file__).resolve().parents[3]
CORE = ROOT / "src" / "hachi" / "core"


def _lazy_packages() -> list[str]:
    return sorted(
        f"hachi.core.{init.parent.name}"
        for init in CORE.glob("*/__init__.py")
        if "lazy_exports(" in init.read_text(encoding="utf-8")
    )


PACKAGES = _lazy_packages()


def _init_tree(package: str) -> ast.Module:
    path = CORE / package.rsplit(".", 1)[1] / "__init__.py"
    return ast.parse(path.read_text(encoding="utf-8"))


def _type_checking_names(tree: ast.Module, package: str) -> dict[str, str]:
    names: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for stmt in node.body:
                assert isinstance(stmt, ast.ImportFrom) and stmt.module
                for alias in stmt.names:
                    assert alias.asname is None, f"{package}: don't rename {alias.name}"
                    names[alias.name] = stmt.module.removeprefix(package + ".")
    return names


def _literal(tree: ast.Module, target: str) -> object:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == target for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"no {target} assignment")


def test_some_package_uses_lazy_exports() -> None:
    assert PACKAGES, "no hachi.core subpackage calls lazy_exports"


@pytest.mark.parametrize("package", PACKAGES)
def test_type_checking_imports_exports_and_all_name_the_same_things(package: str) -> None:
    tree = _init_tree(package)
    exports = _literal(tree, "_EXPORTS")
    public = _literal(tree, "__all__")
    assert isinstance(exports, dict)
    assert isinstance(public, list)

    assert _type_checking_names(tree, package) == exports
    assert sorted(public) == sorted(exports)


@pytest.mark.parametrize("package", PACKAGES)
def test_type_checkers_never_see_the_runtime_lookup(package: str) -> None:
    """A module ``__getattr__`` that mypy can see makes it accept any name from the package."""
    tree = _init_tree(package)

    hooks = [node for node in tree.body if "lazy_exports(" in ast.unparse(node)]

    assert len(hooks) == 1
    assert isinstance(hooks[0], ast.If)
    assert ast.unparse(hooks[0].test) == "not TYPE_CHECKING"


@pytest.mark.parametrize("package", PACKAGES)
def test_each_public_name_is_the_object_in_its_module(package: str) -> None:
    pkg = importlib.import_module(package)

    for name, module in pkg._EXPORTS.items():
        assert getattr(pkg, name) is getattr(importlib.import_module(f"{package}.{module}"), name)
        assert name in dir(pkg)


@pytest.mark.parametrize("package", PACKAGES)
def test_an_unknown_name_raises_attribute_error(package: str) -> None:
    pkg = importlib.import_module(package)

    with pytest.raises(AttributeError, match="no_such_name"):
        _ = pkg.no_such_name
    with pytest.raises(ImportError):
        exec(f"from {package} import no_such_name", {})


@pytest.mark.parametrize("package", PACKAGES)
def test_a_patch_on_the_private_module_is_seen_through_the_package(
    package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = importlib.import_module(package)
    name, module = next(iter(pkg._EXPORTS.items()))
    marker = object()

    monkeypatch.setattr(importlib.import_module(f"{package}.{module}"), name, marker)

    assert getattr(pkg, name) is marker
    namespace: dict[str, object] = {}
    exec(f"from {package} import {name}", namespace)
    assert namespace[name] is marker


def test_importing_a_package_loads_none_of_its_modules() -> None:
    code = (
        "import importlib, json, sys\n"
        "for p in sys.argv[1:]: importlib.import_module(p)\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, *PACKAGES], capture_output=True, text=True, check=True
    )
    loaded = json.loads(result.stdout)

    private = [m for m in loaded for p in PACKAGES if m.startswith(p + "._")]
    assert private == []


def test_an_error_inside_a_module_is_raised_with_its_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Python discards an AttributeError raised by a module __getattr__ during
    # `from pkg import name`, which would hide a broken module or an import cycle.
    package = tmp_path / "lazy_probe"
    package.mkdir()
    (package / "_broken.py").write_text("import os\nos.no_such_attribute\nThing = 1\n")
    (package / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path))
    pkg = importlib.import_module("lazy_probe")
    resolve, _ = lazy_exports("lazy_probe", vars(pkg), {"Thing": "_broken"})

    with pytest.raises(ImportError, match="no_such_attribute") as raised:
        resolve("Thing")

    assert isinstance(raised.value.__cause__, AttributeError)


PATCH_TARGET = re.compile(r"""["'](hachi\.core\.[a-z_]+)\.[A-Za-z]\w*["']""")


def test_tests_patch_the_private_module_not_the_package() -> None:
    # Undoing a patch on the package (pytest's monkeypatch writes the saved value
    # back) leaves the name cached there, which hides later patches on the module.
    found = [
        f"{path.relative_to(ROOT)}: {match.group(0)}"
        for path in (ROOT / "tests").rglob("*.py")
        for match in PATCH_TARGET.finditer(path.read_text(encoding="utf-8"))
        if match.group(1) in PACKAGES and "patch" in path.read_text(encoding="utf-8")
    ]

    assert found == []
