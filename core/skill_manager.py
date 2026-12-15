"""Gerenciador de sincronizacao da skill vod-gaming-editor para ~/.agents/skills."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_skill_manifest(base_dir: Path) -> dict[str, Any]:
    manifest_path = base_dir / "skill_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifesto nao encontrado em {manifest_path}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def sync_skill(
    base_dir: Path,
    check_only: bool = False,
    target_dir_override: Path | None = None,
) -> dict[str, Any]:
    """Sincroniza skill/ e skill_manifest.json para o diretorio global de skills."""
    manifest = load_skill_manifest(base_dir)
    source_skill_dir = base_dir / "skill"
    target_dir = target_dir_override or Path(os.path.expandvars(str(manifest["global_skill_dir"])))

    if not source_skill_dir.exists():
        raise FileNotFoundError(f"Pasta fonte da skill nao encontrada: {source_skill_dir}")

    rel_files: list[str] = list(manifest.get("sync_files", []))
    copied: list[str] = []
    out_of_sync: list[str] = []

    if not check_only:
        target_dir.mkdir(parents=True, exist_ok=True)

    for rel in rel_files:
        src = source_skill_dir / rel
        dst = target_dir / rel
        if not src.exists():
            raise FileNotFoundError(f"Arquivo declarado no manifesto ausente: {src}")

        needs_copy = (not dst.exists()) or (_sha256(src) != _sha256(dst))
        if needs_copy:
            out_of_sync.append(rel)
            if not check_only:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                copied.append(rel)

    manifest_src = base_dir / "skill_manifest.json"
    manifest_dst = target_dir / "skill_manifest.json"
    if (not manifest_dst.exists()) or (_sha256(manifest_src) != _sha256(manifest_dst)):
        out_of_sync.append("skill_manifest.json")
        if not check_only:
            shutil.copy2(manifest_src, manifest_dst)
            copied.append("skill_manifest.json")

    return {
        "name": manifest["name"],
        "version": manifest["version"],
        "target_dir": str(target_dir),
        "in_sync": len(out_of_sync) == 0 if check_only else True,
        "out_of_sync": out_of_sync,
        "copied": copied,
    }
