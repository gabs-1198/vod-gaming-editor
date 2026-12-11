---
name: vod-gaming-editor
description: >-
  Use this skill when the user wants to process long gaming VODs (1h-8h) to
  detect highlights (good plays, funny moments, viral clips), optionally split
  matches (LoL, Valorant, Deadlock), optionally cut dead time/silence, approve
  clips, edit approved clips into vertical 9:16 format, and burn synced
  subtitles post-editing with minimal token usage and fast execution.
---

# VOD Gaming Editor

Pipeline multi-agente rapido e ultra-economico em tokens para VODs de games (`1h` a `8h`) -> Clipes Verticais (`1080x1920`) com legenda sincronizada pos-edicao.

- **Motor local:** `C:\Users\Usuario\Downloads\Projetos\editor`
- **Wrapper universal:** [run_editor.ps1](./scripts/run_editor.ps1)

## Regra de Ouro do Fluxo

1. Sempre execute via `run_editor.ps1` (resolve a `.venv` automaticamente a partir de qualquer workspace).
2. **Os 2 agentes opcionais sao 100% independentes**:
   - `--split-matches` (Agente Opcional 1: separa partidas de LoL, Valorant, Deadlock, etc. antes do Watcher)
   - `--cut-dead-time` (Agente Opcional 2: remove silencio e tempo morto com 0 tokens **apos** a descoberta de clipes, focado apenas nos clipes descobertos/aprovados)
   - Voce pode usar os dois, apenas o 1, apenas o 2, ou nenhum (ideal para clipes diretos de TikTok).
3. **Ordem obrigatoria de producao**:
   - (`--split-matches` opcional) -> `VOD Watcher` -> salva candidatos (`pending_review`) -> (`--cut-dead-time` opcional nos clipes) -> **Aprovacao** (`approve` / `--auto-approve`) -> `Vertical Editor` (`*_vertical.mp4`, `-14 LUFS`, sem legenda) -> `Subtitle Sync` (`*_final.mp4` + sidecar `.srt`/`.vtt` + karaoke word-level) -> `Quality Verifier` (`*_verify.jpg`).
4. **Presets automaticos por `--game`**:
   - `lol` (Ilha das Lendas): facecam topo 40% + divisoria roxa + gameplay 60%; legenda 1-3 palavras centro-baixo.
   - `valorant` (TcK10): facecam topo 42,7% + gameplay 57,3%; legenda na divisoria com destaque verde-neon italico.
   - `deadlock` (Pinnkpawz): fundo borrado + gameplay 1:1 centralizada; sem legenda falada por padrao, aceita `--hook` e `--watermark`.

## Comandos Principais

```powershell
# Ajuda completa
& "C:\Users\Usuario\.agents\skills\vod-gaming-editor\scripts\run_editor.ps1" --help

# 1. Completo (Separador de Partidas + Tempo Morto + VOD Watcher)
run_editor.ps1 process "D:\vods\valorant_4h.mp4" --game valorant --split-matches --cut-dead-time

# 2. Apenas Separador de Partidas (sem cortar tempo morto)
run_editor.ps1 process "D:\vods\lol_3h.mp4" --game lol --split-matches

# 3. Apenas Removedor de Tempo Morto (sem separar partidas)
run_editor.ps1 process "D:\vods\deadlock_2h.mp4" --cut-dead-time

# 4. Direto para TikTok (sem opcionais, auto-aprovando e ja editando + legendando)
run_editor.ps1 process "D:\vods\clipe_rapido.mp4" --auto-approve

# 5. Revisar, aprovar e produzir clipes aprovados (Vertical Editor -> Subtitle Sync)
run_editor.ps1 review --list
run_editor.ps1 approve 1 2 3
run_editor.ps1 produce

# 6. Formatar um clipe ja existente direto para vertical 9:16 (pula o VOD Watcher)
run_editor.ps1 format-clip "D:\clipes\jogada_pronta.mp4"
run_editor.ps1 format-clip "D:\clipes\jogada_pronta.mp4" --layout gameplay_blurred_bg --no-subtitles --cut-dead-time

# 7. Ver consumo de tokens e performance por agente
run_editor.ps1 stats

# 8. Rejeitar com tags, registrar metricas pos-publicacao e evoluir prompts
run_editor.ps1 review --reject 4 --tags gancho_fraco,legenda_ruim
run_editor.ps1 log-metrics --clip-id 1 --platform tiktok --views 15000 --likes 900 --completion 68.5
run_editor.ps1 self-improve --apply
```

Consulte [pipeline-modes.md](./references/pipeline-modes.md) para detalhes das combinacoes opcionais e [token-optimization.md](./references/token-optimization.md) para entender o orcamento de tokens.
