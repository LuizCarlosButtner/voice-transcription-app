# Changelog — Voice Transcription App

Todas as mudanças notáveis deste projeto são documentadas neste arquivo, seguindo o padrão [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/).

---

## [3.2.0] - 2026-12-29

### Melhorado
- **Design System Unificado do Painel Web (`frontend/index.html`, `frontend/css/style.css`, `frontend/js/app.js`)**:
  - Reestruturação completa da aba **Preferências & Animações** com pílulas de navegação rápida, `<fieldset class="grupo-preferencias">` sem corte de borda por `<legend>`, grades de formulário alinhadas sem mistura de switches com inputs numéricos, `appearance: none` padronizado em `<select>` e barra sticky de salvamento com indicador de alterações pendentes.
  - **Galeria de 15 Animações de Inserção no Cursor + Ondas + Toasts agora em destaque nas Preferências**: palco de destaque do personagem selecionado, filtros por categoria (`Energia & Magia`, `Portal Redemoinho`, `Arremesso & Colisão`, `Sorteio & Off`) e acesso rápido no **Estúdio** (`#resumo-visual-estudio`).
  - **Submenu `✨ Animação no Cursor` na barra de menus do macOS (`backend/status_icon.py`)**: seleção direta dos 15 personagens, `Aleatório`, `Desativado`, intensidade (`Sutil`/`Normal`) e prévia imediata.
  - Marcas clicáveis matematicamente proporcionais (`Off`, `30s`, `1 min` ... `5 min`) no slider de fatias, cabeçalho `Cache-Control: no-cache, must-revalidate` + `?v=3.2.0` para evitar CSS/JS cacheado e suporte completo a `forced-colors` e atualização dinâmica de `<title>`.
  - Novo teste automatizado de integridade estrutural do DOM e cache-busting (`115/115` testes passando).

---

## [3.1.0] - 2026-12-28

### Adicionado
- **Roteador Groq BYOK com escopos isolados (`stt`, `llm`, `decisao`)**:
  - Migração automática do estado de molho `v1 → v2` preservando chaves e limpando molhos indevidos de `LLM HTTP 429` sobre o escopo `stt`.
  - Escada configurável padrão **`5 min → 10 min → 2 h → 12 h → Quarentena Permanente`** (`429`, `403`, `503` acionam molho imediato; `401` bloqueia `stt` + `llm`).
  - Invariante garantido: jamais cai no Whisper local enquanto houver chave Groq livre no escopo `stt`; falha de LLM nunca trava a entrega do texto bruto.
  - Script de verificação local ao vivo `scripts/testar_roteamento_ao_vivo.py`.
- **Anti-alucinação em silêncio em 3 camadas & VAD v2**:
  - Filtro passa-banda vocal Butterworth 2ª ordem (`350–3400 Hz`, invariante a 16/48 kHz) com razão espectral vocal em `backend/recorder.py` (`possui_fala_real()` e `encontrar_ponto_corte_pausa()`), atingindo `35/35` na detecção de fala real e `38/38` cortes em pausa limpa.
  - Telemetria `verbose_json` na Groq (`no_speech_prob`, `avg_logprob`, `compression_ratio`) com fallback automático para `json`.
  - Filtro pós-STT `filtrar_alucinacao_whisper()` descartando `[MÚSICA DE FUNDO]`, `♪` e frases fantasma.
  - Slider fluido de fatias **`30s – 5 min`** (padrão `1 min`): arrastar abaixo de `30s` gruda em `0` e desliga o fatiamento; religar retorna automaticamente para `1 min`.
- **Verificador de Continuidade de Frase (`Gemini Decision 2` → `Laya Local` → `VAD`)**:
  - `backend/verificador_continuidade.py` com cofre dedicado `cofre_decisao.json` (`chmod 0600`), quarentena isolada no escopo `decisao`, buffer de costura sem duplicação de palavras e rotas `/decisao/status`, `/decisao/chave`, `/decisao/testar`.
  - `backend/trabalhador_laya_local.py` (subprocesso JSONL sob demanda com auto-encerramento por inatividade e guarda-costas no boot monitorando `laya-worker` `:8323` sem desinstalá-lo).
  - 11ª etapa `verificador_continuidade_e_laya` no protocolo de autoteste de boot.
- **Toasts com curva de recuo, duração dinâmica e Central de Notificações (`🔔`)**:
  - Recuo sutil à esquerda (`-14px` em `0–60ms`) seguido de saída acelerada à direita (`60–260ms`, 60fps real), respeitando *Reduzir Movimento*.
  - Duração dinâmica do toast *"Clique para copiar (Cmd+V)"*: `30s` para gravações `< 5 min` e `60s` para gravações `≥ 5 min`.
  - `backend/central_notificacoes.py` (`notificacoes.json` `0600`), rotas `/notificacoes*`, ícone vetorial de sininho, aba Alertas no Painel Web e item `🔔 Alertas (N)` na barra de menus.
- **Motor de Animações de Inserção no Cursor (`backend/animacoes_insercao.py`)**:
  - 15 personagens/estilos vetoriais originais (SVG + PNG `@2x` 128×128 em `assets/animacoes/`) distribuídos em 7 arquétipos físicos (`raio`, `portal_redemoinho`, `arremesso`, `feixe_energia`, `magia`, `colisao`, `agua`), disparados na coordenada real do caret (`AXSelectedTextRange` → `AXBoundsForRange`).
  - Galeria interativa no Painel Web com prévia imediata **Testar no input** e rotas `/visual/animacoes-insercao` e `/visual/testar-animacao-insercao`.
- **Auditoria de Velocidade e Otimizações (`backend/metricas_desempenho.py`)**:
  - Coletor `p50`/`p95` por etapa exposto em `GET /desempenho`.
  - Pool HTTP persistente keep-alive na Groq (`-200,3 ms / -43,0%` por chamada), tempos otimizados de colagem (`-40 ms` mantendo margem segura para Electron), bypass local `0 ms` para frases verbatim curtas, cache curto em `GET /status` com invalidação em rotas mutáveis/observadores, throttle de 30 fps fora de transições no overlay e inicialização do atalho global antes do autoteste (`< 50 ms`).
- **CI/CD & Governança**:
  - Pipeline `.github/workflows/testes.yml` em `macos-latest` e template `.github/pull_request_template.md`.

---

## [3.0.0] - 2026-12-28

### Adicionado
- Primeira geração do roteador Groq BYOK multi-chave com cofre `0600` e molho progressivo.
- Toasts nativos empilhados em prédio com barra de progresso semáforo (`Verde → Amarelo → Vermelho`), hover com botão `×` e clique para fechar.
- Transcrição e inserção progressivas por fatias em streaming FIFO.
- Sistema de logs estruturados rotativos `aplicativo.log` (`0600`) com aba dedicada no Painel Web.
- Protocolo de autoteste de 10 etapas com auto-reparo e validação de segurança local.

---

## [2.0.0] - 2026-11-13

### Adicionado
- 5 estilos de overlay nativo reativo a 13 bandas FFT reais (`ondas_fluida`, `barras_wave`, `sanfona_fft`, `gemini_barras`, `capsula_superwhisper`).
- Caça inteligente de input `AXWebArea` para navegadores Chromium/Safari e apps Electron.
- Bolha de recuperação clicável e backup contínuo em OGG Vorbis.

---

## [1.0.0] - 2026-11-01

### Adicionado
- Lançamento inicial do Voice Transcription App para macOS: daemon local FastAPI, barra de menus nativa (`rumps`), 3 modos de atalho (`hibrido`, `segurar`, `alternar`), 4 tons de reescrita e tradução PT ➔ EN.
