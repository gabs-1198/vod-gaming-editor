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

1. Sempre execute via `run_editor.ps1` (resolve a `.venv` automaticamente a partir de qualquer workspace):
   ```powershell
   $Editor = "$env:USERPROFILE\.agents\skills\vod-gaming-editor\scripts\run_editor.ps1"
   ```
2. **Os 2 agentes opcionais sao 100% independentes**:
   - `--split-matches` (Agente Opcional 1: separa partidas de LoL, Valorant, Deadlock, etc. antes do Watcher)
   - `--cut-dead-time` (Agente Opcional 2: remove silencio e tempo morto com 0 tokens **apos** a descoberta de clipes, focado apenas nos clipes descobertos/aprovados)
   - Voce pode usar os dois, apenas o 1, apenas o 2, ou nenhum (ideal para clipes diretos de TikTok).
3. **Ordem obrigatoria de producao**:
   - (`--split-matches` opcional) -> `VOD Watcher` -> salva candidatos (`pending_review`) -> (`--cut-dead-time` opcional nos clipes) -> **Aprovacao** (`approve` / `--auto-approve`) -> `Vertical Editor` (`*_vertical.mp4`, `-14 LUFS`, sem legenda) -> `Subtitle Sync` (`*_final.mp4` + sidecar `.srt`/`.vtt` + karaoke word-level) -> `Quality Verifier` (`*_verify.jpg`).
   - Mesmo com `--no-subtitles`, se houver `--watermark` ou `--hook` ativo no preset, o overlay e aplicado sem legendar a fala.
4. **Presets automaticos por `--game` (e customizaveis em `presets/*.json`)**:
   - `lol` (Ilha das Lendas): facecam topo 40% + divisoria roxa + gameplay 60%; legenda 1-3 palavras centro-baixo.
   - `valorant` (TcK10): facecam topo 42,7% + gameplay 57,3%; legenda na divisoria com destaque verde-neon italico.
   - `deadlock` (Pinnkpawz): fundo borrado + gameplay 1:1 centralizada; sem legenda falada por padrao, aceita `--hook` (em `format-clip`/`subtitle-clip`) e `--watermark`.
   - Qualquer outro jogo pode ser configurado criando `presets/<jogo>.json` sem editar codigo Python.

## Comandos Principais

```powershell
$Editor = "$env:USERPROFILE\.agents\skills\vod-gaming-editor\scripts\run_editor.ps1"

# Ajuda completa
& $Editor --help

# 1. Completo (Separador de Partidas + Tempo Morto + VOD Watcher)
& $Editor process "D:\vods\valorant_4h.mp4" --game valorant --split-matches --cut-dead-time

# 2. Apenas Separador de Partidas (sem cortar tempo morto)
& $Editor process "D:\vods\lol_3h.mp4" --game lol --split-matches

# 3. Apenas Removedor de Tempo Morto (sem separar partidas)
& $Editor process "D:\vods\deadlock_2h.mp4" --cut-dead-time

# 4. Direto para TikTok (sem opcionais, auto-aprovando e ja editando + legendando em paralelo)
& $Editor process "D:\vods\clipe_rapido.mp4" --auto-approve --workers 2

# 5. Revisar (com --json para agentes), aprovar e produzir clipes aprovados
& $Editor review --list --json
& $Editor approve 1 2 3
& $Editor produce --workers 2 --watermark "@meu_canal"

# 6. Formatar um clipe ja existente direto para vertical 9:16 (pula o VOD Watcher)
& $Editor format-clip "D:\clipes\jogada_pronta.mp4" --hook "CLUTCH INSANO" --watermark "@meu_canal"
& $Editor format-clip "D:\clipes\jogada_pronta.mp4" --layout gameplay_blurred_bg --no-subtitles --cut-dead-time

# 7. Apenas legendar um clipe ja vertical ou detectar layout
& $Editor subtitle-clip "D:\clipes\clipe_vertical.mp4" --game valorant --hook "OLHA ISSO"
& $Editor detect-layout "D:\vods\gameplay.mp4"

# 8. Qualidade de audio: analisar, nivelar dinamica e normalizar volume (0 tokens)
& $Editor audio-quality "D:\clipes\jogada.mp4" --analyze-only --json
& $Editor audio-quality "D:\clipes\jogada.mp4" --profile social --mode auto

# 8. Ver consumo de tokens e performance por agente
& $Editor stats --json

# 9. Rejeitar com tags, registrar metricas pos-publicacao e evoluir/reverter prompts
& $Editor review --reject 4 --tags gancho_fraco,legenda_ruim
& $Editor log-metrics --clip-id 1 --platform tiktok --views 15000 --likes 900 --completion 68.5
& $Editor self-improve --apply
& $Editor prompt-history --agent vod_watcher
& $Editor prompt-rollback --agent vod_watcher --version v1

# 10. Sincronizar skill global
& $Editor skill-sync --check
```

Consulte [pipeline-modes.md](./references/pipeline-modes.md) para detalhes das combinacoes opcionais e [token-optimization.md](./references/token-optimization.md) para entender o orcamento de tokens.
