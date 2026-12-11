# Modos do Pipeline e Combinacoes Opcionais

Os dois agentes opcionais sao independentes e podem ser combinados livremente:

| Modo | Flags | Quando usar |
| --- | --- | --- |
| Completo | `--split-matches --cut-dead-time` | VODs longos (1h-8h) de LoL, Valorant, Deadlock com fila/lobby e pausas (separa partidas antes e corta tempo morto nos clipes apos o Watcher) |
| So Partidas | `--split-matches` | VODs multi-partida onde voce quer manter o ritmo natural de cada jogo |
| So Tempo Morto | `--cut-dead-time` | Remove silencio/tempo morto dos clipes descobertos/aprovados apos o Watcher |
| Direto TikTok | *(nenhuma)* | Clipes curtos, compilados ou lives sem necessidade de separar partidas/silencio |

## Comandos Standalone

- Separar partidas: `run_editor.ps1 split-matches <vod> --game lol --export-matches`
- Cortar tempo morto: `run_editor.ps1 cut-dead-time <vod> --out <limpo.mp4>`
- Apenas assistir e pontuar: `run_editor.ps1 watch <vod> --max-clips 10`
- Produzir aprovados: `run_editor.ps1 produce --layout auto`
- Formatar clipe ja existente (sem VOD Watcher): `run_editor.ps1 format-clip <clipe.mp4> --layout auto` (aceita `--no-subtitles`, `--cut-dead-time`, `--start`, `--end`, `--title`, `--llm-captions`, `--no-loudnorm`, `--no-verify`)
- Revisar/rejeitar com tags: `run_editor.ps1 review --reject <ids> --tags gancho_fraco,legenda_ruim`
- Registrar metricas e evoluir prompts: `run_editor.ps1 log-metrics --clip-id <id> --views 1000 --completion 65` e `run_editor.ps1 self-improve --apply`
