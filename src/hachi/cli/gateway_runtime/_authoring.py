"""Writing and reverting skills from the web UI's authoring view."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.config import (
    get_hachi_paths,
    load_effective_config,
)
from hachi.core.security import create_default_secret_store
from hachi.gateway.control_plane import GatewayProtocolError

_logger = logging.getLogger(__name__)


class _AuthoringMixin(_RuntimeBase):
    """Writing and reverting skills from the web UI's authoring view."""

    def get_authoring_targets(self) -> list[dict[str, Any]]:
        """List editable .og and config targets from the workspace (route: GET /authoring/targets).

        Reads config-dir files independently of a live agent session.
        """
        paths = get_hachi_paths()
        targets: list[dict[str, Any]] = []

        # Collect .og skill files from the skills directory.
        skills_dir = paths.skills_dir
        if skills_dir.exists():
            for og_file in sorted(skills_dir.glob("*.og")):
                kind = "brain" if og_file.name.startswith("brain-") else "skill"
                rel = og_file.relative_to(skills_dir).as_posix()
                targets.append({"name": og_file.name, "path": rel, "kind": kind, "dirty": False})

        # Include the permissions file (device-permissions.og).
        perm_file = paths.permissions_file
        if perm_file.exists():
            targets.append(
                {
                    "name": perm_file.name,
                    "path": perm_file.name,
                    "kind": "config",
                    "dirty": False,
                }
            )

        # Include the global config toml.
        config_toml = paths.global_config_toml
        if config_toml.exists():
            targets.append(
                {
                    "name": config_toml.name,
                    "path": config_toml.name,
                    "kind": "config",
                    "dirty": False,
                }
            )

        return targets

    def _resolve_authoring_target_path(self, name: str) -> Path:
        r"""Resolve a target name to a filesystem path, enforcing security constraints.

        SECURITY: reject any name containing ``/``, ``\``, or ``..`` to prevent
        path-traversal attacks. Only names present in the allowed target list are
        accepted.

        Args:
            name: The target name (e.g. ``"brain-core.og"``).

        Returns:
            Absolute :class:`~pathlib.Path` to the file.

        Raises:
            GatewayProtocolError: When the name is unsafe or not in the allowed set.
        """
        if "/" in name or "\\" in name or ".." in name:
            raise GatewayProtocolError(f"Invalid target name '{name}'")

        allowed_targets = self.get_authoring_targets()
        allowed_names = {t["name"] for t in allowed_targets}
        if name not in allowed_names:
            raise GatewayProtocolError(f"Target '{name}' not found in allowed set")

        # Re-derive the actual path from the known safe locations.
        paths = get_hachi_paths()
        skill_path = paths.skills_dir / name
        if skill_path.exists():
            return skill_path
        perm_path = paths.permissions_file
        if perm_path.name == name:
            return perm_path
        config_path = paths.global_config_toml
        if config_path.name == name:
            return config_path
        raise GatewayProtocolError(f"Target '{name}' could not be resolved")

    def get_authoring_target(self, name: str) -> dict[str, Any]:
        """Return the source text for a single authoring target (GET /authoring/targets/{name})."""
        file_path = self._resolve_authoring_target_path(name)
        source = file_path.read_text(encoding="utf-8")
        return {"name": name, "source": source}

    def authoring_generate(self, name: str, prompt: str) -> dict[str, Any]:
        """Generate a proposed patch for the named target via the configured LLM.

        Calls the LLM with the current file content + user prompt and returns a
        real unified diff (``[["" | "add" | "del", line], ...]``).  The proposed
        content is stored in ``_pending_proposals`` so that a subsequent
        ``authoring_apply`` can write it without the client re-sending it.

        The LLM call is synchronous and should be run off the event loop by the
        FastAPI route via ``anyio.to_thread.run_sync``.

        Args:
            name: Validated target name (path-traversal already rejected by
                  ``_resolve_authoring_target_path``).
            prompt: Natural-language description of the desired change.

        Returns:
            ``{"diff": [["" | "add" | "del", line], ...]}``

        Raises:
            GatewayProtocolError: If the target cannot be resolved.
            GatewayUnavailableError: If no API key / LLM is available.
        """
        import difflib

        from hachi.core.llm import Message, create_llm_client
        from hachi.gateway.control_plane import GatewayUnavailableError

        file_path = self._resolve_authoring_target_path(name)
        original = file_path.read_text(encoding="utf-8")

        # Build provider config from current effective config.
        config = load_effective_config()
        provider_config = {
            "kind": str(config.provider.kind),
            "model": str(config.provider.model),
            "api_key_ref": getattr(config.provider, "api_key_ref", None),
            "api_key_env": getattr(config.provider, "api_key_env", None),
            "base_url": getattr(config.provider, "base_url", None),
        }

        try:
            client = create_llm_client(provider_config, secret_store=create_default_secret_store())
        except ValueError as exc:
            raise GatewayUnavailableError(
                f"Cannot generate patch: LLM client unavailable ({exc}). "
                "Check your API key configuration."
            ) from exc

        # prose: off
        system = (
            "You are a precise code editor for Hachi .og skill files. "
            "The user will give you the current file content and a description of the change "
            "they want. Respond with ONLY the complete revised file content — no markdown fences, "
            "no explanations, no diff markers. Output the full file verbatim with only the "
            "requested modifications applied."
        )
        user_msg = (
            f"File: {name}\n\n"
            f"Current content:\n{original}\n\n"
            f"Requested change: {prompt}\n\n"
            "Output the complete revised file content only."
        )
        # prose: on

        try:
            response = client.generate(
                messages=[Message(role="user", content=user_msg)],
                system_prompt=system,
            )
        except Exception as exc:
            raise GatewayUnavailableError(
                f"LLM generate call failed: {exc}. Check your API key and model configuration."
            ) from exc
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()

        proposed = response.content.strip()
        if not proposed:
            raise GatewayUnavailableError("LLM returned an empty response; cannot produce a diff.")

        # Store pending proposal so apply() can write it.
        with self._authoring_lock:
            self._pending_proposals[name] = proposed

        # Build unified diff as list of ["" | "add" | "del", line] pairs.
        orig_lines = original.splitlines()
        prop_lines = proposed.splitlines()
        diff_lines: list[tuple[str, str]] = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, orig_lines, prop_lines, autojunk=False
        ).get_opcodes():
            if tag == "equal":
                for line in orig_lines[i1:i2]:
                    diff_lines.append(("", line))
            elif tag in ("replace", "delete"):
                for line in orig_lines[i1:i2]:
                    diff_lines.append(("del", line))
                if tag == "replace":
                    for line in prop_lines[j1:j2]:
                        diff_lines.append(("add", line))
            elif tag == "insert":
                for line in prop_lines[j1:j2]:
                    diff_lines.append(("add", line))

        return {"diff": diff_lines}

    def authoring_apply(self, name: str) -> dict[str, Any]:
        """Apply the pending proposed content for the named target to disk.

        Performs an atomic write (temp file → replace) inside the skills root and
        saves the prior content as a revert snapshot.  Triggers a skill-engine
        re-index when the target is a ``.og`` file.

        Args:
            name: Validated target name.

        Returns:
            ``{"ok": True, "reindexed_ms": <elapsed_ms>}``

        Raises:
            GatewayProtocolError: If there is no pending proposal for this target.
        """
        import time

        with self._authoring_lock:
            proposed = self._pending_proposals.get(name)

        if proposed is None:
            raise GatewayProtocolError(f"No pending proposal for '{name}'. Call /generate first.")

        file_path = self._resolve_authoring_target_path(name)
        prior = file_path.read_text(encoding="utf-8")

        # Atomic write: write to a sibling temp file then replace.
        tmp_path = file_path.with_suffix(file_path.suffix + ".tmp")
        try:
            tmp_path.write_text(proposed, encoding="utf-8")
            tmp_path.replace(file_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        # Store revert snapshot AFTER successful write.
        with self._authoring_lock:
            self._revert_snapshots[name] = prior
            self._pending_proposals.pop(name, None)

        # Trigger skill-engine re-index for .og files.
        reindexed_ms = 0
        if name.endswith(".og"):
            t0 = time.monotonic()
            try:
                with self._agents_lock:
                    agent = next(iter(self._agents.values()), None)
                if agent is not None:
                    reindex = getattr(agent, "reindex_skills", None)
                    if callable(reindex):
                        reindex()
            except Exception:
                pass
            reindexed_ms = int((time.monotonic() - t0) * 1000)

        return {"ok": True, "reindexed_ms": reindexed_ms}

    def authoring_save_source(self, name: str, content: str) -> dict[str, Any]:
        """Persist manually edited .og content for the named target (CONTRACT-AUTHORING-SAVE).

        Validates ``name`` (path-traversal guard), optionally parses the content as
        a valid ObjectGraph (.og files only), and writes it atomically.

        Args:
            name:    Validated target name (e.g. ``"brain-core.og"``).
            content: Full file content to persist.

        Returns:
            ``{"ok": True, "name": name}``

        Raises:
            GatewayProtocolError: When the name is invalid/unknown, or the content
                is empty.
            GatewayUnavailableError: When the content fails OG parsing for .og files.
        """
        if not content.strip():
            raise GatewayProtocolError("content cannot be empty")

        file_path = self._resolve_authoring_target_path(name)

        # For .og files, validate that the content parses before overwriting.
        if name.endswith(".og"):
            import tempfile as _tempfile

            from hachi.gateway.control_plane import GatewayUnavailableError as _Unavail
            from hachi.og_engine.parser import parse_og_file as _parse_og

            _tmp_path: str | None = None
            try:
                with _tempfile.NamedTemporaryFile(
                    mode="w", suffix=".og", delete=False, encoding="utf-8"
                ) as _tmp:
                    _tmp_path = _tmp.name
                    _tmp.write(content)
                _parse_og(_tmp_path)
            except _Unavail:
                raise  # re-raise without wrapping
            except Exception as exc:
                raise _Unavail(
                    f"Content does not parse as a valid ObjectGraph (.og) file: {exc}. "
                    "Fix the syntax and try again."
                ) from exc
            finally:
                if _tmp_path is not None:
                    try:
                        Path(_tmp_path).unlink(missing_ok=True)
                    except Exception:
                        pass

        # Atomic write: write to sibling temp file then replace.
        tmp_path = file_path.with_suffix(file_path.suffix + ".tmp")
        try:
            tmp_path.write_text(content, encoding="utf-8")
            tmp_path.replace(file_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        # Trigger skill-engine re-index for .og files.
        if name.endswith(".og"):
            try:
                with self._agents_lock:
                    agent = next(iter(self._agents.values()), None)
                if agent is not None:
                    reindex = getattr(agent, "reindex_skills", None)
                    if callable(reindex):
                        reindex()
            except Exception:
                pass

        return {"ok": True, "name": name}

    def authoring_revert(self, name: str) -> dict[str, Any]:
        """Restore the revert snapshot for the named target (undoes the last apply).

        Also discards any pending un-applied proposal for this target.

        Args:
            name: Validated target name.

        Returns:
            ``{"ok": True}``

        Raises:
            GatewayProtocolError: If there is nothing to revert.
        """
        with self._authoring_lock:
            snapshot = self._revert_snapshots.get(name)
            # Also discard any un-applied pending proposal.
            self._pending_proposals.pop(name, None)

        if snapshot is None:
            raise GatewayProtocolError(
                f"Nothing to revert for '{name}'. No prior apply snapshot exists."
            )

        file_path = self._resolve_authoring_target_path(name)
        tmp_path = file_path.with_suffix(file_path.suffix + ".tmp")
        try:
            tmp_path.write_text(snapshot, encoding="utf-8")
            tmp_path.replace(file_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        with self._authoring_lock:
            self._revert_snapshots.pop(name, None)

        return {"ok": True}
