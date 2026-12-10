# Otimizacao Extrema de Tokens e Velocidade

1. **Streaming O(1) RAM (0 tokens)**:
   - `core/media.py` calcula RMS de audio e atividade visual (`160x90`) via pipe do FFmpeg em chunks, sem carregar horas de video na RAM.
2. **Hotspots antes de LLM (0 tokens)**:
   - Em vez de enviar 8 horas de transcricao para a API, o `VOD Watcher` seleciona as janelas de pico energetico e roda `faster-whisper` local apenas nelas (modo `hybrid`).
3. **Contact Sheets em vez de frames soltos**:
   - `Match Splitter` envia apenas 1-2 grades JPEG `4x4` para `MODEL_FAST` (`gemini-3.5-flash-lite`).
4. **Layout em 1 unico frame cacheado**:
   - `Layout Detector` analisa apenas 1 frame por VOD e salva no SQLite (`vods.layout_json`). Com `--layout`, gasta 0 tokens.
5. **Subtitle Sync pos-edicao (0 tokens por padrao)**:
   - Transcreve o clipe curto ja editado (`*_vertical.mp4`) localmente com `faster-whisper` e destaca palavras de impacto com heuristica local (0 tokens) e `-c:a copy`.
