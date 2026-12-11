# VOD Gaming Editor (`vod-gaming-editor`)

Pipeline multi-agente otimizado para **máxima velocidade** e **economia extrema de tokens** na transformação de VODs longos de games (1h a 8h) em clipes verticais (`1080x1920`) com legenda sincronizada pós-edição.

## Arquitetura dos Agentes

1. **[Opcional 1] `match_splitter.py` (`--split-matches`)**:
   - Reconhece início e fim de partidas em **LoL, Valorant, Deadlock** e outros jogos.
   - Faz varredura visual local em `160x90` (0 tokens) e valida transições em 1–2 contact sheets com `MODEL_FAST`.
2. **[Opcional 2] `dead_time_cutter.py` (`--cut-dead-time`)**:
   - **0 tokens**: roda **após a descoberta de clipes** (focado apenas nos clipes descobertos/aprovados), removendo silêncio e tempo morto interno combinando RMS de áudio + atividade visual (`audio_visual`) para não cortar *clutches* silenciosos.
3. **[Core 1] `vod_watcher.py` (`watch` / `process`)**:
   - Assiste VODs de 1h–8h em streaming O(1) RAM: detecta hotspots de energia (0 tokens), transcreve apenas as janelas quentes com `faster-whisper` local (0 tokens) e classifica jogadas boas, engraçadas ou virais em 1–2 chamadas compactas ao `MODEL_FAST`.
4. **Gate de Aprovação (`review` / `approve` / `--auto-approve`)**:
   - Apenas clipes aprovados seguem para edição vertical.
5. **[Core 2] `vertical_editor.py`**:
   - Edita **somente clipes aprovados** para `1080x1920` (com ou sem facecam) **sem legenda** (`*_vertical.mp4`), usando NVENC quando disponível e aplicando automaticamente o preset visual do jogo (`--game lol | valorant | deadlock`).
6. **[Core 3] `subtitle_sync.py`**:
   - Roda **sempre depois** do Editor Vertical sobre o `*_vertical.mp4`, garantindo sincronia exata entre áudio e legenda mesmo após cortes de tempo morto (`*_final.mp4`), com tipografia/posição própria por jogo.

## Presets Automáticos por Jogo (`--game`)

A duração de cada clipe não é limitada por jogo: o `VOD Watcher` decide livremente quanto tempo o clipe deve durar para reter o máximo de engajamento do setup ao desfecho (respeitando apenas o teto global `MAX_CLIP_SEC` ou `--max-clip-sec`).

- **`lol` (estilo Ilha das Lendas):** Facecam no **topo (40%)** + divisória roxa (`#7B3FE4`, 4px) + gameplay na **base (60%)** centralizada na fight (ou crop full-screen 9:16 sem cam); legenda de 1–3 palavras no centro-baixo com destaque amarelo.
- **`valorant` (estilo TcK10):** Facecam no **topo (42,7%)** + gameplay na **base (57,3%)** com mira centralizada; legenda na **divisória** (1–4 palavras, destaque verde-neon em itálico).
- **`deadlock` (estilo Pinnkpawz):** Fundo borrado + gameplay **1:1 centralizada (~56%)**; sem legenda falada por padrão (0s/0 tokens de Whisper), com suporte a `--hook` no topo borrado e `--watermark` (ou `CHANNEL_HANDLE` no `.env`) na base borrada.

## Modos de Uso Rápido

```powershell
# 1. Completo com os dois agentes opcionais (ex: VOD de 4h de Valorant)
python main.py process "D:\vods\valorant_4h.mp4" --game valorant --split-matches --cut-dead-time

# 2. Apenas Separador de Partidas (sem cortar tempo morto)
python main.py process "D:\vods\lol_3h.mp4" --game lol --split-matches

# 3. Apenas Removedor de Tempo Morto (sem separar partidas)
python main.py process "D:\vods\deadlock_2h.mp4" --cut-dead-time

# 4. Direto para clipes de TikTok (sem nenhum dos dois opcionais, auto-aprovando)
python main.py process "D:\vods\stream_highlights.mp4" --auto-approve

# 5. Aprovar clipes manualmente e produzir (Editor Vertical -> Subtitle Sync)
python main.py review --list
python main.py approve 1 2 3
python main.py produce

# 6. Formatar um clipe ja existente direto para TikTok/Reels/Shorts (pula o VOD Watcher)
python main.py format-clip "D:\clipes\jogada_pronta.mp4"
python main.py format-clip "D:\clipes\jogada_pronta.mp4" --layout gameplay_blurred_bg --no-subtitles --cut-dead-time

# 7. Apenas legendar um clipe existente (sem recorte vertical) ou detectar layout
python main.py subtitle-clip "D:\clipes\clipe_vertical.mp4" --llm-captions
python main.py detect-layout "D:\vods\gameplay.mp4"
```

## Interface Interativa no PowerShell

Para usar todos os agentes e scripts sem decorar comandos, informe apenas o caminho do clipe/VOD:

```powershell
# Abre a interface pedindo o caminho do clipe (aceita arrastar o arquivo no terminal)
.\editor_ui.ps1

# Ou passe o caminho direto por parametro
.\editor_ui.ps1 "D:\clipes\jogada_pronta.mp4"
```

Voce tambem pode dar duplo clique ou arrastar um arquivo `.mp4`/`.mkv` direto em cima de `iniciar_editor.bat`.
