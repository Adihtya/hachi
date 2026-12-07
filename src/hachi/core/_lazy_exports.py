"""Public names of a ``hachi.core`` subpackage, loaded on first use (PEP 562).

A subpackage's ``__init__.py`` lists each public name and the private module that
defines it, and imports none of those modules when it runs. Reading a name imports
its module and returns the module's current value, without caching it. So:

- importing a subpackage loads only the modules whose names are used, which keeps
  startup cost where it was before the subpackage existed;
- subpackages that import each other can't fail on import order;
- a test that patches a name in its private module is seen through the package.

Patch the private module, not the package: undoing a patch on the package writes
the saved value into the package, where it hides later patches on the module.

Type checkers read the same names from a ``TYPE_CHECKING`` import block in the
``__init__.py``, which ``tests/unit/core/test_package_exports.py`` keeps in step
with the list given here.
"""

from collections.abc import Callable, Mapping
from importlib import import_module
from types import ModuleType


def lazy_exports(
    package: str, namespace: Mapping[str, object], exports: Mapping[str, str]
) -> tuple[Callable[[str], object], Callable[[], list[str]]]:
    """Return a package's module-level ``__getattr__`` and ``__dir__``.

    Args:
        package: The package's ``__name__``.
        namespace: The package's ``globals()``, which ``__dir__`` lists with the exports.
        exports: Each public name and the module, relative to the package, that
            defines it, such as ``{"EventBus": "_bus"}``.

    Returns:
        The ``__getattr__`` that resolves a public name, and the ``__dir__`` that
        lists the package's names.
    """

    def load(module: str) -> ModuleType:
        # Python drops an AttributeError raised inside a module __getattr__ and
        # reports only "cannot import name", which would hide a broken module or an
        # import cycle, so it leaves here as an ImportError with its cause.
        try:
            return import_module(f"{package}.{module}")
        except AttributeError as exc:
            raise ImportError(f"importing {package}.{module} failed: {exc}") from exc

    def resolve(name: str) -> object:
        module = exports.get(name)
        if module is None:
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        return getattr(load(module), name)

    def names() -> list[str]:
        return sorted({*namespace, *exports})

    return resolve, names
