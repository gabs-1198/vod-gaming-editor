"""Relatorio diario das mudancas do projeto, performance de edicao e envio opcional ao GitHub."""

from __future__ import annotations

import argparse
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_FILE = BASE_DIR / "logs" / "pipeline.log"
DB_FILE = BASE_DIR / "data" / "editor.db"
REPORTS_DIR = BASE_DIR / "logs" / "reports"

RE_LOG_LINE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})\s+\[(\w+)\]\s+([^:]+):\s+(.*)$"
)
RE_EDIT_CLIP = re.compile(r"Clipe\s+#(\d+)\s+editado\s+em\s+([\d.]+)s\s*->\s*(.+)$")
RE_SUB_CLIP = re.compile(r"Clipe\s+#(\d+)\s+legendado\s+em\s+([\d.]+)s\s*->\s*(.+)$")
RE_LLM_OK = re.compile(
    r"\[LLM:([^\]]+)\]\s+OK\s+em\s+([\d.]+)s\s+\((\d+)\s+in\s*/\s*(\d+)\s+out\s+tokens\)"
)


def _run_git(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def collect_git_changes() -> dict[str, Any]:
    """Coleta status, diff stat, commits de hoje e commits pendentes de push."""
    _, branch, _ = _run_git(["branch", "--show-current"])
    _, status_raw, _ = _run_git(["status", "--short"])
    _, diff_stat, _ = _run_git(["diff", "--stat"])
    _, staged_stat, _ = _run_git(["diff", "--cached", "--stat"])
    _, commits_today, _ = _run_git(["log", "--since=midnight", "--oneline"])
    code_up, unpushed, _ = _run_git(["log", "@{u}..HEAD", "--oneline"])
    if code_up != 0:
        unpushed = ""

    status_lines = [line for line in status_raw.splitlines() if line.strip()]
    return {
        "branch": branch or "main",
        "status_lines": status_lines,
        "diff_stat": diff_stat,
        "staged_stat": staged_stat,
        "commits_today": [c for c in commits_today.splitlines() if c.strip()],
        "unpushed_commits": [c for c in unpushed.splitlines() if c.strip()],
    }


def collect_log_performance(target_date: str) -> dict[str, Any]:
    """Extrai metricas de edicao, legendagem e LLM do logs/pipeline.log."""
    result: dict[str, Any] = {
        "exists": LOG_FILE.exists(),
        "date_used": target_date,
        "fallback_latest_date": False,
        "edits": [],
        "subtitles": [],
        "llm_calls": [],
        "errors": [],
        "warnings": [],
    }
    if not LOG_FILE.exists():
        return result

    lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    parsed: list[tuple[str, str, str, str, str]] = []
    dates_seen: list[str] = []
    for line in lines:
        m = RE_LOG_LINE.match(line.strip())
        if not m:
            continue
        dt_str, tm_str, level, logger_name, msg = m.groups()
        parsed.append((dt_str, tm_str, level, logger_name, msg))
        if dt_str not in dates_seen:
            dates_seen.append(dt_str)

    if not parsed:
        return result

    day_entries = [p for p in parsed if p[0] == target_date]
    if not day_entries and dates_seen:
        latest = dates_seen[-1]
        day_entries = [p for p in parsed if p[0] == latest]
        result["date_used"] = latest
        result["fallback_latest_date"] = True

    for _, tm_str, level, _, msg in day_entries:
        if level == "ERROR":
            result["errors"].append(f"[{tm_str}] {msg}")
        elif level == "WARNING":
            result["warnings"].append(f"[{tm_str}] {msg}")

        if m_edit := RE_EDIT_CLIP.search(msg):
            result["edits"].append(
                {
                    "clip": int(m_edit.group(1)),
                    "sec": float(m_edit.group(2)),
                    "file": m_edit.group(3).strip(),
                }
            )
        elif m_sub := RE_SUB_CLIP.search(msg):
            result["subtitles"].append(
                {
                    "clip": int(m_sub.group(1)),
                    "sec": float(m_sub.group(2)),
                    "file": m_sub.group(3).strip(),
                }
            )
        elif m_llm := RE_LLM_OK.search(msg):
            result["llm_calls"].append(
                {
                    "agent": m_llm.group(1),
                    "sec": float(m_llm.group(2)),
                    "in_tokens": int(m_llm.group(3)),
                    "out_tokens": int(m_llm.group(4)),
                }
            )

    return result


def collect_db_performance(target_date: str) -> dict[str, Any]:
    """Consulta resumo de VODs, clipes e execucoes de agentes no SQLite."""
    info: dict[str, Any] = {"exists": DB_FILE.exists()}
    if not DB_FILE.exists():
        return info

    conn = sqlite3.connect(str(DB_FILE), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        info["vods_today"] = conn.execute(
            "SELECT COUNT(*) FROM vods WHERE created_at LIKE ?", (f"{target_date}%",)
        ).fetchone()[0]
        info["vods_total"] = conn.execute("SELECT COUNT(*) FROM vods").fetchone()[0]

        clips_today = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM clips WHERE updated_at LIKE ? GROUP BY status",
            (f"{target_date}%",),
        ).fetchall()
        info["clips_today_by_status"] = {r["status"]: r["cnt"] for r in clips_today}

        runs_today = conn.execute(
            """
            SELECT agent, status, COUNT(*) AS cnt,
                   COALESCE(AVG(latency_ms), 0) AS avg_ms,
                   COALESCE(SUM(input_tokens), 0) AS in_tok,
                   COALESCE(SUM(output_tokens), 0) AS out_tok
            FROM agent_runs
            WHERE created_at LIKE ?
            GROUP BY agent, status
            """,
            (f"{target_date}%",),
        ).fetchall()
        info["agent_runs_today"] = [dict(r) for r in runs_today]

        if not runs_today:
            last_row = conn.execute(
                "SELECT MAX(substr(created_at, 1, 10)) AS last_day FROM agent_runs"
            ).fetchone()
            info["last_agent_run_day"] = last_row["last_day"] if last_row else None
    finally:
        conn.close()

    return info


def _fmt_stats(values: list[float]) -> str:
    if not values:
        return "sem registros"
    total = sum(values)
    avg = total / len(values)
    return (
        f"{len(values)}x | total: {total:.1f}s | media: {avg:.1f}s "
        f"| min: {min(values):.1f}s | max: {max(values):.1f}s"
    )


def build_report(target_date: str) -> tuple[str, dict[str, Any]]:
    git_info = collect_git_changes()
    log_perf = collect_log_performance(target_date)
    db_perf = collect_db_performance(target_date)

    lines: list[str] = []
    lines.append("=" * 68)
    lines.append(f"  RELATORIO DIARIO DO PROJETO - {target_date} ({datetime.now().strftime('%H:%M')})")
    lines.append("=" * 68)

    # 1. Mudancas no projeto
    lines.append("")
    lines.append("[1] MUDANCAS NO PROJETO (Git)")
    lines.append(f"  Branch atual: {git_info['branch']}")

    if git_info["commits_today"]:
        lines.append(f"  Commits feitos hoje ({len(git_info['commits_today'])}):")
        for c in git_info["commits_today"]:
            lines.append(f"    - {c}")
    else:
        lines.append("  Commits feitos hoje: nenhum")

    if git_info["status_lines"]:
        lines.append(f"  Alteracoes nao commitadas ({len(git_info['status_lines'])} arquivos):")
        for s in git_info["status_lines"]:
            lines.append(f"    {s}")
    else:
        lines.append("  Alteracoes nao commitadas: nenhuma (working tree limpo)")

    if git_info["diff_stat"]:
        lines.append("  Resumo do diff (unstaged):")
        for d in git_info["diff_stat"].splitlines():
            lines.append(f"    {d}")

    if git_info["staged_stat"]:
        lines.append("  Resumo do diff (staged):")
        for d in git_info["staged_stat"].splitlines():
            lines.append(f"    {d}")

    if git_info["unpushed_commits"]:
        lines.append(f"  Commits locais aguardando push ({len(git_info['unpushed_commits'])}):")
        for c in git_info["unpushed_commits"]:
            lines.append(f"    - {c}")

    # 2. Performance da edicao de videos
    lines.append("")
    lines.append("[2] PERFORMANCE NA EDICAO DE VIDEOS")
    if not log_perf["exists"]:
        lines.append("  Log pipeline.log nao encontrado.")
    else:
        if log_perf["fallback_latest_date"]:
            lines.append(
                f"  (Sem edicoes em {target_date}; exibindo ultima sessao registrada em {log_perf['date_used']})"
            )
        else:
            lines.append(f"  Sessao analisada: {log_perf['date_used']}")

        edit_secs = [e["sec"] for e in log_perf["edits"]]
        sub_secs = [s["sec"] for s in log_perf["subtitles"]]
        lines.append(f"  Editor Vertical : {_fmt_stats(edit_secs)}")
        lines.append(f"  Subtitle Sync   : {_fmt_stats(sub_secs)}")

        if log_perf["edits"] and log_perf["subtitles"]:
            sub_by_clip = {s["clip"]: s["sec"] for s in log_perf["subtitles"]}
            combined = [
                e["sec"] + sub_by_clip[e["clip"]]
                for e in log_perf["edits"]
                if e["clip"] in sub_by_clip
            ]
            if combined:
                lines.append(f"  Pipeline total/clipe (Edicao + Legenda): {_fmt_stats(combined)}")

        if log_perf["llm_calls"]:
            by_agent: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for call in log_perf["llm_calls"]:
                by_agent[call["agent"]].append(call)
            lines.append("  Chamadas LLM:")
            for agent, calls in by_agent.items():
                secs = [c["sec"] for c in calls]
                in_tok = sum(c["in_tokens"] for c in calls)
                out_tok = sum(c["out_tokens"] for c in calls)
                lines.append(
                    f"    - {agent}: {len(calls)}x | media {sum(secs)/len(secs):.1f}s "
                    f"| tokens: {in_tok} in / {out_tok} out"
                )

        if log_perf["warnings"]:
            lines.append(f"  Warnings ({len(log_perf['warnings'])}):")
            for w in log_perf["warnings"][:5]:
                lines.append(f"    ! {w}")
        if log_perf["errors"]:
            lines.append(f"  Erros ({len(log_perf['errors'])}):")
            for err in log_perf["errors"][:5]:
                lines.append(f"    X {err}")
        if not log_perf["warnings"] and not log_perf["errors"]:
            lines.append("  Erros/Warnings no log: 0")

    if db_perf.get("exists"):
        lines.append("")
        lines.append("[3] BANCO DE DADOS (editor.db)")
        lines.append(
            f"  VODs registrados: {db_perf['vods_today']} hoje / {db_perf['vods_total']} total"
        )
        if db_perf["clips_today_by_status"]:
            status_str = ", ".join(
                f"{k}: {v}" for k, v in db_perf["clips_today_by_status"].items()
            )
            lines.append(f"  Clipes atualizados hoje: {status_str}")
        else:
            lines.append("  Clipes atualizados hoje: nenhum")

        if db_perf["agent_runs_today"]:
            lines.append("  Execucoes de agentes hoje:")
            for r in db_perf["agent_runs_today"]:
                lines.append(
                    f"    - {r['agent']} ({r['status']}): {r['cnt']}x | "
                    f"latencia media {r['avg_ms']:.0f}ms | "
                    f"{r['in_tok']} in / {r['out_tok']} out tokens"
                )
        elif db_perf.get("last_agent_run_day"):
            lines.append(f"  Ultima execucao de agente registrada: {db_perf['last_agent_run_day']}")

    lines.append("=" * 68)
    return "\n".join(lines), git_info


def save_report(report_text: str, target_date: str) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORTS_DIR / f"relatorio_{target_date}.txt"
    report_path.write_text(report_text + "\n", encoding="utf-8")
    return report_path


def prompt_and_push(git_info: dict[str, Any], target_date: str) -> None:
    has_uncommitted = bool(git_info["status_lines"])
    has_unpushed = bool(git_info["unpushed_commits"])

    if not has_uncommitted and not has_unpushed:
        print("\nNenhuma mudanca pendente para subir ao GitHub.")
        return

    print("\nExistem mudancas prontas para envio ao GitHub:")
    if has_uncommitted:
        print(f"  - {len(git_info['status_lines'])} arquivo(s) com alteracoes locais nao commitadas")
    if has_unpushed:
        print(f"  - {len(git_info['unpushed_commits'])} commit(s) local(is) aguardando push")

    answer = input("\nDeseja subir todas as mudancas para o GitHub agora? [s/N]: ").strip().lower()
    if answer not in {"s", "sim", "y", "yes"}:
        print("Ok! Nenhuma alteracao foi enviada ao GitHub.")
        return

    if has_uncommitted:
        default_msg = f"chore: daily update {target_date}"
        custom_msg = input(f"Mensagem do commit (Enter para '{default_msg}'): ").strip()
        commit_msg = custom_msg or default_msg

        code, out, err = _run_git(["add", "-A"])
        if code != 0:
            print(f"Erro ao executar git add: {err or out}")
            return

        code, out, err = _run_git(["commit", "-m", commit_msg])
        if code != 0:
            print(f"Erro ao executar git commit: {err or out}")
            return
        print(f"Commit criado: {commit_msg}")

    branch = git_info["branch"]
    print(f"Enviando para origin/{branch}...")
    code, out, err = _run_git(["push", "origin", branch])
    if code != 0:
        print(f"Erro ao fazer push: {err or out}")
        return
    print("Push concluido com sucesso!")
    if out:
        print(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Relatorio diario e push opcional para GitHub")
    parser.add_argument("--date", default=date.today().isoformat(), help="Data YYYY-MM-DD")
    parser.add_argument(
        "--no-prompt",
        action="store_true",
        help="Apenas exibe e salva o relatorio, sem perguntar sobre push",
    )
    parser.add_argument(
        "--pause",
        action="store_true",
        help="Aguarda Enter antes de fechar o terminal ao final",
    )
    args = parser.parse_args()

    report_text, git_info = build_report(args.date)
    report_path = save_report(report_text, args.date)

    print(report_text)
    print(f"\nRelatorio salvo em: {report_path}")

    if not args.no_prompt:
        try:
            prompt_and_push(git_info, args.date)
        except (EOFError, KeyboardInterrupt):
            print("\nOperacao cancelada pelo usuario.")

    if args.pause:
        try:
            input("\nPressione Enter para fechar...")
        except (EOFError, KeyboardInterrupt):
            pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
