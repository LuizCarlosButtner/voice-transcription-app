/**
 * Voice Transcription — Lógica do Painel Web (Estúdio Monólito Branco & Grafite)
 * Integrado via Server-Sent Events (/eventos) e API REST local.
 */

const BASE_API = "";

const MAPA_MODOS_ACIONAMENTO = {
  hibrido: { curto: "Híbrido", completo: "Híbrido (segurar ou toque rápido)" },
  segurar: { curto: "Segurar", completo: "Segurar para falar" },
  alternar: { curto: "Alternar", completo: "Toque para alternar" },
};

const MAPA_SUBTITULOS_TOM = {
  verbatim: "Fiel às palavras originais",
  colloquial: "Natural e leve",
  semiformal: "Objetivo para trabalho",
  formal: "Polido e executivo",
};

const ORDEM_ETAPAS_DIAGNOSTICO = [
  "armazenamento_banco",
  "chaves_provedores",
  "permissoes_macos",
  "subsistema_audio",
  "escutador_atalho",
  "gravacao_real_teste",
  "contingencia_stt_local",
];

const estadoPainel = {
  configuracoes: {},
  estatisticas: {},
  historico: [],
  filtroAtivo: "all",
  termoBusca: "",
  conectado: false,
  gravandoNoNavegador: false,
  processandoNoNavegador: false,
  estadoDaemon: {
    estado: "idle",
    detalhe: "",
    esta_gravando: false,
    esta_processando: false,
    modo_atual: "ocioso",
    nivel_voz: 0,
    escuta_ativa: false,
  },
  ultimaAssinaturaHistorico: "",
  renderizacaoHistoricoPendente: false,
};

let gravadorMidia = null;
let pedacosAudio = [];
let tipoMimeGravado = "audio/webm";
let instanteInicioGravacao = 0;
let instanteInicioDaemon = 0;
let intervaloCronometro = null;
let contextoAudio = null;
let analisadorAudio = null;
let bufferDominioTempo = null;
let fonteEventosServidor = null;
let temporizadorReconexaoEventos = null;
let nivelVisualSuavizado = 0;
let aberturaSanfonaCanvas = 0;
let bandasSuavizadasCanvas = new Array(13).fill(0);
let modoVisualCanvas = "idle";
let estavaAtivoNoDaemon = false;
let estiloOverlayAtivo = "ondas_fluida";
let estiloToastAtivo = "escadinha_gaveta";

// Referências DOM
const textoStatusDaemon = document.getElementById("daemon-status-text");
const pontoStatusDaemon = document.getElementById("daemon-status-dot");
const seloAtalhoAtivo = document.getElementById("active-hotkey-badge");
const rotuloModoCurtoTopo = document.getElementById("active-mode-short-label");
const botaoAtualizarTudo = document.getElementById("btn-refresh-all");

const metricaProvedor = document.getElementById("metric-provider");
const metricaProvedorSub = document.getElementById("metric-provider-sub");
const metricaTomAtivo = document.getElementById("metric-active-tone");
const metricaTomSub = document.getElementById("metric-tone-sub");
const seloPermissaoMic = document.getElementById("badge-perm-mic");
const seloPermissaoAx = document.getElementById("badge-perm-ax");
const seloPermissaoEntrada = document.getElementById("badge-perm-input");
const metricaAppFocado = document.getElementById("metric-front-app");
const metricaTotalSessoes = document.getElementById("metric-total-count");
const metricaDetalheSessoes = document.getElementById("metric-stats-detail");

const seloResumoDiagnostico = document.getElementById("diagnostico-resumo-badge");
const textoMetaDiagnostico = document.getElementById("diagnostico-meta-tempo");
const botaoExecutarAutoteste = document.getElementById("btn-executar-autoteste");
const botaoResetarCooldown = document.getElementById("btn-resetar-cooldown");
const botaoTestarLocal = document.getElementById("btn-testar-local");
const listaMotoresDetalhe = document.getElementById("status-detalhado-motores");
const resumoFatiasLabel = document.getElementById("resumo-fatias-label");

const indicadorModoEstudio = document.getElementById("mode-indicator-badge");
const seletorModoEstudio = document.getElementById("seletor-modo-estudio");
const seletorEstiloOverlay = document.getElementById("seletor-estilo-overlay");
const seletorEstiloToast = document.getElementById("seletor-estilo-toast");
const botaoTestarOverlayTela = document.getElementById("btn-testar-overlay-tela");
const botaoTestarToastsTela = document.getElementById("btn-testar-toasts-tela");
const gradeTons = document.getElementById("tones-selector-grid");
const alternadorTraducaoIngles = document.getElementById("toggle-translate-en");
const textoStatusTraducao = document.getElementById("translate-status-text");

const botaoMicrofonePrincipal = document.getElementById("btn-hero-mic");
const cronometroGravacao = document.getElementById("recording-timer");
const rotuloEstadoGravacao = document.getElementById("recording-state-label");
const canvasVisualizador = document.getElementById("visualizer-canvas");
const caixaResultadoAoVivo = document.getElementById("live-result-box");
const textoResultadoAoVivo = document.getElementById("live-result-text");
const conteinerAudioAoVivo = document.getElementById("live-result-audio-wrapper");
const botaoCopiarAoVivo = document.getElementById("btn-copy-live");
const botaoFecharAoVivo = document.getElementById("btn-close-live");

const botoesAbas = document.querySelectorAll(".tab-btn");
const conteudosAbas = document.querySelectorAll(".tab-content");
const conteinerListaHistorico = document.getElementById("history-list-container");
const campoBuscaHistorico = document.getElementById("history-search-input");
const pilulasFiltro = document.querySelectorAll(".filter-pill");
const contadorAbaHistorico = document.getElementById("tab-history-count");

const formularioConfiguracoes = document.getElementById("form-configuracoes");
const radiosModoAcionamento = document.querySelectorAll('input[name="modo_acionamento"]');
const campoGramatica = document.getElementById("setting-grammar");
const campoAdicionarCursor = document.getElementById("setting-append");
const campoCacaCampo = document.getElementById("setting-auto-hunt");
const campoCliqueFoco = document.getElementById("setting-click-focus");
const campoNoFocusModal = document.getElementById("setting-no-focus-modal");
const campoNativeToasts = document.getElementById("setting-native-toasts");
const campoMetodoInsercao = document.getElementById("setting-insertion-method");
const campoLocalWhisper = document.getElementById("setting-local-whisper");
const campoAutoinicio = document.getElementById("setting-autostart");
const campoBackupFatias = document.getElementById("setting-chunk-backup");
const campoInicioFatias = document.getElementById("setting-chunk-start");
const campoSobreposicao = document.getElementById("setting-chunk-overlap");
const campoMaxTentativas = document.getElementById("setting-max-retries");
const campoParadaSilencio = document.getElementById("setting-silence-stop");
const campoBolhaSegundos = document.getElementById("setting-bubble-seconds");
const campoAutoReiniciar = document.getElementById("setting-auto-restart");
const campoAtalho = document.getElementById("setting-hotkey");
const campoIdioma = document.getElementById("setting-language");
const campoModeloStt = document.getElementById("setting-stt-model");
const campoModeloLlm = document.getElementById("setting-llm-model");
const botaoSalvarAjustes = document.getElementById("btn-save-settings");
const botaoRestaurarAjustes = document.getElementById("btn-reset-settings");
const conteinerNotificacoes = document.getElementById("toast-container");

document.addEventListener("DOMContentLoaded", () => {
  configurarOuvintesEventos();
  redimensionarCanvasAltaDefinicao();
  iniciarMotorOndasBrancas();
  carregarStatus(false);
  carregarHistorico(false, true);
  conectarFluxoEventosTempoReal();

  window.addEventListener("resize", redimensionarCanvasAltaDefinicao);
  setInterval(() => {
    if (!estadoPainel.gravandoNoNavegador) {
      carregarStatus(true);
      carregarHistorico(true, false);
    }
  }, 4500);
});

function configurarOuvintesEventos() {
  botaoAtualizarTudo?.addEventListener("click", () => {
    carregarStatus(false);
    carregarHistorico(false, true);
    exibirNotificacao("Dados sincronizados.", "info");
  });

  botaoExecutarAutoteste?.addEventListener("click", executarAutotesteAgora);
  botaoResetarCooldown?.addEventListener("click", resetarCooldownGroq);
  botaoTestarLocal?.addEventListener("click", testarMotorLocal);

  botoesAbas.forEach((botao, indice) => {
    botao.addEventListener("click", () => ativarAba(botao));
    botao.addEventListener("keydown", (evento) => {
      if (evento.key !== "ArrowRight" && evento.key !== "ArrowLeft") return;
      evento.preventDefault();
      const deslocamento = evento.key === "ArrowRight" ? 1 : -1;
      const proximo = botoesAbas[(indice + deslocamento + botoesAbas.length) % botoesAbas.length];
      ativarAba(proximo);
      proximo.focus();
    });
  });

  seletorModoEstudio?.addEventListener("click", (evento) => {
    const cartao = evento.target.closest(".cartao-modo-acionamento");
    if (cartao?.dataset.modo) atualizarModoAcionamentoRapido(cartao.dataset.modo);
  });

  seletorEstiloOverlay?.addEventListener("click", (evento) => {
    const cartao = evento.target.closest(".cartao-estilo-onda");
    if (cartao?.dataset.estilo) atualizarEstiloOverlay(cartao.dataset.estilo);
  });

  seletorEstiloToast?.addEventListener("click", (evento) => {
    const cartao = evento.target.closest(".cartao-estilo-toast");
    if (cartao?.dataset.toastEstilo) atualizarEstiloToast(cartao.dataset.toastEstilo);
  });

  botaoTestarOverlayTela?.addEventListener("click", async () => {
    try {
      await fetch(`${BASE_API}/visual/testar-overlay`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ overlay_style: estiloOverlayAtivo }),
      });
      exibirNotificacao("Prévia das ondas exibida na base da tela.", "info");
    } catch (erro) {
      exibirNotificacao(`Erro na prévia: ${erro.message}`, "erro");
    }
  });

  botaoTestarToastsTela?.addEventListener("click", async () => {
    try {
      await fetch(`${BASE_API}/visual/testar-toasts`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ toast_style: estiloToastAtivo }),
      });
      exibirNotificacao("Escadinha de 3 toasts disparada no canto superior direito.", "sucesso");
    } catch (erro) {
      exibirNotificacao(`Erro no teste de toasts: ${erro.message}`, "erro");
    }
  });

  gradeTons?.addEventListener("click", (evento) => {
    const cartao = evento.target.closest(".tone-card");
    if (cartao?.dataset.tone) atualizarTomVoz(cartao.dataset.tone);
  });

  alternadorTraducaoIngles?.addEventListener("change", (evento) => {
    atualizarTraducaoIngles(Boolean(evento.target.checked));
  });

  botaoMicrofonePrincipal?.addEventListener("click", alternarGravacaoNavegador);

  botaoCopiarAoVivo?.addEventListener("click", () => {
    const texto = textoResultadoAoVivo?.innerText?.trim();
    if (texto) {
      navigator.clipboard.writeText(texto);
      exibirNotificacao("Texto copiado.", "sucesso");
    }
  });

  botaoFecharAoVivo?.addEventListener("click", () => {
    if (caixaResultadoAoVivo) caixaResultadoAoVivo.hidden = true;
  });

  let temporizadorBusca = null;
  campoBuscaHistorico?.addEventListener("input", (evento) => {
    clearTimeout(temporizadorBusca);
    temporizadorBusca = setTimeout(() => {
      estadoPainel.termoBusca = evento.target.value.trim();
      renderizarListaHistorico(true);
    }, 220);
  });

  pilulasFiltro.forEach((pilula) => {
    pilula.addEventListener("click", () => {
      pilulasFiltro.forEach((item) => item.classList.remove("active"));
      pilula.classList.add("active");
      estadoPainel.filtroAtivo = pilula.dataset.filter || "all";
      renderizarListaHistorico(true);
    });
  });

  conteinerListaHistorico?.addEventListener("click", (evento) => {
    const botaoAcao = evento.target.closest("[data-acao]");
    if (!botaoAcao) return;
    const acao = botaoAcao.dataset.acao;
    const idRegistro = botaoAcao.dataset.id;
    if (acao === "recarregar-historico") {
      carregarHistorico(false, true);
      return;
    }
    if (!idRegistro) return;
    if (acao === "copiar") copiarTextoCartao(idRegistro);
    else if (acao === "repetir") repetirTranscricao(idRegistro, botaoAcao);
    else if (acao === "excluir") excluirRegistroHistorico(idRegistro, botaoAcao);
    else if (acao === "alternar-bruto") alternarTextoBruto(idRegistro, botaoAcao);
  });

  formularioConfiguracoes?.addEventListener("submit", salvarConfiguracoes);
  botaoRestaurarAjustes?.addEventListener("click", restaurarPadroes);
}

function ativarAba(botaoSelecionado) {
  const idAlvo = botaoSelecionado.dataset.tab;
  botoesAbas.forEach((botao) => {
    const selecionado = botao === botaoSelecionado;
    botao.classList.toggle("active", selecionado);
    botao.setAttribute("aria-selected", selecionado ? "true" : "false");
    botao.tabIndex = selecionado ? 0 : -1;
  });
  conteudosAbas.forEach((painel) => {
    const ativo = painel.id === idAlvo;
    painel.classList.toggle("active", ativo);
    painel.hidden = !ativo;
  });
  if (idAlvo === "tab-studio") {
    redimensionarCanvasAltaDefinicao();
  }
}

// ============================================================================
// Fluxo SSE (/eventos)
// ============================================================================
function conectarFluxoEventosTempoReal() {
  if (typeof window.EventSource === "undefined") return;
  if (fonteEventosServidor) {
    fonteEventosServidor.close();
    fonteEventosServidor = null;
  }
  try {
    fonteEventosServidor = new EventSource(`${BASE_API}/eventos`);
    fonteEventosServidor.onmessage = (evento) => {
      try {
        aplicarEstadoTempoRealDaemon(JSON.parse(evento.data));
      } catch {
        // Ignora pacotes inválidos
      }
    };
    fonteEventosServidor.onerror = () => {
      fonteEventosServidor?.close();
      fonteEventosServidor = null;
      clearTimeout(temporizadorReconexaoEventos);
      temporizadorReconexaoEventos = setTimeout(conectarFluxoEventosTempoReal, 3500);
    };
  } catch {
    // Polling de contingência permanece ativo
  }
}

function aplicarEstadoTempoRealDaemon(estadoRemoto) {
  if (!estadoRemoto || typeof estadoRemoto !== "object") return;
  estadoPainel.estadoDaemon = { ...estadoPainel.estadoDaemon, ...estadoRemoto };
  if (estadoPainel.gravandoNoNavegador || estadoPainel.processandoNoNavegador) return;

  const gravandoMac = Boolean(estadoRemoto.esta_gravando || estadoRemoto.estado === "listening");
  const fila = Number(estadoRemoto.tamanho_fila || 0);
  const processandoMac = Boolean(!gravandoMac && (estadoRemoto.esta_processando || estadoRemoto.estado === "processing" || fila > 0));

  if (gravandoMac) {
    if (!estavaAtivoNoDaemon) {
      instanteInicioDaemon = Date.now();
      iniciarCronometroVisual(() => instanteInicioDaemon);
    }
    estavaAtivoNoDaemon = true;
    modoVisualCanvas = "listening";
    botaoMicrofonePrincipal?.classList.add("recording");
    botaoMicrofonePrincipal?.classList.remove("processing");
    const sufixoFila = fila > 0 ? ` (${fila} na fila)` : "";
    atualizarRotuloEstadoGravacao(`Gravando pelo atalho do macOS${sufixoFila}...`, "ouvindo");
    atualizarPilulaConexao(fila > 0 ? `Gravando (${fila} fila)` : "Gravando...", "gravando");
  } else if (processandoMac) {
    estavaAtivoNoDaemon = true;
    pararCronometroVisual(false);
    modoVisualCanvas = "processing";
    botaoMicrofonePrincipal?.classList.remove("recording");
    botaoMicrofonePrincipal?.classList.add("processing");
    const rotuloProc = fila > 1 ? `Transcrevendo fila (${fila})...` : "Transcrevendo áudio...";
    atualizarRotuloEstadoGravacao(rotuloProc, "processando");
    atualizarPilulaConexao(fila > 1 ? `Fila (${fila})` : "Transcrevendo...", "online");
  } else {
    if (estavaAtivoNoDaemon) {
      estavaAtivoNoDaemon = false;
      pararCronometroVisual(true);
      modoVisualCanvas = "idle";
      botaoMicrofonePrincipal?.classList.remove("recording", "processing");
      atualizarRotuloEstadoGravacao("Pronto para ouvir", "ocioso");
      carregarHistorico(true, false);
      carregarStatus(true);
    } else {
      modoVisualCanvas = "idle";
    }
    const porta = estadoPainel.configuracoes.port || 8100;
    atualizarPilulaConexao(`Online (${porta})`, "online");
  }
}

function atualizarPilulaConexao(rotulo, estadoVisual) {
  if (textoStatusDaemon) textoStatusDaemon.textContent = rotulo;
  if (pontoStatusDaemon) {
    pontoStatusDaemon.className = "status-dot";
    if (estadoVisual === "gravando") pontoStatusDaemon.classList.add("dot-recording");
    else if (estadoVisual === "offline") pontoStatusDaemon.classList.add("dot-offline");
    else pontoStatusDaemon.classList.add("dot-online");
  }
}

function atualizarRotuloEstadoGravacao(mensagem, variante) {
  if (!rotuloEstadoGravacao) return;
  rotuloEstadoGravacao.textContent = mensagem;
  rotuloEstadoGravacao.className = "recording-state-label";
  if (variante === "ouvindo") rotuloEstadoGravacao.classList.add("estado-ouvindo");
  else if (variante === "processando") rotuloEstadoGravacao.classList.add("estado-processando");
}

// ============================================================================
// REST API
// ============================================================================
async function carregarStatus(emSegundoPlano = false) {
  try {
    const resposta = await fetch(`${BASE_API}/status`);
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    estadoPainel.configuracoes = dados;
    estadoPainel.estatisticas = dados.stats || {};
    estadoPainel.conectado = true;

    atualizarInterfaceStatus(dados);
    if (dados.daemon_state) aplicarEstadoTempoRealDaemon(dados.daemon_state);
    if (dados.providers_status) renderizarStatusMotores(dados.providers_status);
    if (dados.startup_diagnostics) renderizarPainelDiagnostico(dados.startup_diagnostics, dados.permissions);
    else if (!emSegundoPlano) carregarDiagnostico();
  } catch {
    estadoPainel.conectado = false;
    atualizarPilulaConexao("Offline", "offline");
    if (!emSegundoPlano) exibirNotificacao("Serviço local indisponível.", "erro");
  }
}

async function carregarDiagnostico() {
  try {
    const resposta = await fetch(`${BASE_API}/diagnostico`);
    if (!resposta.ok) return;
    renderizarPainelDiagnostico(await resposta.json(), estadoPainel.configuracoes.permissions);
  } catch {
    // Silencioso
  }
}

async function executarAutotesteAgora() {
  if (botaoExecutarAutoteste) {
    botaoExecutarAutoteste.disabled = true;
    const span = botaoExecutarAutoteste.querySelector("span");
    if (span) span.textContent = "Executando...";
  }
  try {
    const resposta = await fetch(`${BASE_API}/diagnostico/executar`, { method: "POST" });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const relatorio = await resposta.json();
    renderizarPainelDiagnostico(relatorio, estadoPainel.configuracoes.permissions);
    carregarStatus(true);
    exibirNotificacao(
      relatorio.ok
        ? `Bateria aprovada: 7/7 etapas OK (${relatorio.duracao_ms || 0}ms).`
        : "Bateria concluída com alertas — revise os cartões.",
      relatorio.ok ? "sucesso" : "alerta"
    );
  } catch (erro) {
    exibirNotificacao(`Erro no autoteste: ${erro.message}`, "erro");
  } finally {
    if (botaoExecutarAutoteste) {
      botaoExecutarAutoteste.disabled = false;
      const span = botaoExecutarAutoteste.querySelector("span");
      if (span) span.textContent = "Executar bateria (7 testes)";
    }
  }
}

async function resetarCooldownGroq() {
  try {
    const resposta = await fetch(`${BASE_API}/provedores/resetar-cooldown`, { method: "POST" });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    if (dados.providers_status) renderizarStatusMotores(dados.providers_status);
    exibirNotificacao("Cooldown da Groq resetado.", "sucesso");
  } catch (erro) {
    exibirNotificacao(`Falha ao resetar cooldown: ${erro.message}`, "erro");
  }
}

async function testarMotorLocal() {
  if (botaoTestarLocal) botaoTestarLocal.disabled = true;
  try {
    const resposta = await fetch(`${BASE_API}/provedores/testar-local`, { method: "POST" });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    if (dados.providers_status) renderizarStatusMotores(dados.providers_status);
    exibirNotificacao(
      dados.ok ? `Motor local pronto: ${dados.detalhe}` : `Atenção: ${dados.detalhe}`,
      dados.ok ? "sucesso" : "alerta"
    );
  } catch (erro) {
    exibirNotificacao(`Falha ao testar motor local: ${erro.message}`, "erro");
  } finally {
    if (botaoTestarLocal) botaoTestarLocal.disabled = false;
  }
}

async function carregarHistorico(emSegundoPlano = false, forcarRenderizacao = false) {
  try {
    const resposta = await fetch(`${BASE_API}/history?limit=100`);
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    estadoPainel.historico = dados.entries || [];
    if (contadorAbaHistorico) contadorAbaHistorico.textContent = String(dados.count ?? estadoPainel.historico.length);
    if (dados.stats) atualizarCartaoEstatisticas(dados.stats);
    renderizarListaHistorico(forcarRenderizacao);
  } catch (erro) {
    if (!emSegundoPlano && conteinerListaHistorico) {
      conteinerListaHistorico.innerHTML = `<div class="empty-state"><p>Erro ao carregar histórico: ${escaparHtml(erro.message)}</p><button type="button" class="btn btn-outline btn-sm" data-acao="recarregar-historico">Tentar novamente</button></div>`;
    }
  }
}

async function atualizarModoAcionamentoRapido(novoModo) {
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ modo_acionamento: novoModo }),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const atualizado = await resposta.json();
    estadoPainel.configuracoes = { ...estadoPainel.configuracoes, ...atualizado };
    sincronizarSeletoresModoAcionamento(atualizado.modo_acionamento || novoModo);
    exibirNotificacao(`Modo alterado para ${MAPA_MODOS_ACIONAMENTO[novoModo]?.curto || novoModo}.`, "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao atualizar modo: ${erro.message}`, "erro");
  }
}

async function atualizarEstiloOverlay(novoEstilo) {
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ overlay_style: novoEstilo }),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    estiloOverlayAtivo = dados.overlay_style || novoEstilo;
    sincronizarSeletoresVisuais(estiloOverlayAtivo, estiloToastAtivo);
    exibirNotificacao("Estilo das ondas atualizado.", "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao atualizar ondas: ${erro.message}`, "erro");
  }
}

async function atualizarEstiloToast(novoEstilo) {
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ toast_style: novoEstilo }),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    estiloToastAtivo = dados.toast_style || novoEstilo;
    sincronizarSeletoresVisuais(estiloOverlayAtivo, estiloToastAtivo);
    exibirNotificacao("Estilo dos toasts atualizado.", "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao atualizar toasts: ${erro.message}`, "erro");
  }
}

function sincronizarSeletoresVisuais(estOnda, estToast) {
  if (estOnda) estiloOverlayAtivo = estOnda;
  if (estToast) estiloToastAtivo = estToast;
  seletorEstiloOverlay?.querySelectorAll(".cartao-estilo-onda").forEach((c) => {
    const ativo = c.dataset.estilo === estiloOverlayAtivo;
    c.classList.toggle("ativo", ativo);
    c.setAttribute("aria-pressed", ativo ? "true" : "false");
  });
  seletorEstiloToast?.querySelectorAll(".cartao-estilo-toast").forEach((c) => {
    const ativo = c.dataset.toastEstilo === estiloToastAtivo;
    c.classList.toggle("ativo", ativo);
    c.setAttribute("aria-pressed", ativo ? "true" : "false");
  });
}

async function atualizarTomVoz(chaveTom) {
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tone: chaveTom }),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const atualizado = await resposta.json();
    const tomEfetivo = atualizado.tone || chaveTom;
    estadoPainel.configuracoes.tone = tomEfetivo;
    destacarCartaoTom(tomEfetivo);
    if (metricaTomAtivo) metricaTomAtivo.textContent = capitalizarTexto(tomEfetivo);
    if (metricaTomSub) metricaTomSub.textContent = MAPA_SUBTITULOS_TOM[tomEfetivo] || "";
    exibirNotificacao(`Tom: ${capitalizarTexto(tomEfetivo)}.`, "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao alterar tom: ${erro.message}`, "erro");
  }
}

async function atualizarTraducaoIngles(ativado) {
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ translate_to_english: ativado }),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const atualizado = await resposta.json();
    sincronizarInterfaceTraducao(Boolean(atualizado.translate_to_english));
    exibirNotificacao(atualizado.translate_to_english ? "Tradução PT → EN ativada." : "Tradução desativada.", "info");
  } catch (erro) {
    exibirNotificacao(`Erro ao alterar tradução: ${erro.message}`, "erro");
  }
}

async function salvarConfiguracoes(evento) {
  evento?.preventDefault();
  const radioSelecionado = document.querySelector('input[name="modo_acionamento"]:checked');
  const carga = {
    modo_acionamento: radioSelecionado?.value || "hibrido",
    grammar_correction: Boolean(campoGramatica?.checked),
    append_at_cursor: Boolean(campoAdicionarCursor?.checked),
    auto_hunt_input: Boolean(campoCacaCampo?.checked),
    click_to_focus_input: Boolean(campoCliqueFoco?.checked),
    no_focus_modal_alert: Boolean(campoNoFocusModal?.checked),
    native_toasts_enabled: Boolean(campoNativeToasts?.checked),
    insertion_method: campoMetodoInsercao?.value || "clipboard_paste",
    local_whisper_model: campoLocalWhisper?.value || "auto",
    auto_start_login: Boolean(campoAutoinicio?.checked),
    chunk_backup_enabled: Boolean(campoBackupFatias?.checked),
    chunk_start_seconds: Math.max(5, parseInt(campoInicioFatias?.value || "30", 10) || 30),
    chunk_overlap_seconds: Math.max(0, parseFloat(campoSobreposicao?.value || "1") || 0),
    provider_max_retries: Math.max(1, parseInt(campoMaxTentativas?.value || "3", 10) || 3),
    silence_auto_stop_seconds: Math.max(10, parseInt(campoParadaSilencio?.value || "120", 10) || 120),
    recovery_bubble_seconds: Math.max(10, parseInt(campoBolhaSegundos?.value || "40", 10) || 40),
    auto_restart_error_threshold: Math.max(2, parseInt(campoAutoReiniciar?.value || "3", 10) || 3),
    hotkey: campoAtalho?.value || "Alt",
    language: campoIdioma?.value || "pt",
    groq_stt_model: (campoModeloStt?.value || "").trim() || "whisper-large-v3-turbo",
    groq_llm_model: (campoModeloLlm?.value || "").trim() || "qwen/qwen3.8-27b",
  };
  if (botaoSalvarAjustes) botaoSalvarAjustes.disabled = true;
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(carga),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    estadoPainel.configuracoes = { ...estadoPainel.configuracoes, ...dados, autostart_installed: carga.auto_start_login };
    atualizarInterfaceStatus(estadoPainel.configuracoes);
    exibirNotificacao("Preferências salvas.", "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao salvar: ${erro.message}`, "erro");
  } finally {
    if (botaoSalvarAjustes) botaoSalvarAjustes.disabled = false;
  }
}

async function restaurarPadroes() {
  const padroes = {
    modo_acionamento: "hibrido",
    tone: "verbatim",
    translate_to_english: false,
    grammar_correction: true,
    append_at_cursor: true,
    auto_hunt_input: true,
    click_to_focus_input: true,
    no_focus_modal_alert: false,
    native_toasts_enabled: true,
    insertion_method: "clipboard_paste",
    local_whisper_model: "auto",
    auto_start_login: true,
    chunk_backup_enabled: true,
    chunk_start_seconds: 30,
    chunk_seconds: 30,
    chunk_overlap_seconds: 1.0,
    provider_max_retries: 3,
    silence_auto_stop_seconds: 120,
    recovery_bubble_seconds: 40,
    auto_restart_error_threshold: 3,
    hotkey: "Alt",
    language: "pt",
    groq_stt_model: "whisper-large-v3-turbo",
    groq_llm_model: "qwen/qwen3.8-27b",
  };
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(padroes),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    atualizarInterfaceStatus(await resposta.json());
    exibirNotificacao("Padrões restaurados.", "info");
  } catch (erro) {
    exibirNotificacao(`Erro ao restaurar padrões: ${erro.message}`, "erro");
  }
}

async function repetirTranscricao(idRegistro, botaoElemento) {
  if (botaoElemento) {
    botaoElemento.disabled = true;
    botaoElemento.textContent = "Reprocessando...";
  }
  try {
    const resposta = await fetch(`${BASE_API}/retry/${encodeURIComponent(idRegistro)}`, { method: "POST" });
    const dados = await resposta.json();
    if (dados.ok) {
      exibirNotificacao("Áudio retranscrito com sucesso.", "sucesso");
      carregarHistorico(false, true);
      carregarStatus(true);
    } else {
      exibirNotificacao(`Falha ao repetir: ${dados.error || "Erro"}`, "erro");
      if (botaoElemento) {
        botaoElemento.disabled = false;
        botaoElemento.textContent = "Repetir";
      }
    }
  } catch (erro) {
    exibirNotificacao(`Erro ao repetir: ${erro.message}`, "erro");
    if (botaoElemento) {
      botaoElemento.disabled = false;
      botaoElemento.textContent = "Repetir";
    }
  }
}

async function excluirRegistroHistorico(idRegistro, botaoElemento) {
  if (botaoElemento) botaoElemento.disabled = true;
  const cartaoDom = conteinerListaHistorico?.querySelector(`.history-card[data-id="${CSS.escape(idRegistro)}"]`);
  cartaoDom?.classList.add("removendo");
  try {
    const resposta = await fetch(`${BASE_API}/history/${encodeURIComponent(idRegistro)}`, { method: "DELETE" });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    estadoPainel.historico = estadoPainel.historico.filter((item) => item.id !== idRegistro);
    if (contadorAbaHistorico) contadorAbaHistorico.textContent = String(estadoPainel.historico.length);
    renderizarListaHistorico(true);
    carregarStatus(true);
    exibirNotificacao("Registro excluído.", "info");
  } catch (erro) {
    cartaoDom?.classList.remove("removendo");
    if (botaoElemento) botaoElemento.disabled = false;
    exibirNotificacao(`Não foi possível excluir: ${erro.message}`, "erro");
  }
}

// ============================================================================
// Atualização da Interface
// ============================================================================
function atualizarInterfaceStatus(dados) {
  const porta = dados.port || 8100;
  if (!estavaAtivoNoDaemon) atualizarPilulaConexao(`Online (${porta})`, "online");
  if (seloAtalhoAtivo) seloAtalhoAtivo.textContent = dados.hotkey === "Alt" ? "⌥ Option" : (dados.hotkey || "⌥ Option");

  const modoAtivo = dados.modo_acionamento || (dados.toggle_mode ? "alternar" : "hibrido");
  sincronizarSeletoresModoAcionamento(modoAtivo);
  sincronizarSeletoresVisuais(dados.overlay_style || "ondas_fluida", dados.toast_style || "escadinha_gaveta");

  if (resumoFatiasLabel) {
    const seg = dados.chunk_seconds || 30;
    const ov = dados.chunk_overlap_seconds ?? 1;
    const tent = dados.provider_max_retries || 3;
    resumoFatiasLabel.textContent = `Fatias de ${seg}s (±${ov}s overlap) · ${tent} tentativas por motor`;
  }

  if (metricaProvedor) {
    const ultimo = dados.daemon_state?.provedor_ativo_efetivo || dados.active_provider || "groq";
    metricaProvedor.textContent = formatarNomeProvedor(ultimo !== "none" ? ultimo : (dados.active_provider || "groq"));
  }
  if (metricaProvedorSub) metricaProvedorSub.textContent = dados.groq_stt_model || "whisper-large-v3-turbo";

  const tomAtual = dados.tone || "verbatim";
  if (metricaTomAtivo) metricaTomAtivo.textContent = capitalizarTexto(tomAtual);
  if (metricaTomSub) metricaTomSub.textContent = MAPA_SUBTITULOS_TOM[tomAtual] || "";
  destacarCartaoTom(tomAtual);

  const permissoes = dados.permissions || {};
  const micOk = permissoes.microphone_status !== "Denied" && permissoes.microphone_status !== "Restricted";
  if (seloPermissaoMic) {
    seloPermissaoMic.textContent = `Mic: ${micOk ? "OK" : permissoes.microphone_status}`;
    seloPermissaoMic.className = `badge ${micOk ? "badge-success" : "badge-error"}`;
  }
  if (seloPermissaoAx) {
    const axOk = Boolean(permissoes.accessibility_trusted);
    seloPermissaoAx.textContent = `AX: ${axOk ? "OK" : "Pendente"}`;
    seloPermissaoAx.className = `badge ${axOk ? "badge-success" : "badge-warning"}`;
  }
  if (seloPermissaoEntrada) {
    const entOk = permissoes.input_monitoring_trusted !== false;
    seloPermissaoEntrada.textContent = `Entrada: ${entOk ? "OK" : "Pendente"}`;
    seloPermissaoEntrada.className = `badge ${entOk ? "badge-success" : "badge-warning"}`;
  }
  if (metricaAppFocado) metricaAppFocado.textContent = `App ativo: ${dados.frontmost_app?.name || "macOS"}`;

  atualizarCartaoEstatisticas(dados.stats || {});

  const focado = document.activeElement;
  if (campoGramatica) campoGramatica.checked = Boolean(dados.grammar_correction);
  if (campoAdicionarCursor) campoAdicionarCursor.checked = Boolean(dados.append_at_cursor);
  if (campoCacaCampo) campoCacaCampo.checked = dados.auto_hunt_input !== false;
  if (campoCliqueFoco) campoCliqueFoco.checked = dados.click_to_focus_input !== false;
  if (campoNoFocusModal) campoNoFocusModal.checked = Boolean(dados.no_focus_modal_alert);
  if (campoNativeToasts) campoNativeToasts.checked = dados.native_toasts_enabled !== false;
  if (campoBackupFatias) campoBackupFatias.checked = dados.chunk_backup_enabled !== false;
  if (campoAutoinicio) campoAutoinicio.checked = typeof dados.autostart_installed === "boolean" ? dados.autostart_installed : dados.auto_start_login !== false;

  if (campoMetodoInsercao && focado !== campoMetodoInsercao) campoMetodoInsercao.value = dados.insertion_method || "clipboard_paste";
  if (campoLocalWhisper && focado !== campoLocalWhisper) campoLocalWhisper.value = dados.local_whisper_model || "auto";
  if (campoInicioFatias && focado !== campoInicioFatias) campoInicioFatias.value = dados.chunk_start_seconds ?? 30;
  if (campoSobreposicao && focado !== campoSobreposicao) campoSobreposicao.value = dados.chunk_overlap_seconds ?? 1;
  if (campoMaxTentativas && focado !== campoMaxTentativas) campoMaxTentativas.value = dados.provider_max_retries ?? 3;
  if (campoParadaSilencio && focado !== campoParadaSilencio) campoParadaSilencio.value = dados.silence_auto_stop_seconds ?? 120;
  if (campoBolhaSegundos && focado !== campoBolhaSegundos) campoBolhaSegundos.value = dados.recovery_bubble_seconds ?? 40;
  if (campoAutoReiniciar && focado !== campoAutoReiniciar) campoAutoReiniciar.value = dados.auto_restart_error_threshold ?? 3;
  if (campoAtalho && focado !== campoAtalho) campoAtalho.value = dados.hotkey || "Alt";
  if (campoIdioma && focado !== campoIdioma) campoIdioma.value = dados.language || "pt";
  if (campoModeloStt && focado !== campoModeloStt) campoModeloStt.value = dados.groq_stt_model || "whisper-large-v3-turbo";
  if (campoModeloLlm && focado !== campoModeloLlm) campoModeloLlm.value = dados.groq_llm_model || "qwen/qwen3.8-27b";

  sincronizarInterfaceTraducao(Boolean(dados.translate_to_english));
}

function renderizarStatusMotores(status) {
  if (!status || typeof status !== "object") return;
  const niveis = [
    { chave: "groq", dados: status.groq },
    { chave: "apple_speech", dados: status.apple_speech },
    { chave: "whisper_local", dados: status.whisper_local },
  ];

  niveis.forEach(({ chave, dados }) => {
    const cartao = document.getElementById(`motor-card-${chave}`);
    const selo = document.getElementById(`motor-badge-${chave}`);
    const detalhe = document.getElementById(`motor-detalhe-${chave}`);
    if (!dados) return;

    if (cartao) {
      cartao.classList.remove("ativo-ok", "em-cooldown");
      if (dados.em_cooldown) cartao.classList.add("em-cooldown");
      else if (dados.disponivel) cartao.classList.add("ativo-ok");
    }
    if (selo) {
      if (dados.em_cooldown) {
        selo.textContent = `Cooldown ${dados.cooldown_segundos || 0}s`;
        selo.className = "badge badge-warning";
      } else if (dados.disponivel) {
        selo.textContent = "Pronto";
        selo.className = "badge badge-success";
      } else {
        selo.textContent = chave === "apple_speech" ? "Permissão" : "Ausente";
        selo.className = "badge badge-neutral";
      }
    }
    if (detalhe && dados.detalhe) detalhe.textContent = dados.detalhe;
  });

  if (listaMotoresDetalhe) {
    const cadeia = (status.cadeia_ativa || []).map(formatarNomeProvedor).join(" → ");
    listaMotoresDetalhe.innerHTML = `
      <div><strong>Ordem da cascata:</strong> ${escaparHtml(cadeia)}</div>
      <div><strong>Groq:</strong> ${escaparHtml(status.groq?.detalhe || "")}</div>
      <div><strong>Apple Speech Nativo:</strong> ${escaparHtml(status.apple_speech?.detalhe || "")}</div>
      <div><strong>whisper.cpp Local:</strong> ${escaparHtml(status.whisper_local?.detalhe || "")}</div>
      <div><strong>Último motor que concluiu:</strong> ${escaparHtml(formatarNomeProvedor(status.ultimo_provedor || "none"))}</div>
    `;
  }
}

function atualizarCartaoEstatisticas(estatisticas) {
  if (metricaTotalSessoes) metricaTotalSessoes.textContent = String(estatisticas.total || 0);
  if (metricaDetalheSessoes) {
    const sucessos = estatisticas.success ?? estatisticas.sent ?? 0;
    const erros = estatisticas.errors ?? 0;
    metricaDetalheSessoes.textContent = `${sucessos} enviados, ${erros} erros`;
  }
}

function renderizarPainelDiagnostico(relatorio) {
  if (!relatorio || typeof relatorio !== "object") return;
  const etapas = relatorio.etapas || {};
  const totalEtapas = ORDEM_ETAPAS_DIAGNOSTICO.length;
  const aprovadas = ORDEM_ETAPAS_DIAGNOSTICO.filter((k) => Boolean(etapas[k]?.ok)).length;

  if (seloResumoDiagnostico) {
    seloResumoDiagnostico.textContent = relatorio.ok ? `${aprovadas}/${totalEtapas} OK` : `${aprovadas}/${totalEtapas} Atenção`;
    seloResumoDiagnostico.className = `badge ${relatorio.ok ? "badge-success" : "badge-warning"}`;
  }

  if (textoMetaDiagnostico) {
    const horario = relatorio.executado_em ? formatarHorarioLocal(relatorio.executado_em) : "agora";
    const reparo = relatorio.reparo_aplicado ? " · auto-reparo aplicado" : "";
    textoMetaDiagnostico.textContent = `Última bateria às ${horario} (${relatorio.duracao_ms ?? 0}ms, tentativa ${relatorio.tentativas_bateria || 1})${reparo}.`;
  }

  ORDEM_ETAPAS_DIAGNOSTICO.forEach((chave) => {
    const el = document.getElementById(`etapa-${chave}`);
    if (!el) return;
    const info = etapas[chave] || {};
    el.classList.remove("saude-ok", "saude-alerta", "saude-falha");
    el.classList.add(info.ok ? "saude-ok" : (chave === "permissoes_macos" && info.microfone_ok !== false ? "saude-alerta" : "saude-falha"));
    const p = el.querySelector(".etapa-detalhe");
    if (p) p.textContent = info.detalhe || (info.ok ? "Operacional" : "Pendente");
  });
}

function sincronizarSeletoresModoAcionamento(chaveModo) {
  const modo = MAPA_MODOS_ACIONAMENTO[chaveModo] ? chaveModo : "hibrido";
  if (indicadorModoEstudio) indicadorModoEstudio.innerHTML = `Modo: <strong>${escaparHtml(MAPA_MODOS_ACIONAMENTO[modo].curto)}</strong>`;
  if (rotuloModoCurtoTopo) rotuloModoCurtoTopo.textContent = MAPA_MODOS_ACIONAMENTO[modo].curto;
  seletorModoEstudio?.querySelectorAll(".cartao-modo-acionamento").forEach((c) => {
    const ativo = c.dataset.modo === modo;
    c.classList.toggle("ativo", ativo);
    c.setAttribute("aria-pressed", ativo ? "true" : "false");
  });
  radiosModoAcionamento.forEach((r) => { r.checked = r.value === modo; });
}

function destacarCartaoTom(chaveTom) {
  document.querySelectorAll(".tone-card").forEach((c) => {
    const ativo = c.dataset.tone === chaveTom;
    c.classList.toggle("active", ativo);
    c.setAttribute("aria-pressed", ativo ? "true" : "false");
  });
}

function sincronizarInterfaceTraducao(ativado) {
  if (alternadorTraducaoIngles) alternadorTraducaoIngles.checked = Boolean(ativado);
  if (textoStatusTraducao) {
    textoStatusTraducao.textContent = ativado ? "Ativado (PT → EN)" : "Desativado";
    textoStatusTraducao.classList.toggle("active", Boolean(ativado));
  }
}

// ============================================================================
// Histórico
// ============================================================================
function existeAudioTocandoNoHistorico() {
  if (!conteinerListaHistorico) return false;
  return Array.from(conteinerListaHistorico.querySelectorAll("audio")).some((a) => !a.paused && !a.ended);
}

function renderizarListaHistorico(forcar = false) {
  if (!conteinerListaHistorico) return;
  if (!forcar && existeAudioTocandoNoHistorico()) {
    estadoPainel.renderizacaoHistoricoPendente = true;
    return;
  }

  let itens = [...estadoPainel.historico];
  if (estadoPainel.filtroAtivo !== "all") itens = itens.filter((r) => r.status === estadoPainel.filtroAtivo);
  if (estadoPainel.termoBusca) {
    const q = estadoPainel.termoBusca.toLowerCase();
    itens = itens.filter((r) =>
      (r.text_final || "").toLowerCase().includes(q) ||
      (r.text_raw || "").toLowerCase().includes(q) ||
      (r.active_app || "").toLowerCase().includes(q)
    );
  }

  const assinatura = `${estadoPainel.filtroAtivo}:${estadoPainel.termoBusca}:` + itens.map((i) => `${i.id}|${i.status}|${i.provider}|${i.text_final || ""}`).join(";");
  if (!forcar && assinatura === estadoPainel.ultimaAssinaturaHistorico) return;
  estadoPainel.ultimaAssinaturaHistorico = assinatura;

  if (itens.length === 0) {
    conteinerListaHistorico.innerHTML = `<div class="empty-state"><p>Nenhuma sessão encontrada para este filtro.</p></div>`;
    return;
  }

  conteinerListaHistorico.innerHTML = itens.map((r) => montarCartaoHistorico(r)).join("");
}

function montarCartaoHistorico(r) {
  const idSeguro = escaparHtml(r.id);
  const dur = r.duration_ms ? `${(r.duration_ms / 1000).toFixed(1)}s` : "0.0s";
  const ehErro = r.status === "error";
  const permiteRepetir = ["error", "partial", "cancelled", "written_not_sent"].includes(r.status);
  const temBrutoDiferente = Boolean(r.text_raw && r.text_final && r.text_raw.trim() !== r.text_final.trim());

  return `
    <article class="history-card" data-id="${idSeguro}">
      <div class="history-card-header">
        <div class="history-meta">
          ${obterSeloStatus(r.status)}
          <span>${formatarHorarioLocal(r.created_at)}</span>
          <strong>${escaparHtml(r.active_app || "macOS")}</strong>
          <span>${dur}</span>
          <span class="badge badge-neutral">${escaparHtml(formatarNomeProvedor(r.provider || "groq"))}</span>
          <span class="badge badge-neutral">${escaparHtml(capitalizarTexto(r.tone || "verbatim"))}</span>
        </div>
        <div class="history-actions">
          ${r.text_final ? `<button type="button" class="btn btn-sm btn-outline" data-acao="copiar" data-id="${idSeguro}">Copiar</button>` : ""}
          ${permiteRepetir ? `<button type="button" class="btn btn-sm btn-primary" data-acao="repetir" data-id="${idSeguro}">Repetir</button>` : ""}
          <button type="button" class="btn btn-sm btn-danger-ghost" data-acao="excluir" data-id="${idSeguro}">Excluir</button>
        </div>
      </div>
      <div>
        ${ehErro
          ? `<div class="error-banner"><strong>Falha:</strong> ${escaparHtml(r.error_message || "Erro desconhecido")}</div>`
          : `<div class="text-final-box" id="texto-final-${idSeguro}">${escaparHtml(r.text_final || "(Sem fala detectada)")}</div>`}
        ${temBrutoDiferente
          ? `<button type="button" class="raw-toggle-btn" data-acao="alternar-bruto" data-id="${idSeguro}" aria-expanded="false">Ver texto bruto original</button><div class="text-raw-box" id="texto-bruto-${idSeguro}" hidden>${escaparHtml(r.text_raw)}</div>`
          : ""}
        <div class="audio-player-wrapper">
          <audio controls preload="none" src="${BASE_API}/audio/${encodeURIComponent(r.id)}"></audio>
        </div>
      </div>
    </article>
  `;
}

function copiarTextoCartao(idRegistro) {
  const el = document.getElementById(`texto-final-${idRegistro}`);
  if (el) {
    navigator.clipboard.writeText(el.innerText.trim());
    exibirNotificacao("Texto copiado.", "sucesso");
  }
}

function alternarTextoBruto(idRegistro, botao) {
  const box = document.getElementById(`texto-bruto-${idRegistro}`);
  if (!box) return;
  const mostrar = box.hidden;
  box.hidden = !mostrar;
  botao.setAttribute("aria-expanded", mostrar ? "true" : "false");
  botao.textContent = mostrar ? "Ocultar texto bruto original" : "Ver texto bruto original";
}

// ============================================================================
// Captura no Navegador
// ============================================================================
async function alternarGravacaoNavegador() {
  if (estadoPainel.gravandoNoNavegador) pararGravacaoNavegador();
  else await iniciarGravacaoNavegador();
}

async function iniciarGravacaoNavegador() {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    pedacosAudio = [];
    estadoPainel.gravandoNoNavegador = true;
    const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"].find((t) => MediaRecorder.isTypeSupported?.(t)) || "";
    gravadorMidia = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    tipoMimeGravado = gravadorMidia.mimeType || mime || "audio/webm";
    gravadorMidia.ondataavailable = (e) => { if (e.data?.size > 0) pedacosAudio.push(e.data); };
    gravadorMidia.onstop = processarAudioGravadoNoNavegador;
    gravadorMidia.start();

    conectarAnalisadorMicrofoneLocal(stream);
    modoVisualCanvas = "listening";
    botaoMicrofonePrincipal?.classList.add("recording");
    botaoMicrofonePrincipal?.setAttribute("aria-pressed", "true");
    atualizarRotuloEstadoGravacao("Gravando no navegador...", "ouvindo");
    instanteInicioGravacao = Date.now();
    iniciarCronometroVisual(() => instanteInicioGravacao);
  } catch (erro) {
    exibirNotificacao(`Erro ao acessar microfone: ${erro.message}`, "erro");
  }
}

function pararGravacaoNavegador() {
  if (gravadorMidia && estadoPainel.gravandoNoNavegador) {
    gravadorMidia.stop();
    gravadorMidia.stream.getTracks().forEach((t) => t.stop());
  }
  estadoPainel.gravandoNoNavegador = false;
  estadoPainel.processandoNoNavegador = true;
  analisadorAudio = null;
  modoVisualCanvas = "processing";
  botaoMicrofonePrincipal?.classList.remove("recording");
  botaoMicrofonePrincipal?.classList.add("processing");
  botaoMicrofonePrincipal?.setAttribute("aria-pressed", "false");
  atualizarRotuloEstadoGravacao("Transcrevendo áudio...", "processando");
  pararCronometroVisual(false);
}

async function processarAudioGravadoNoNavegador() {
  const blob = new Blob(pedacosAudio, { type: (tipoMimeGravado || "audio/webm").split(";")[0] });
  try {
    const base64 = await new Promise((resolve, reject) => {
      const leitor = new FileReader();
      leitor.onloadend = () => resolve(String(leitor.result || "").split(",")[1] || "");
      leitor.onerror = () => reject(new Error("Falha ao ler áudio"));
      leitor.readAsDataURL(blob);
    });
    const resposta = await fetch(`${BASE_API}/transcribe`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        dataBase64: base64,
        mimeType: blob.type || "audio/webm",
        language: estadoPainel.configuracoes.language || "pt",
        tone: estadoPainel.configuracoes.tone || "verbatim",
      }),
    });
    const dados = await resposta.json();
    if (dados.ok) {
      if (textoResultadoAoVivo) textoResultadoAoVivo.textContent = dados.text_final || "(Sem fala detectada)";
      if (conteinerAudioAoVivo && dados.entry_id) {
        conteinerAudioAoVivo.innerHTML = `<audio controls src="${BASE_API}/audio/${encodeURIComponent(dados.entry_id)}"></audio>`;
      }
      if (caixaResultadoAoVivo) caixaResultadoAoVivo.hidden = false;
      exibirNotificacao("Transcrição concluída.", "sucesso");
      carregarHistorico(false, true);
      carregarStatus(true);
    } else {
      exibirNotificacao(`Falha: ${dados.error || "Erro"}`, "erro");
    }
  } catch (erro) {
    exibirNotificacao(`Erro no envio: ${erro.message}`, "erro");
  } finally {
    estadoPainel.processandoNoNavegador = false;
    modoVisualCanvas = "idle";
    botaoMicrofonePrincipal?.classList.remove("recording", "processing");
    atualizarRotuloEstadoGravacao("Pronto para ouvir", "ocioso");
    pararCronometroVisual(true);
  }
}

function conectarAnalisadorMicrofoneLocal(stream) {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return;
  try {
    contextoAudio?.close().catch(() => {});
    contextoAudio = new AudioCtx();
    const fonte = contextoAudio.createMediaStreamSource(stream);
    analisadorAudio = contextoAudio.createAnalyser();
    analisadorAudio.fftSize = 256;
    bufferDominioTempo = new Uint8Array(analisadorAudio.frequencyBinCount);
    fonte.connect(analisadorAudio);
  } catch {
    analisadorAudio = null;
  }
}

// ============================================================================
// Motor 60fps de Ondas Brancas Puras Estilo Gemini
// ============================================================================
function redimensionarCanvasAltaDefinicao() {
  if (!canvasVisualizador) return;
  const dpr = window.devicePixelRatio || 1;
  const largura = canvasVisualizador.clientWidth || 520;
  const altura = canvasVisualizador.clientHeight || 120;
  canvasVisualizador.width = Math.round(largura * dpr);
  canvasVisualizador.height = Math.round(altura * dpr);
}

function desenharEstiloOnda(ctx, largura, altura, tempo, estilo, nivel, bandas) {
  ctx.clearRect(0, 0, largura, altura);
  const centroY = altura / 2;

  if (estilo === "ondas_fluida") {
    const grave = Math.max(nivel * 0.45, ...(bandas.slice(0, 4)));
    const medio = Math.max(nivel * 0.35, ...(bandas.slice(4, 9)));
    const agudo = Math.max(nivel * 0.25, ...(bandas.slice(9, 13)));
    const camadas = [
      { e: grave, f: 2.1, v: 5.5, p: 0, w: Math.max(1.8, altura * 0.025), a: 0.96 },
      { e: medio, f: 3.7, v: -7.5, p: 1.3, w: Math.max(1.3, altura * 0.017), a: 0.72 },
      { e: agudo, f: 6.0, v: 10.2, p: 2.5, w: Math.max(0.9, altura * 0.011), a: 0.48 },
    ];
    const larUtil = largura * 0.88;
    const iniX = (largura - larUtil) / 2;
    ctx.lineCap = "round";
    camadas.forEach((c) => {
      const amp = 2 + (altura * 0.36) * Math.pow(Math.min(1, c.e), 0.78);
      ctx.strokeStyle = `rgba(255,255,255,${(c.a * (0.55 + 0.45 * c.e)).toFixed(3)})`;
      ctx.lineWidth = c.w;
      ctx.beginPath();
      for (let k = 0; k <= 64; k += 1) {
        const t = k / 64;
        const env = Math.pow(Math.sin(Math.PI * t), 1.5);
        const x = iniX + t * larUtil;
        const y = centroY + Math.sin(t * c.f * Math.PI * 2 - tempo * c.v + c.p) * amp * env;
        if (k === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    });
    return;
  }

  if (estilo === "barras_wave") {
    const n = 19;
    const lar = Math.max(2.6, largura * 0.011);
    const esp = Math.max(3.5, largura * 0.018);
    const iniX = (largura - (n * lar + (n - 1) * esp)) / 2;
    for (let i = 0; i < n; i += 1) {
      const d = Math.abs(i - (n - 1) / 2) / ((n - 1) / 2);
      const env = Math.max(0.22, 1 - Math.pow(d, 1.35) * 0.72);
      const onda = 0.5 + 0.5 * Math.sin(tempo * 5.2 - i * 0.52);
      const e = Math.max(nivel * 0.65, bandas[Math.min(12, Math.round(d * 12))] || 0);
      const alt = Math.max(4, altura * 0.08 + altura * 0.72 * (0.2 + 0.8 * e) * (0.45 + 0.55 * onda) * env);
      ctx.fillStyle = `rgba(255,255,255,${(0.55 + 0.45 * Math.max(e, onda * 0.6)).toFixed(3)})`;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(iniX + i * (lar + esp), centroY - alt / 2, lar, alt, lar / 2);
      else ctx.rect(iniX + i * (lar + esp), centroY - alt / 2, lar, alt);
      ctx.fill();
    }
    return;
  }

  if (estilo === "gemini_barras") {
    const n = 13;
    const lar = Math.max(3, largura * 0.014);
    const esp = Math.max(4, largura * 0.02);
    const iniX = (largura - (n * lar + (n - 1) * esp)) / 2;
    for (let i = 0; i < n; i += 1) {
      const d = Math.abs(i - 6) / 6;
      const env = Math.max(0.24, 1 - Math.pow(d, 1.3) * 0.68);
      const onda = 0.5 + 0.5 * Math.sin(tempo * 4.8 - i * 0.6);
      const alt = Math.max(5, altura * 0.1 + altura * 0.68 * Math.max(0.18, nivel) * (0.55 + 0.45 * onda) * env);
      ctx.fillStyle = `rgba(255,255,255,${(0.6 + 0.4 * env).toFixed(3)})`;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(iniX + i * (lar + esp), centroY - alt / 2, lar, alt, lar / 2);
      else ctx.rect(iniX + i * (lar + esp), centroY - alt / 2, lar, alt);
      ctx.fill();
    }
    return;
  }

  if (estilo === "capsula_superwhisper") {
    const capW = Math.min(largura * 0.72, 220);
    const capH = Math.min(altura * 0.62, 54);
    const cx = (largura - capW) / 2;
    const cy = (altura - capH) / 2;
    ctx.fillStyle = "rgba(18, 20, 26, 0.94)";
    ctx.strokeStyle = "rgba(255,255,255,0.22)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(cx, cy, capW, capH, capH / 2);
    else ctx.rect(cx, cy, capW, capH);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#ef4444";
    ctx.beginPath();
    ctx.arc(cx + capH * 0.42, centroY, Math.max(3.5, capH * 0.11), 0, Math.PI * 2);
    ctx.fill();
    const n = 11;
    const lar = Math.max(2.5, capW * 0.022);
    const esp = Math.max(3, capW * 0.024);
    const startX = cx + capH * 0.85;
    for (let i = 0; i < n; i += 1) {
      const onda = 0.5 + 0.5 * Math.sin(tempo * 7.2 - i * 0.7);
      const alt = Math.max(4, capH * 0.18 + capH * 0.52 * Math.max(0.25, nivel) * onda);
      ctx.fillStyle = `rgba(255,255,255,${(0.65 + 0.35 * onda).toFixed(3)})`;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(startX + i * (lar + esp), centroY - alt / 2, lar, alt, lar / 2);
      else ctx.rect(startX + i * (lar + esp), centroY - alt / 2, lar, alt);
      ctx.fill();
    }
    return;
  }

  // Padrão alternativo: sanfona_fft
  const n = 25;
  const meio = 12;
  const lar = Math.max(2.2, largura * 0.01);
  const abr = Math.min(1, nivel * 1.35);
  const esp = Math.max(2.2, (largura * 0.01) + (largura * 0.012) * abr);
  const iniX = (largura - (n * lar + (n - 1) * esp)) / 2;
  const raio = 0.17 + 0.83 * abr;
  for (let i = 0; i < n; i += 1) {
    const di = Math.abs(i - meio);
    const dn = di / meio;
    const peso = dn <= raio ? 1 : Math.max(0, 1 - (dn - raio) / 0.14);
    if (peso <= 0.01) continue;
    const bReal = bandas[di] || nivel * (1 - dn * 0.5);
    const alt = Math.max(3, (6 + altura * 0.68 * Math.pow(bReal, 0.8) * Math.max(0.24, 1 - dn * 0.6)) * peso);
    ctx.fillStyle = `rgba(255,255,255,${Math.min(1, (0.38 + 0.62 * bReal) * peso).toFixed(3)})`;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(iniX + i * (lar + esp), centroY - alt / 2, lar, alt, lar / 2);
    else ctx.rect(iniX + i * (lar + esp), centroY - alt / 2, lar, alt);
    ctx.fill();
  }
}

function iniciarMotorOndasBrancas() {
  if (!canvasVisualizador) return;
  const ctx = canvasVisualizador.getContext("2d");
  if (!ctx) return;

  const miniPreviews = Array.from(document.querySelectorAll(".preview-onda-canvas"));

  const desenhar = (tempoMs) => {
    const tempo = tempoMs * 0.001;
    const dpr = window.devicePixelRatio || 1;
    const largura = canvasVisualizador.width / dpr;
    const altura = canvasVisualizador.height / dpr;

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    let nivelAlvo = 0;
    const bandasAlvo = new Array(13).fill(0);

    if (estadoPainel.gravandoNoNavegador && analisadorAudio && bufferDominioTempo) {
      analisadorAudio.getByteFrequencyData(bufferDominioTempo);
      let soma = 0;
      const passo = Math.max(1, Math.floor((bufferDominioTempo.length * 0.55) / 13));
      for (let b = 0; b < 13; b += 1) {
        let acc = 0;
        for (let k = 0; k < passo; k += 1) {
          acc += bufferDominioTempo[Math.min(bufferDominioTempo.length - 1, b * passo + k)] || 0;
        }
        const val = Math.min(1, Math.max(0, (acc / passo - 18) / 145));
        bandasAlvo[b] = val;
        soma += val;
      }
      nivelAlvo = Math.min(1, (soma / 13) * 1.6);
    } else if (modoVisualCanvas === "listening") {
      nivelAlvo = Math.min(1, Math.max(0, Number(estadoPainel.estadoDaemon.nivel_voz || 0) * 1.6));
      const remotas = estadoPainel.estadoDaemon.bandas_voz;
      if (Array.isArray(remotas) && remotas.length > 0) {
        for (let b = 0; b < 13; b += 1) {
          bandasAlvo[b] = Math.min(1, Math.max(0, Number(remotas[Math.min(b, remotas.length - 1)] || 0)));
        }
      }
    } else if (modoVisualCanvas === "processing") {
      nivelAlvo = 0.48;
      for (let b = 0; b < 13; b += 1) bandasAlvo[b] = 0.35 + 0.25 * Math.sin(tempo * 4 - b * 0.5);
    } else {
      nivelAlvo = 0.14;
      for (let b = 0; b < 13; b += 1) bandasAlvo[b] = 0.10 + 0.08 * (0.5 + 0.5 * Math.sin(tempo * 2.1 - b * 0.4));
    }

    const fatorNivel = nivelAlvo > nivelVisualSuavizado ? 0.45 : 0.18;
    nivelVisualSuavizado += (nivelAlvo - nivelVisualSuavizado) * fatorNivel;
    for (let b = 0; b < 13; b += 1) {
      const f = bandasAlvo[b] > bandasSuavizadasCanvas[b] ? 0.55 : 0.22;
      bandasSuavizadasCanvas[b] += (bandasAlvo[b] - bandasSuavizadasCanvas[b]) * f;
    }

    desenharEstiloOnda(ctx, largura, altura, tempo, estiloOverlayAtivo, nivelVisualSuavizado, bandasSuavizadasCanvas);

    // Anima os 5 mini-previews na galeria para escolha visual imediata
    const nivelDemo = 0.52 + 0.38 * (0.5 + 0.5 * Math.sin(tempo * 2.6));
    const bandasDemo = new Array(13).fill(0).map((_, i) =>
      Math.max(0.12, Math.min(1, nivelDemo * (0.55 + 0.45 * Math.sin(tempo * 3.8 - i * 0.55))))
    );
    miniPreviews.forEach((canvasMini) => {
      const ctxMini = canvasMini.getContext("2d");
      if (ctxMini) {
        desenharEstiloOnda(ctxMini, canvasMini.width, canvasMini.height, tempo, canvasMini.dataset.estilo || "ondas_fluida", nivelDemo, bandasDemo);
      }
    });

    requestAnimationFrame(desenhar);
  };

  requestAnimationFrame(desenhar);
}

// ============================================================================
// Utilitários
// ============================================================================
function iniciarCronometroVisual(obterInicio) {
  clearInterval(intervaloCronometro);
  if (cronometroGravacao) cronometroGravacao.textContent = "00:00";
  intervaloCronometro = setInterval(() => {
    const seg = Math.max(0, Math.floor((Date.now() - obterInicio()) / 1000));
    const min = String(Math.floor(seg / 60)).padStart(2, "0");
    const s = String(seg % 60).padStart(2, "0");
    if (cronometroGravacao) cronometroGravacao.textContent = `${min}:${s}`;
  }, 300);
}

function pararCronometroVisual(zerar) {
  clearInterval(intervaloCronometro);
  intervaloCronometro = null;
  if (zerar && cronometroGravacao) cronometroGravacao.textContent = "00:00";
}

function formatarNomeProvedor(nome) {
  const bruto = String(nome || "groq");
  const base = bruto.split(":")[0];
  const mapa = {
    groq: "Groq Cloud",
    apple_speech: "Apple Nativo",
    whisper_local: "Whisper Local",
    sensevoice: "SenseVoice",
    none: "—",
  };
  const rotulo = mapa[base] || capitalizarTexto(base);
  return bruto.includes(":") ? `${rotulo} (${bruto.split(":")[1]})` : rotulo;
}

function obterSeloStatus(status) {
  const mapa = {
    sent: `<span class="badge badge-success">Enviado</span>`,
    success: `<span class="badge badge-success">Enviado</span>`,
    written_not_sent: `<span class="badge badge-warning">Não enviado</span>`,
    cancelled: `<span class="badge badge-neutral">Cancelado</span>`,
    partial: `<span class="badge badge-warning">Recuperado</span>`,
    error: `<span class="badge badge-error">Erro</span>`,
    empty: `<span class="badge badge-neutral">Vazio</span>`,
  };
  return mapa[status] || `<span class="badge badge-neutral">${escaparHtml(status || "—")}</span>`;
}

function formatarHorarioLocal(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return String(iso);
  }
}

function capitalizarTexto(texto) {
  const s = String(texto || "");
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
}

function escaparHtml(texto) {
  return String(texto ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function exibirNotificacao(mensagem, tipo = "info") {
  if (!conteinerNotificacoes) return;
  const el = document.createElement("div");
  el.className = `toast ${tipo}`;
  el.textContent = mensagem;
  conteinerNotificacoes.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}
