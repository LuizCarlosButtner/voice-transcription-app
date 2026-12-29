# Voice Transcription App

[![Plataforma](https://img.shields.io/badge/macOS-13%2B%20Nativo-111827?logo=apple&logoColor=white)](https://www.apple.com/macos/)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI%20Loopback-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Testes](https://img.shields.io/badge/Testes-115%20Automatizados-16A34A?logo=pytest&logoColor=white)](.github/workflows/testes.yml)
[![Licença](https://img.shields.io/badge/Licen%C3%A7a-MIT-6366F1)](LICENSE)

**Ditador de voz universal de baixíssima latência para macOS** com roteamento automático multi-chave (**BYOK estilo OpenRouter**), quarentena isolada por escopo (`STT`, `LLM`, `Decisão`), anti-alucinação em 3 camadas, corte semântico de frases com **Gemini Decision 2 + failover Laya local + VAD v2**, animações vetoriais de inserção no cursor e painel web moderno em tempo real.

> Fale em português (ou traduza instantaneamente PT ➔ EN) e veja o texto surgir direto no campo focado de qualquer aplicativo — terminal, navegador, IDE, Slack, Notion ou editor nativo — sem roubar foco e sem perder um único áudio longo.

---

## Arquitetura do Pipeline

```mermaid
flowchart LR
    MIC["Microfone Real<br/>(filtro anti-virtual)"] --> PRE["Filtro vocal 350–3400Hz<br/>Anti-alucinação Camada 1"]
    PRE --> VAD["VAD v2 + Slider<br/>30s–5min (padrão 1min)"]
    VAD --> BYOK["Roteador Groq BYOK<br/>Escopo STT (4+ chaves)"]
    BYOK -- "Todas esgotadas<br/>(emergência)" --> LOCAL["Whisper Local /<br/>Apple Speech"]
    BYOK --> FILTRO["Camadas 2 & 3<br/>verbose_json + filtro pós-STT"]
    LOCAL --> FILTRO
    FILTRO --> CONT["Verificador de Continuidade<br/>Decision 2 → Laya Local → VAD"]
    CONT --> LLM["Reescritor de Tom / PT→EN<br/>Escopo LLM (isolado do STT)"]
    LLM --> AX["Caçador de Input AX<br/>+ Coordenada real do caret"]
    AX --> COLAR["Colagem Segura (Cmd+V)<br/>+ Animação no Cursor (60fps)"]
```

---

## Principais Recursos

### 1. Roteamento Multi-Chave Groq BYOK com Escopos Isolados (`STT` vs. `LLM`)
- **Prioridade absoluta na nuvem Groq (`whisper-large-v3-turbo`)**: o aplicativo **nunca** cai no Whisper local enquanto existir qualquer chave Groq livre no escopo `stt`. O Whisper local atua estritamente como emergência quando todo o pool estiver em molho.
- **Escopos totalmente independentes (`stt`, `llm`, `decisao`)**: um `HTTP 429` no modelo LLM de pontuação/reescrita **jamais** coloca a chave em molho para transcrição `stt` — o texto bruto transcrito segue direto para o cursor sem travar o fluxo.
- **Escada progressiva de molho + Quarentena Permanente**:
  - `429` (cota), `403` ou `503` acionam molho imediato na escada configurável **`5 min → 10 min → 2 h → 12 h`** (padrão).
  - Se a chave falhar novamente após cumprir o teto de `12 h`, entra em **Quarentena Permanente** (evitando desperdiçar requisições por dias) e emite alertas na **Central de Notificações (`🔔`)** no máximo **2× por dia** (com intervalo mínimo de 4 h), além de um toast clicável de alerta de modelo.
  - Liberação manual de uma chave ou de todo o pool a um clique no Painel Web ou via `POST /chaves-groq/liberar-molho`.
- **Cofre local seguro (`chmod 0600`)**: chaves ficam em `~/.voice-transcription/cofre_chaves.json`, nunca em variáveis expostas, logs ou Git, com redação automática de padrões `gsk_`, `AIza`, `AQ.` e `Bearer`.

### 2. Anti-Alucinação em Silêncio (3 Camadas), VAD v2 e Slider de Fatias (`30s–5min`)
- **Camada 1 — Filtro Passa-Banda Vocal (`possui_fala_real`)**: filtro Butterworth 2ª ordem (`350–3400 Hz`, invariante a 16/48 kHz) + razão espectral vocal que remove zumbido elétrico (`< 350 Hz`) e chiado agudo (`> 3400 Hz`) antes de chamar a API, rejeitando silêncio, ruído branco, ventilador e cliques de teclado (`35/35` áudios reais separados com 100% de precisão).
- **Camada 2 — Telemetria `verbose_json`**: analisa `no_speech_prob`, `avg_logprob` e `compression_ratio` por segmento retornado pelo Whisper (com fallback transparente para `json`).
- **Camada 3 — Filtro Pós-STT**: descarta alucinações conhecidas do Whisper (`[MÚSICA DE FUNDO]`, `♪`, créditos fantasma de YouTube e interjeições isoladas em silêncio).
- **VAD v2 calibrado**: encontra pausas naturais entre palavras com pré-ênfase vocal e sobreposição de segurança (`±1s`), elevando a taxa de corte em pausa limpa de `0/38 (0%)` para **`38/38 (100%)`** em gravações reais longas.
- **Slider fluido de fatias (`30s` até `5 min`, padrão `1 min`)**: arrastar abaixo de `30s` gruda automaticamente em `0` (desligando o fatiamento); religar o switch retorna imediatamente para `1 min`.

### 3. Verificador de Continuidade de Frase (`Decision 2` → `Laya Local` → `VAD`)
- Evita que palavras ou frases fiquem cortadas entre fatias consecutivas usando um **buffer de costura** na fronteira entre partes.
- **Cadeia resiliente em 3 níveis**:
  1. **Primário — API `gemini-decision-2`** (chave isolada em `~/.voice-transcription/cofre_decisao.json` `0600`, quarentena própria no escopo `decisao`, timeout de `1.5s`, degrau opcional `gemini-decision-1` ou endpoint customizado).
  2. **Failover — Laya Local sob demanda**: subprocesso JSONL que só carrega quando chamado, desliga automaticamente após inatividade (`0% CPU/RAM` em repouso) e **nunca** bloqueia o streaming durante cold start.
  3. **Contingência — VAD Acústico / Heurística lexical** ou **Corte seco configurável**.
- **Guarda-costas de consumo**: o autoteste de inicialização monitora se o serviço `laya-worker` (`:8323`) está consumindo CPU (`> 1%`) ou RAM excessiva em idle e dispara alerta no sininho caso necessário — sem desinstalá-lo.

### 4. Animações de Inserção no Cursor (15 Estilos · 7 Arquétipos · 60fps)
No instante exato da colagem no input (mesmo com o toast ainda visível), um painel transparente (`ignoresMouseEvents=True`, `0,0% CPU` em repouso e respeitando *Reduzir Movimento* do macOS) dispara uma micro-animação até a coordenada real do cursor (`AXSelectedTextRange` → `AXBoundsForRange`):

| Arquétipo Físico | Personagens / Estilos (15 SVGs vetoriais + PNGs `@2x` originais) |
|---|---|
| **Raio Elétrico** *(padrão)* | `raio` — pré-trovoada no canto direito + raio orgânico curvo com ramificações até o cursor |
| **Portal Redemoinho** | `cachorro`, `gato`, `vaca`, `alien`, `papagaio`, `cobra` — sugados em espiral para o input |
| **Arremesso Parabólico** | `pedra`, `marreta`, `martelo_trovao`, `bloquinho` — giro, arco e impacto no cursor |
| **Feixe de Energia** | `guerreiro_energia` — carga rápida e feixe luminoso até o campo focado |
| **Arco Mágico** | `mago` — trilha curva de faíscas douradas até o cursor |
| **Colisão Lateral** | `carro` — carrinho acelerando pela direita e batendo no input |
| **Respingo de Água** | `agua` — gota cristalina em arco com respingo radial |

Inclui modos `aleatorio` e `desativado`, intensidade `sutil` / `normal`, **galeria com filtros na aba Preferências**, atalho de prévia no **Estúdio** e submenu **`✨ Animação no Cursor`** na barra de menus do macOS.

### 5. Toasts Nativos Elegantes, Recuo na Saída, Duração Dinâmica e Central `🔔`
- **Curva de saída com antecipação (60fps)**: antes de deslizar para a direita e sumir na gaveta, todo toast faz um recuo rápido à esquerda (`-14px` em `0–60ms`) e dispara com aceleração exponencial (`60–260ms`).
- **Pilha em prédio + Barra Semáforo**: múltiplos pedaços (`P1`, `P2`, ...) empilham do topo para baixo enquanto o fundo preenche de **Verde (0–30%) → Amarelo (30–70%) → Vermelho (70–100%)**.
- **Clique para fechar + botão `×` no hover**: qualquer toast pode ser dispensado com um clique; o hover revela `×` no canto superior esquerdo.
- **Toast "Clique para copiar (Cmd+V)" com duração inteligente**: `30s` para gravações curtas (`< 5 min`) e **`60s`** para gravações longas (`≥ 5 min`), configurável entre `toast`, `bolha`, `ambos` ou `desativada`.
- **Central de Notificações (`🔔`)**: histórico persistido (`0600`) com badge de não lidas na barra de menus (`🔔 Alertas (N)`) e aba **Alertas** no Painel Web com ações rápidas (*Testar chave*, *Testar Decision 2*, *Liberar quarentena*, *Marcar lida*).

### 6. Acionamento Global, Overlay Reativo e Autoteste de 11 Etapas
- **3 Modos de Acionamento (`⌥ Option` padrão)**: `hibrido` (segurar ≥ 0,35s ou toque rápido mãos livres), `segurar` (push-and-hold) e `alternar` (liga/desliga), com cancelamento instantâneo via `Esc`.
- **5 Estilos de Overlay Reativo à Voz**: `ondas_fluida` (padrão), `barras_wave`, `sanfona_fft`, `gemini_barras` e `capsula_superwhisper`, sincronizados em tempo real via SSE (`GET /eventos`).
- **Protocolo de Autoteste de 11 Etapas com Auto-Reparo**: valida armazenamento/SQLite, chaves/provedores, contingência local, permissões macOS, microfone físico, gravação curta, escutador único, roteador BYOK (`stt` + `llm`), streaming/toasts, segurança local (`0600`) e verificador de continuidade + guarda-costas Laya.

---

## Benchmark de Desempenho (Antes vs. Depois)

Medições reais coletadas na auditoria de velocidade da v3.1 (macOS, `GET /desempenho` com mediana `p50` e `p95` por etapa):

| Etapa / Componente | Antes (v2.x) | Depois (v3.1) | Ganho Real |
|---|---|---|---|
| **HTTP Groq API (TLS + pool keep-alive)** | `465,4 ms` (mediana) | **`265,2 ms`** (mediana) | **`-200,3 ms` (`-43,0%`)** por requisição |
| **Colagem no aplicativo ativo (`inserter.py`)** | `230 ms` fixos (`80ms + 150ms`) | **`190 ms`** seguros (`40ms + 150ms`) | **`-40 ms` (`-17,4%`)** preservando apps Electron |
| **Bypass LLM verbatim (frases curtas ≤ 3 palavras)** | 1 chamada HTTP (`~265 ms`) | **`0 ms`** (local) | **`-100%`** latência em comandos curtos |
| **Boot até atalho `⌥ Option` operacional** | `2,5 – 3,5 s` (bloqueante) | **`< 50 ms`** (autoteste em background) | **`> 50×` mais rápido** ao ligar |
| **Redesenho do overlay durante gravação** | `50 fps` fixo contínuo | **`30 fps`** constante / **`60 fps`** nas transições | **`-40%` draws** `drawRect_` |
| **Corte de fatia em pausa natural (VAD)** | `0 / 38` (`0%`) em áudios reais | **`38 / 38` (`100%`)** com filtro vocal `350–3400 Hz` | **`+100 pp`** sem cortar palavras |
| **Separação fala vs. silêncio/ruído ambiente** | Alucinações em silêncio | **`35 / 35` (`100%`)** áudios reais | **Zero** textos fantasma |
| **Leitura do estado BYOK (`roteador_chaves_groq`)** | `0,095 ms` (disco a cada chamada) | **`0,077 ms`** (cache validado por `mtime_ns`) | **Zero I/O** repetitivo em rajadas |

---

## Instalação e Uso

### 1. Pré-requisitos
- macOS 13+ (Apple Silicon ou Intel)
- Python 3.11+
- Permissões em **Ajustes do Sistema → Privacidade e Segurança**:
  1. **Microfone** (captura pelo microfone físico)
  2. **Acessibilidade** (caça de campo `AXUIElement`, coordenada do caret e colagem `Cmd+V`)
  3. **Monitoramento de Entrada** (atalho global `⌥ Option`)

### 2. Clonar e Instalar
```bash
git clone https://github.com/LuizCarlosButtner/voice-transcription-app.git
cd voice-transcription-app
python3 -m venv venv
source venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env
```

Adicione suas chaves Groq no Painel Web (**Saúde & Motores → Roteamento de chaves Groq BYOK** — salvo automaticamente em `~/.voice-transcription/cofre_chaves.json` com permissão `0600`) ou no seu `.env` / `~/.zshenv`. Opcionalmente, cadastre a chave do **Gemini Decision 2** em **Saúde & Motores → Verificador de continuidade de frase**.

### 3. Executar
```bash
./venv/bin/python backend/main.py
```
- **Painel Web**: `http://127.0.0.1:8100/`
- **Telemetria de Velocidade**: `GET http://127.0.0.1:8100/desempenho`
- **Gerar aplicativo nativo `.app`**:
  ```bash
  ./venv/bin/python packaging/build_app.py
  ```

---

## Configurações Principais

Todas as opções são persistidas em `~/.voice-transcription/settings.json` e sincronizadas em 3 vias (Painel Web, Barra de Menus macOS e API `POST /settings`):

| Chave (`settings.json`) | Padrão | Descrição |
|---|---|---|
| `groq_routing_mode` | `"roteamento_byok"` | `"roteamento_byok"` (pool multi-chave) ou `"unica"` |
| `groq_cooldown_steps_minutes` | `[5, 10, 120, 720]` | Escada de molho (`5m → 10m → 2h → 12h`) antes da quarentena permanente |
| `local_emergency_only` | `true` | Nunca usa Whisper local enquanto houver chave Groq livre em `stt` |
| `chunk_seconds` | `60` | Tamanho das fatias (`30–300s`, ou `0` para desligar fatiamento) |
| `anti_hallucination_enabled` | `true` | Ativa proteção anti-alucinação em 3 camadas |
| `phrase_continuity_mode` | `"decision_api"` | `"decision_api"`, `"laya_local"`, `"vad_acustico"` ou `"corte_seco"` |
| `decision_primary_model` | `"gemini-decision-2"` | Modelo primário de verificação de corte semântico |
| `recovery_bubble_seconds` | `30` | Duração do toast "Clique para copiar" para áudios `< 5 min` |
| `recovery_bubble_long_seconds` | `60` | Duração do toast "Clique para copiar" para áudios `≥ 5 min` |
| `insertion_animation_style` | `"raio"` | Um dos 15 personagens, `"aleatorio"` ou `"desativado"` |
| `insertion_animation_intensity` | `"sutil"` | `"sutil"` ou `"normal"` |

---

## Testes e Validação

### Suíte Automatizada Completa (`114` testes)
```bash
node --check frontend/js/app.js && ./venv/bin/pytest -v
```
Cobre: roteador BYOK por escopos e quarentena permanente, anti-alucinação 3 camadas, VAD v2 e slider `30s–5min`, verificador Gemini Decision 2 + failover Laya local + buffer de costura, toasts com recuo e duração 30s/60s, Central de Notificações `🔔`, 15 ativos e 7 arquétipos de animação no cursor, segurança local (CORS, DNS Rebinding, CSRF, Path Traversal, `chmod 0600`), métricas de desempenho e conformidade estrita PT-BR.

### Validador Local Ao Vivo do Pool Groq BYOK
Para provar ao vivo que todas as chaves cadastradas no seu cofre respondem `200 OK` (sem expor nenhuma chave no terminal):
```bash
./venv/bin/python scripts/testar_roteamento_ao_vivo.py
```

---

## Postura de Segurança

- **Somente Loopback (`127.0.0.1` / `localhost`)**: rejeita configuração de host externo em `/settings`.
- **Anti-DNS Rebinding & Anti-CSRF**: validação estrita dos cabeçalhos `Host`, `Origin` e `Sec-Fetch-Site`, além de `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` e `Referrer-Policy: no-referrer`.
- **Cofres e Logs com `chmod 0600`**: `cofre_chaves.json`, `cofre_decisao.json`, `notificacoes.json` e `aplicativo.log` ficam fora do repositório Git, com auto-reparo de permissões no boot e redação automática de segredos.
- **Anti-Path Traversal**: validação rigorosa de identificadores, bloqueio de symlinks e confinamento de `/audio/{id}` ao diretório de áudios.

---

## Histórico de Versões

Consulte o [CHANGELOG.md](CHANGELOG.md) para o registro completo de mudanças por versão.

## Licença

Distribuído sob a licença **MIT**. Consulte [LICENSE](LICENSE) para mais informações.
