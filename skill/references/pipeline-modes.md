# Modos do Pipeline e Combinacoes Opcionais

Os dois agentes opcionais sao independentes e podem ser combinados livremente:

| Modo | Flags | Quando usar |
| --- | --- | --- |
| Completo | `--split-matches --cut-dead-time` | VODs longos (1h-8h) de LoL, Valorant, Deadlock com fila/lobby e pausas (separa partidas antes e corta tempo morto nos clipes apos o Watcher) |
| So Partidas | `--split-matches` | VODs multi-partida onde voce quer manter o ritmo natural de cada jogo |
| So Tempo Morto | `--cut-dead-time` | Remove silencio/tempo morto dos clipes descobertos/aprovados apos o Watcher |
| Direto TikTok | *(nenhuma)* | Clipes curtos, compilados ou lives sem necessidade de separar partidas/silencio |

## Comandos Standalone

- Separar partidas: `& $Editor split-matches <vod> --game lol --export-matches`
- Cortar tempo morto: `& $Editor cut-dead-time <vod> --out <limpo.mp4>`
- Apenas assistir e pontuar: `& $Editor watch <vod> --max-clips 10 --json`
- Produzir aprovados: `& $Editor produce --layout auto --workers 2 --json`
- Formatar clipe ja existente (sem VOD Watcher): `& $Editor format-clip <clipe.mp4> --layout auto` (aceita `--no-subtitles`, `--cut-dead-time`, `--start`, `--end`, `--hook`, `--watermark`, `--title`, `--llm-captions`, `--no-loudnorm`, `--no-verify`, `--json`)
- Apenas legendar clipe existente: `& $Editor subtitle-clip <clipe.mp4> --game valorant --hook "TITULO" --watermark "@canal"` (aceita `--no-loudnorm`, `--llm-captions`)
- Detectar layout em 1 frame: `& $Editor detect-layout <video.mp4>`
- Revisar/rejeitar com tags: `& $Editor review --list --json` e `& $Editor review --reject <ids> --tags gancho_fraco,legenda_ruim`
- Registrar metricas e evoluir/reverter prompts: `& $Editor log-metrics --clip-id <id> --views 1000 --completion 65`, `& $Editor self-improve --apply`, `& $Editor prompt-history --agent vod_watcher`, `& $Editor prompt-rollback --agent vod_watcher --version v1`
- Presets customizados: crie `presets/<jogo>.json` no diretorio do motor para adicionar estilos proprios sem editar Python.
