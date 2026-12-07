"""The .og skill packs: installing and indexing them, and the history of each skill.

Code outside this package imports only the names below. The modules inside are
private: ``_models`` and ``_constants`` define the parsed ``.og`` structures and
tags, ``_og_pack`` installs ``.ogpack`` archives with their consent sheets,
``_pack_index`` reads the catalog of packs, ``_bundled_packs``,
``_community_packs``, and ``_skill_packs`` find and install the packs that ship
with Hachi or come from elsewhere, ``_og_history`` keeps each skill's versions, and
``_assertion_eval`` checks a skill's ``::assertion`` preconditions.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.skills._assertion_eval import evaluate_assertions
    from hachi.core.skills._bundled_packs import install_bundled_pack, list_bundled_manifests
    from hachi.core.skills._community_packs import install_pack, list_packs, remove_pack
    from hachi.core.skills._og_history import get_version, list_versions, record_version
    from hachi.core.skills._og_pack import (
        OgPackManifest,
        PackScope,
        ScheduleBudget,
        get_installed_manifest,
        install_ogpack_from_archive,
        install_ogpack_from_dir,
        list_ogpacks,
        packs_dir,
        parse_pack_toml,
        remove_ogpack,
        render_consent_sheet,
        render_scope_diff,
    )
    from hachi.core.skills._pack_index import DEFAULT_INDEX_URL, fetch_pack_index, load_cached_index
    from hachi.core.skills._skill_packs import install_core_skill_packs, install_skill_pack

_EXPORTS = {
    "evaluate_assertions": "_assertion_eval",
    "install_pack": "_community_packs",
    "list_packs": "_community_packs",
    "remove_pack": "_community_packs",
    "get_version": "_og_history",
    "list_versions": "_og_history",
    "record_version": "_og_history",
    "OgPackManifest": "_og_pack",
    "install_bundled_pack": "_bundled_packs",
    "packs_dir": "_og_pack",
    "list_bundled_manifests": "_bundled_packs",
    "PackScope": "_og_pack",
    "ScheduleBudget": "_og_pack",
    "get_installed_manifest": "_og_pack",
    "install_ogpack_from_archive": "_og_pack",
    "install_ogpack_from_dir": "_og_pack",
    "list_ogpacks": "_og_pack",
    "parse_pack_toml": "_og_pack",
    "remove_ogpack": "_og_pack",
    "render_consent_sheet": "_og_pack",
    "render_scope_diff": "_og_pack",
    "DEFAULT_INDEX_URL": "_pack_index",
    "fetch_pack_index": "_pack_index",
    "load_cached_index": "_pack_index",
    "install_core_skill_packs": "_skill_packs",
    "install_skill_pack": "_skill_packs",
}

__all__ = [
    "DEFAULT_INDEX_URL",
    "OgPackManifest",
    "PackScope",
    "ScheduleBudget",
    "evaluate_assertions",
    "fetch_pack_index",
    "get_installed_manifest",
    "get_version",
    "install_bundled_pack",
    "install_core_skill_packs",
    "install_ogpack_from_archive",
    "install_ogpack_from_dir",
    "install_pack",
    "install_skill_pack",
    "list_bundled_manifests",
    "list_ogpacks",
    "list_packs",
    "list_versions",
    "load_cached_index",
    "packs_dir",
    "parse_pack_toml",
    "record_version",
    "remove_ogpack",
    "remove_pack",
    "render_consent_sheet",
    "render_scope_diff",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
