"""Registro de prompts versionados, mapeamento de tags de revisao e auto-melhoria (0 tokens por padrao)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from db import list_clip_metrics, list_clips

TAG_TO_AGENT: dict[str, str] = {
    "gancho_fraco": "vod_watcher",
    "fora_do_nicho": "vod_watcher",
    "corte_ou_ritmo": "dead_time_cutter",
    "enquadramento_visual": "layout_detector",
    "legenda_ruim": "subtitle_sync",
    "audio_voz": "vertical_editor",
}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _prompts_dir(base_dir: Path) -> Path:
    d = base_dir / "prompts"
    d.mkdir(parents=True, exist_ok=True)
    (d / "history").mkdir(parents=True, exist_ok=True)
    return d


def load_prompt_config(base_dir: Path, agent: str) -> dict[str, Any]:
    """Carrega a configuracao versionada de um agente (ou retorna v1 padrao)."""
    p_file = _prompts_dir(base_dir) / f"{agent}.json"
    if not p_file.exists():
        return {
            "agent": agent,
            "version": "v1",
            "parent_version": None,
            "learned_rules": [],
            "anti_patterns": [],
            "updated_at": None,
        }
    return json.loads(p_file.read_text(encoding="utf-8"))


def format_agent_guidance(base_dir: Path, agent: str) -> str:
    """Formata regras aprendidas e anti-padroes para injetar no prompt do agente."""
    cfg = load_prompt_config(base_dir, agent)
    rules: list[str] = list(cfg.get("learned_rules") or [])
    anti: list[str] = list(cfg.get("anti_patterns") or [])
    if not rules and not anti:
        return ""
    lines = ["Diretrizes aprendidas de revisoes anteriores:"]
    for r in rules:
        lines.append(f"- [REGRA] {r}")
    for a in anti:
        lines.append(f"- [EVITAR] {a}")
    return "\n".join(lines)


def save_prompt_version(
    base_dir: Path,
    agent: str,
    *,
    learned_rules: list[str],
    anti_patterns: list[str],
    reason: str = "",
) -> dict[str, Any]:
    """Salva nova versao vN+1 do prompt e arquiva a versao anterior em prompts/history/."""
    p_dir = _prompts_dir(base_dir)
    current = load_prompt_config(base_dir, agent)
    cur_ver = str(current.get("version") or "v1")
    cur_num = int(cur_ver.lstrip("v")) if cur_ver.startswith("v") and cur_ver[1:].isdigit() else 1

    # Arquiva versao atual se ja existir no disco
    p_file = p_dir / f"{agent}.json"
    if p_file.exists():
        hist_file = p_dir / "history" / f"{agent}_{cur_ver}.json"
        if not hist_file.exists():
            hist_file.write_text(p_file.read_text(encoding="utf-8"), encoding="utf-8")

    next_ver = f"v{cur_num + 1}"
    new_cfg = {
        "agent": agent,
        "version": next_ver,
        "parent_version": cur_ver,
        "learned_rules": list(dict.fromkeys(learned_rules)),
        "anti_patterns": list(dict.fromkeys(anti_patterns)),
        "reason": reason,
        "updated_at": _now_iso(),
    }
    p_file.write_text(json.dumps(new_cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    (p_dir / "history" / f"{agent}_{next_ver}.json").write_text(
        json.dumps(new_cfg, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return new_cfg


def get_prompt_history(base_dir: Path, agent: str) -> list[dict[str, Any]]:
    """Lista todas as versoes arquivadas de um agente."""
    hist_dir = _prompts_dir(base_dir) / "history"
    items: list[dict[str, Any]] = []
    for f in sorted(hist_dir.glob(f"{agent}_v*.json")):
        items.append(json.loads(f.read_text(encoding="utf-8")))
    cur = load_prompt_config(base_dir, agent)
    if not any(i.get("version") == cur.get("version") for i in items):
        items.append(cur)
    return items


def rollback_prompt_version(base_dir: Path, agent: str, target_version: str) -> dict[str, Any]:
    """Restaura uma versao anterior do prompt a partir de prompts/history/."""
    p_dir = _prompts_dir(base_dir)
    hist_file = p_dir / "history" / f"{agent}_{target_version}.json"
    if not hist_file.exists():
        raise FileNotFoundError(f"Versao '{target_version}' nao encontrada para '{agent}'.")
    cfg = json.loads(hist_file.read_text(encoding="utf-8"))
    (p_dir / f"{agent}.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def analyze_feedback_and_improve(
    db_path: Path,
    base_dir: Path,
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """Analisa rejeicoes (tags) e metricas pos-publicacao para sugerir/aplicar regras."""
    rejected = list_clips(db_path, status="rejected")
    metrics = list_clip_metrics(db_path)

    tag_counts: dict[str, int] = {}
    notes_by_agent: dict[str, list[str]] = {}
    for c in rejected:
        raw_tags = c.get("review_tags")
        tags: list[str] = json.loads(raw_tags) if raw_tags else []
        note = str(c.get("review_note") or "").strip()
        for t in tags:
            tag_counts[t] = tag_counts.get(t, 0) + 1
            ag = TAG_TO_AGENT.get(t, "vod_watcher")
            if note:
                notes_by_agent.setdefault(ag, []).append(f"[{t}] {note}")

    low_retention = [m for m in metrics if float(m.get("completion_pct") or 0.0) < 35.0 and int(m.get("views") or 0) >= 100]
    suggestions: dict[str, dict[str, list[str]]] = {}

    for tag, count in tag_counts.items():
        if count < 1:
            continue
        ag = TAG_TO_AGENT.get(tag, "vod_watcher")
        entry = suggestions.setdefault(ag, {"rules": [], "anti": []})
        if tag == "gancho_fraco":
            entry["rules"].append("Priorizar momentos com acao imediata nos primeiros 2 segundos do clipe.")
            entry["anti"].append("Evitar iniciar clipes em setup lento ou silencio sem reacao.")
        elif tag == "legenda_ruim":
            entry["rules"].append("Manter frases curtas (1-3 palavras) dentro da safe-area vertical.")
        elif tag == "enquadramento_visual":
            entry["rules"].append("Validar posicao da webcam/mira antes de aplicar crop vertical.")
        elif tag == "corte_ou_ritmo":
            entry["rules"].append("Ajustar limiar de tempo morto para preservar ritmo sem cortar falas.")

    if low_retention:
        entry = suggestions.setdefault("vod_watcher", {"rules": [], "anti": []})
        entry["rules"].append(
            f"Calibrar virality_score: {len(low_retention)} clipe(s) tiveram retencao < 35% apos publicacao."
        )

    applied_versions: dict[str, str] = {}
    if apply:
        for ag, data in suggestions.items():
            cur = load_prompt_config(base_dir, ag)
            merged_rules = list(cur.get("learned_rules") or []) + data["rules"]
            merged_anti = list(cur.get("anti_patterns") or []) + data["anti"]
            if merged_rules != cur.get("learned_rules") or merged_anti != cur.get("anti_patterns"):
                new_cfg = save_prompt_version(
                    base_dir,
                    ag,
                    learned_rules=merged_rules,
                    anti_patterns=merged_anti,
                    reason=f"Auto-melhoria baseada em {len(rejected)} rejeicoes e {len(metrics)} metricas",
                )
                applied_versions[ag] = str(new_cfg["version"])

    return {
        "rejected_count": len(rejected),
        "metrics_count": len(metrics),
        "tag_counts": tag_counts,
        "suggestions": suggestions,
        "applied_versions": applied_versions,
    }
