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

const MAPA_NOMES_ARQUETIPOS = {
  raio: "⚡ Raio Elétrico",
  portal_redemoinho: "🌀 Portal Redemoinho",
  arremesso: "🔨 Arremesso Físico",
  feixe_energia: "🔥 Feixe de Energia",
  magia: "✨ Magia Arcana",
  colisao: "🚗 Colisão no Input",
  agua: "💧 Gota & Respingo",
  sorteio: "🎲 Sorteio Automático",
  nenhum: "⊘ Desativado",
};

const MAPA_NOMES_ONDAS = {
  ondas_fluida: "Ondas separadas",
  barras_wave: "Barras em wave",
  sanfona_fft: "Sanfona lateral",
  gemini_barras: "Gemini minimal",
  capsula_superwhisper: "Cápsula clássica",
};

const MAPA_NOMES_TOASTS = {
  escadinha_gaveta: "Prédio em gaveta",
  compacto_minimal: "Pílulas compactas",
  unico_classico: "Toast único",
};

const MAPA_TITULOS_ABAS = {
  "tab-studio": "Voice Transcription — Estúdio",
  "tab-history": "Voice Transcription — Histórico",
  "tab-health": "Voice Transcription — Saúde & Motores",
  "tab-settings": "Voice Transcription — Preferências & Animações",
  "tab-notifications": "Voice Transcription — Alertas",
  "tab-about": "Voice Transcription — Guia",
};

const ORDEM_ETAPAS_DIAGNOSTICO = [
  "armazenamento_banco",
  "chaves_provedores",
  "permissoes_macos",
  "subsistema_audio",
  "escutador_atalho",
  "gravacao_real_teste",
  "contingencia_stt_local",
  "roteador_byok_e_molho",
  "pipeline_streaming_e_toasts",
  "seguranca_local_e_segredos",
  "verificador_continuidade_e_laya",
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
const botaoLimparPausaGroq = document.getElementById("btn-resetar-cooldown");
const botaoTestarLocal = document.getElementById("btn-testar-local");
const listaMotoresDetalhe = document.getElementById("status-detalhado-motores");
const rotuloResumoFatias = document.getElementById("resumo-fatias-label");

const indicadorModoEstudio = document.getElementById("mode-indicator-badge");
const seletorModoEstudio = document.getElementById("seletor-modo-estudio");
const seletorEstiloOverlay = document.getElementById("seletor-estilo-overlay");
const seletorEstiloToast = document.getElementById("seletor-estilo-toast");
const botaoTestarOverlayTela = document.getElementById("btn-testar-overlay-tela");
const botaoTestarToastsTela = document.getElementById("btn-testar-toasts-tela");
const rapidoFormatoRecuperacao = document.getElementById("rapido-formato-recuperacao");
const rapidoModoToastsFatias = document.getElementById("rapido-modo-toasts-fatias");
const rapidoTemaProgressoToast = document.getElementById("rapido-tema-progresso-toast");
const alternadorStreamingRapido = document.getElementById("toggle-streaming-rapido");
const textoStatusStreaming = document.getElementById("streaming-status-text");
const gradeTons = document.getElementById("tones-selector-grid");
const alternadorTraducaoIngles = document.getElementById("toggle-translate-en");
const textoStatusTraducao = document.getElementById("translate-status-text");

// Referências BYOK Groq (Aba Saúde & Motores)
const resumoByokSubtitulo = document.getElementById("resumo-byok-subtitulo");
const botaoLiberarMolhoByok = document.getElementById("btn-liberar-molho-byok");
const botaoAbrirFormChave = document.getElementById("btn-abrir-form-chave");
const botaoFecharFormChave = document.getElementById("btn-fechar-form-chave");
const painelCadastroChave = document.getElementById("painel-cadastro-chave");
const campoNovaChaveApelido = document.getElementById("nova-chave-apelido");
const campoNovaChaveApi = document.getElementById("nova-chave-api");
const campoNovaChaveTestar = document.getElementById("nova-chave-testar");
const botaoConfirmarNovaChave = document.getElementById("btn-confirmar-nova-chave");
const campoLoteChavesTexto = document.getElementById("lote-chaves-texto");
const botaoImportarLoteChaves = document.getElementById("btn-importar-lote-chaves");
const elementoListaChavesByok = document.getElementById("lista-chaves-byok");
const secaoByokGroq = document.getElementById("secao-byok-groq");
const byokModoRoteamento = document.getElementById("byok-modo-roteamento");
const byokEstrategiaRoteamento = document.getElementById("byok-estrategia-roteamento");
const byokErrosMolho = document.getElementById("byok-erros-molho");
const byokDegrausMolho = document.getElementById("byok-degraus-molho");
const byokDiasAlerta = document.getElementById("byok-dias-alerta");
const byokAlertasDia = document.getElementById("byok-alertas-dia");
const byokMolho429 = document.getElementById("byok-molho-429");
const byokLocalEmergencia = document.getElementById("byok-local-emergencia");
const botaoSalvarRegrasByok = document.getElementById("btn-salvar-regras-byok");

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
const campoModalSemFoco = document.getElementById("setting-no-focus-modal");
const campoToastsNativos = document.getElementById("setting-native-toasts");
const campoMetodoInsercao = document.getElementById("setting-insertion-method");
const campoModeloWhisperLocal = document.getElementById("setting-local-whisper");
const campoAutoinicio = document.getElementById("setting-autostart");
const campoBackupFatias = document.getElementById("setting-chunk-backup");
const campoInicioFatias = document.getElementById("setting-chunk-start");
const campoDuracaoFatia = document.getElementById("setting-chunk-seconds");
const campoSobreposicao = document.getElementById("setting-chunk-overlap");
const campoCortePausa = document.getElementById("setting-smart-pause-split");
const campoJanelaPausa = document.getElementById("setting-smart-pause-window");
const campoMaxTentativas = document.getElementById("setting-max-retries");
const campoParadaSilencio = document.getElementById("setting-silence-stop");
const campoBolhaSegundos = document.getElementById("setting-bubble-seconds");
const campoBolhaLongaSegundos = document.getElementById("setting-bubble-long-seconds");
const campoLimiarLongaSegundos = document.getElementById("setting-long-threshold-seconds");
const campoAntiAlucinacao = document.getElementById("setting-anti-hallucination");
const campoAutoReiniciar = document.getElementById("setting-auto-restart");

// Referências Slider de Fatias, Animações de Inserção, Decisão e Sininho
const sliderTamanhoFatia = document.getElementById("slider-tamanho-fatia");
const valorSliderTamanhoFatia = document.getElementById("slider-tamanho-fatia-valor");
const marcasSliderFatia = document.getElementById("marcas-slider-fatia");
const galeriaAnimacoesInsercao = document.getElementById("galeria-animacoes-insercao");
const filtrosGaleriaAnimacoes = document.getElementById("filtros-galeria-animacoes");
const seletorIntensidadeAnimacao = document.getElementById("select-intensidade-animacao");
const botaoTestarAnimacaoInsercao = document.getElementById("btn-testar-animacao-insercao");
const iconeDestaqueAnimacao = document.getElementById("icone-destaque-animacao");
const tituloDestaqueAnimacao = document.getElementById("titulo-destaque-animacao");
const arquetipoDestaqueAnimacao = document.getElementById("arquetipo-destaque-animacao");
const descricaoDestaqueAnimacao = document.getElementById("descricao-destaque-animacao");
const resumoEstudioAnimacaoIcone = document.getElementById("resumo-estudio-animacao-icone");
const resumoEstudioAnimacaoNome = document.getElementById("resumo-estudio-animacao-nome");
const resumoEstudioAnimacaoDetalhe = document.getElementById("resumo-estudio-animacao-detalhe");
const resumoEstudioOndaAtiva = document.getElementById("resumo-estudio-onda-ativa");
const resumoEstudioToastAtivo = document.getElementById("resumo-estudio-toast-ativo");
const botaoEstudioTestarAnimacao = document.getElementById("btn-estudio-testar-animacao");
const botaoAbrirGaleriaAnimacoes = document.getElementById("btn-abrir-galeria-animacoes");
const botaoIrChavesByok = document.getElementById("btn-ir-chaves-byok");
const botaoPrefIrChavesByok = document.getElementById("btn-pref-ir-chaves-byok");
const barraAcoesPreferencias = document.getElementById("barra-acoes-preferencias");
const estadoAlteracoesPreferencias = document.getElementById("estado-alteracoes-preferencias");
const contadorAbaNotificacoes = document.getElementById("tab-notifications-count");
const listaNotificacoesCentral = document.getElementById("lista-notificacoes-central");
const botaoAtualizarNotificacoes = document.getElementById("btn-atualizar-notificacoes");
const botaoMarcarTodasLidas = document.getElementById("btn-marcar-todas-lidas");
const resumoDecisaoSubtitulo = document.getElementById("resumo-decisao-subtitulo");
const seloStatusDecisao = document.getElementById("badge-status-decisao");
const seletorModoDecisao = document.getElementById("decisao-modo-select");
const decisaoModeloPrimario = document.getElementById("decisao-modelo-primario");
const decisaoModeloSecundario = document.getElementById("decisao-modelo-secundario");
const decisaoUrlCustomizada = document.getElementById("decisao-url-customizada");
const decisaoNovaChave = document.getElementById("decisao-nova-chave");
const decisaoMultimodalAudio = document.getElementById("decisao-multimodal-audio");
const botaoSalvarChaveDecisao = document.getElementById("btn-salvar-chave-decision");
const botaoSalvarRegrasDecisao = document.getElementById("btn-salvar-regras-decision");
const botaoTestarDecisao = document.getElementById("btn-testar-decision");

let catalogoAnimacoesCache = [];
let estiloAnimacaoInsercaoAtivo = "raio";
let filtroCategoriaAnimacaoAtivo = "todos";
let formularioDecisaoSujo = false;
let ultimoValorSliderFatia = 60;
let reativarMotorOndas = null;
const campoTranscricaoProgressiva = document.getElementById("setting-progressive-transcription");
const campoInsercaoProgressiva = document.getElementById("setting-progressive-insertion");
const campoReescritaProgressiva = document.getElementById("setting-progressive-rewrite");
const campoFormatoRecuperacao = document.getElementById("setting-recovery-format");
const campoModoRecuperacao = document.getElementById("setting-recovery-mode");
const campoAcaoCliqueRecuperacao = document.getElementById("setting-recovery-click");
const campoModoToastsFatias = document.getElementById("setting-chunk-toasts-mode");
const campoMaxToastsVisiveis = document.getElementById("setting-max-toasts");
const campoTemaProgressoToast = document.getElementById("setting-toast-progress-theme");
const campoBarraProgressoToast = document.getElementById("setting-toast-progress-enabled");
const campoRetencaoAudios = document.getElementById("setting-audio-retention");
const botaoLimparAudiosAntigos = document.getElementById("btn-limpar-audios-antigos");
const campoAtalho = document.getElementById("setting-hotkey");
const campoIdioma = document.getElementById("setting-language");
const campoModeloStt = document.getElementById("setting-stt-model");
const campoModeloLlm = document.getElementById("setting-llm-model");
const botaoSalvarAjustes = document.getElementById("btn-save-settings");
const botaoRestaurarAjustes = document.getElementById("btn-reset-settings");
const conteinerNotificacoes = document.getElementById("toast-container");
const anunciadorAcessivel = document.getElementById("anunciador-acessivel");
const anunciadorAlertaAcessivel = document.getElementById("anunciador-alerta-acessivel");

const consoleLogsApp = document.getElementById("console-logs-app");
const metaArquivoLogs = document.getElementById("logs-meta-arquivo");
const filtroNivelLogs = document.getElementById("logs-filtro-nivel");
const filtroBuscaLogs = document.getElementById("logs-filtro-busca");
const filtroLimiteLogs = document.getElementById("logs-filtro-limite");
const botaoAtualizarLogs = document.getElementById("btn-atualizar-logs");
const botaoCopiarLogs = document.getElementById("btn-copiar-logs");
const botaoLimparLogs = document.getElementById("btn-limpar-logs");
let ultimasLinhasLogsCache = [];
let temporizadorFiltroLogs = null;

let chavesByokEmCache = [];
let formularioAjustesSujo = false;
let formularioByokSujo = false;

document.addEventListener("DOMContentLoaded", () => {
  configurarOuvintesEventos();
  sincronizarSliderTamanhoFatia(true, 60);
  redimensionarCanvasAltaDefinicao();
  iniciarMotorOndasBrancas();
  carregarStatus(false);
  carregarHistorico(false, true);
  carregarCatalogoAnimacoesInsercao();
  carregarNotificacoesCentral(true);
  conectarFluxoEventosTempoReal();

  const aplicarHashAba = () => {
    const hash = window.location.hash;
    if (hash === "#saude") {
      const botaoSaude = document.getElementById("aba-btn-saude");
      if (botaoSaude) ativarAba(botaoSaude);
    } else if (hash === "#notificacoes") {
      const botaoNotif = document.getElementById("aba-btn-notificacoes");
      if (botaoNotif) {
        ativarAba(botaoNotif);
        carregarNotificacoesCentral(false);
      }
    } else if (hash === "#animacoes" || hash === "#preferencias") {
      const botaoAjustes = document.getElementById("aba-btn-ajustes");
      if (botaoAjustes) {
        ativarAba(botaoAjustes);
        if (hash === "#animacoes") {
          requestAnimationFrame(() => {
            document.getElementById("secao-animacoes-insercao")?.scrollIntoView({ behavior: "smooth", block: "start" });
          });
        }
      }
    }
  };
  aplicarHashAba();
  window.addEventListener("hashchange", aplicarHashAba);

  window.addEventListener("resize", redimensionarCanvasAltaDefinicao);
  setInterval(() => {
    if (!estadoPainel.gravandoNoNavegador) {
      carregarStatus(true);
      carregarHistorico(true, false);
    }
  }, 4500);
});

function formatarDuracaoFatiaLegivel(segundos) {
  const s = Number(segundos) || 0;
  if (s <= 0) return "Desligado (áudio único)";
  if (s < 60) return `${s}s`;
  const min = Math.floor(s / 60);
  const resto = s % 60;
  return resto === 0 ? `${min} min (${s}s)` : `${min}m ${resto}s`;
}

function sincronizarSliderTamanhoFatia(ativo, segundos) {
  if (!sliderTamanhoFatia) return;
  const valorExibido = ativo ? Math.max(30, Math.min(300, Number(segundos) || 60)) : 0;
  ultimoValorSliderFatia = valorExibido;
  sliderTamanhoFatia.value = String(valorExibido);
  sliderTamanhoFatia.style.setProperty("--attr-min", sliderTamanhoFatia.min || "0");
  sliderTamanhoFatia.style.setProperty("--attr-max", sliderTamanhoFatia.max || "300");
  sliderTamanhoFatia.style.setProperty("--control-value", String(valorExibido));
  const texto = formatarDuracaoFatiaLegivel(valorExibido);
  sliderTamanhoFatia.setAttribute("aria-valuetext", texto);
  if (valorSliderTamanhoFatia) valorSliderTamanhoFatia.textContent = texto;
  marcasSliderFatia?.querySelectorAll(".marca-slider-fatia").forEach((marca) => {
    const segMarca = parseInt(marca.dataset.segundos || "-1", 10);
    marca.classList.toggle("ativo", segMarca === valorExibido);
  });
}

function atualizarEstadoBarraPreferencias(sujo = formularioAjustesSujo) {
  if (!barraAcoesPreferencias || !estadoAlteracoesPreferencias) return;
  barraAcoesPreferencias.classList.toggle("tem-alteracoes", Boolean(sujo));
  estadoAlteracoesPreferencias.textContent = sujo
    ? "● Alterações pendentes — clique em Salvar preferências"
    : "Preferências sincronizadas";
}

function rotuloArquetipoAmigavel(arquetipo) {
  return MAPA_NOMES_ARQUETIPOS[arquetipo] || capitalizarTexto(String(arquetipo || "").replaceAll("_", " "));
}

function itemPertenceCategoriaAnimacao(item, categoria) {
  if (!categoria || categoria === "todos") return true;
  if (categoria === "energia_magia") return ["raio", "feixe_energia", "magia", "agua"].includes(item.arquetipo);
  if (categoria === "portal_redemoinho") return item.arquetipo === "portal_redemoinho";
  if (categoria === "arremesso_impacto") return ["arremesso", "colisao"].includes(item.arquetipo);
  if (categoria === "controle") return ["sorteio", "nenhum"].includes(item.arquetipo);
  return true;
}

async function carregarCatalogoAnimacoesInsercao() {
  if (!galeriaAnimacoesInsercao) return;
  try {
    const resp = await fetch(`${BASE_API}/visual/animacoes-insercao`);
    if (!resp.ok) return;
    const dados = await resp.json();
    catalogoAnimacoesCache = Array.isArray(dados.catalogo) ? dados.catalogo : [];
    estiloAnimacaoInsercaoAtivo = dados.estilo_ativo || "raio";
    if (seletorIntensidadeAnimacao && dados.intensidade) {
      seletorIntensidadeAnimacao.value = dados.intensidade;
    }
    renderizarGaleriaAnimacoesInsercao();
  } catch {
    // Silencioso
  }
}

function renderizarGaleriaAnimacoesInsercao() {
  const extras = [
    {
      id: "aleatorio",
      nome: "Aleatório",
      arquetipo: "sorteio",
      descricao: "Sorteia um dos 15 personagens automaticamente a cada colagem.",
      svg_url: "/assets/animacoes/svg/raio.svg",
    },
    {
      id: "desativado",
      nome: "Desativado",
      arquetipo: "nenhum",
      descricao: "Cola o texto diretamente sem exibir animação no cursor.",
      svg_url: "",
    },
  ];
  const todos = [...catalogoAnimacoesCache, ...extras];
  const itemAtivo = todos.find((item) => item.id === estiloAnimacaoInsercaoAtivo) || todos[0];

  if (itemAtivo) {
    const midiaDestaque = itemAtivo.svg_url
      ? `<img src="${escaparHtml(itemAtivo.svg_url)}" alt="" width="60" height="60">`
      : `<div style="width:60px;height:60px;display:grid;place-items:center;font-size:26px;opacity:0.65;">⊘</div>`;
    if (iconeDestaqueAnimacao) iconeDestaqueAnimacao.innerHTML = midiaDestaque;
    if (tituloDestaqueAnimacao) tituloDestaqueAnimacao.textContent = itemAtivo.nome;
    if (arquetipoDestaqueAnimacao) arquetipoDestaqueAnimacao.textContent = rotuloArquetipoAmigavel(itemAtivo.arquetipo);
    if (descricaoDestaqueAnimacao) descricaoDestaqueAnimacao.textContent = itemAtivo.descricao || "";

    if (resumoEstudioAnimacaoIcone) {
      resumoEstudioAnimacaoIcone.innerHTML = itemAtivo.svg_url
        ? `<img src="${escaparHtml(itemAtivo.svg_url)}" alt="" width="44" height="44">`
        : `<div style="width:44px;height:44px;display:grid;place-items:center;font-size:20px;opacity:0.65;">⊘</div>`;
    }
    if (resumoEstudioAnimacaoNome) {
      resumoEstudioAnimacaoNome.textContent = `${itemAtivo.nome} (${rotuloArquetipoAmigavel(itemAtivo.arquetipo)})`;
    }
    if (resumoEstudioAnimacaoDetalhe) {
      resumoEstudioAnimacaoDetalhe.textContent = itemAtivo.descricao || "";
    }
  }

  if (!galeriaAnimacoesInsercao) return;
  const filtrados = todos.filter((item) => itemPertenceCategoriaAnimacao(item, filtroCategoriaAnimacaoAtivo));
  galeriaAnimacoesInsercao.innerHTML = filtrados.map((item) => {
    const ativo = item.id === estiloAnimacaoInsercaoAtivo;
    const midia = item.svg_url
      ? `<img src="${escaparHtml(item.svg_url)}" alt="" width="48" height="48" loading="lazy">`
      : `<div style="width:48px;height:48px;display:grid;place-items:center;font-size:22px;opacity:0.65;">⊘</div>`;
    return `
      <button type="button" class="cartao-animacao-insercao${ativo ? " ativo" : ""}" data-animacao-estilo="${escaparHtml(item.id)}" aria-pressed="${ativo ? "true" : "false"}" title="${escaparHtml(item.descricao || item.nome)}">
        ${midia}
        <strong>${escaparHtml(item.nome)}</strong>
        <span>${escaparHtml(rotuloArquetipoAmigavel(item.arquetipo))}</span>
      </button>
    `;
  }).join("");
}

async function testarAnimacaoInsercaoAgora() {
  try {
    const resp = await fetch(`${BASE_API}/visual/testar-animacao-insercao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        style: estiloAnimacaoInsercaoAtivo,
        intensity: seletorIntensidadeAnimacao?.value || "sutil",
      }),
    });
    const dados = await resp.json();
    exibirNotificacao(
      dados.ok ? `Prévia disparada (${dados.estilo_disparado}) no cursor!` : "Animação desativada — escolha um estilo.",
      dados.ok ? "sucesso" : "alerta"
    );
  } catch (erro) {
    exibirNotificacao(`Erro ao testar animação: ${erro.message}`, "erro");
  }
}

async function carregarNotificacoesCentral(silencioso = false) {
  try {
    const resp = await fetch(`${BASE_API}/notificacoes`);
    if (!resp.ok) return;
    const dados = await resp.json();
    const naoLidas = Number(dados.nao_lidas || 0);
    if (contadorAbaNotificacoes) {
      contadorAbaNotificacoes.textContent = String(naoLidas);
      contadorAbaNotificacoes.classList.toggle("badge-sino-alerta", naoLidas > 0);
      contadorAbaNotificacoes.classList.toggle("badge-sino-zero", naoLidas === 0);
    }
    if (!listaNotificacoesCentral) return;
    const itens = Array.isArray(dados.notificacoes) ? dados.notificacoes : [];
    if (itens.length === 0) {
      listaNotificacoesCentral.innerHTML = `<div class="empty-state"><p>Nenhum alerta registrado no sininho. Tudo operando normalmente.</p></div>`;
      return;
    }
    listaNotificacoesCentral.innerHTML = itens.map((n) => {
      const idSeg = escaparHtml(n.id);
      const idChaveSeg = escaparHtml(n.id_chave || "");
      const escopoSeg = escaparHtml(n.escopo || "");
      const botoesAcao = [];
      if (idChaveSeg && (n.acoes || []).includes("testar_chave")) {
        botoesAcao.push(`<button type="button" class="btn btn-outline btn-sm" data-notif-acao="testar_chave" data-id-chave="${idChaveSeg}">Testar chave</button>`);
      }
      if ((n.acoes || []).includes("testar_decisao")) {
        botoesAcao.push(`<button type="button" class="btn btn-outline btn-sm" data-notif-acao="testar_decisao">Testar Decision 2</button>`);
      }
      if (idChaveSeg && (n.acoes || []).includes("liberar_molho")) {
        botoesAcao.push(`<button type="button" class="btn btn-outline btn-sm" data-notif-acao="liberar_molho" data-id-chave="${idChaveSeg}" data-escopo="${escopoSeg}">Liberar quarentena</button>`);
      }
      if (!n.lida) {
        botoesAcao.push(`<button type="button" class="btn btn-ghost btn-sm" data-notif-acao="marcar_lida" data-notif-id="${idSeg}">Marcar lida</button>`);
      }
      botoesAcao.push(`<button type="button" class="btn btn-danger-ghost btn-sm" data-notif-acao="remover" data-notif-id="${idSeg}">Excluir</button>`);
      return `
        <article class="cartao-notificacao-sino${n.lida ? "" : " nao-lida"}">
          <div class="notificacao-sino-topo">
            <div>
              <strong>🔔 ${escaparHtml(n.titulo)}</strong>
              ${n.escopo ? `<span class="badge badge-neutral">${escaparHtml(n.escopo.toUpperCase())}</span>` : ""}
              ${n.ocorrencias > 1 ? `<span class="badge badge-warning">${n.ocorrencias}x</span>` : ""}
            </div>
            <span class="chave-mascara">${formatarHorarioLocal(n.atualizado_em || n.criado_em)}</span>
          </div>
          <p class="descricao-pagina">${escaparHtml(n.mensagem || "")}</p>
          <div class="notificacao-sino-acoes">${botoesAcao.join("")}</div>
        </article>
      `;
    }).join("");
  } catch (erro) {
    if (!silencioso) exibirNotificacao(`Falha ao carregar alertas: ${erro.message}`, "erro");
  }
}

function renderizarPainelDecisao(statusDec) {
  if (!statusDec || typeof statusDec !== "object") return;
  if (seloStatusDecisao) {
    const okChave = Boolean(statusDec.chave_configurada);
    seloStatusDecisao.textContent = okChave
      ? `${statusDec.modelo_primario || "gemini-decision-2"} · Cofre OK`
      : "Chave ausente (failover Laya/VAD)";
    seloStatusDecisao.className = `badge ${okChave ? "badge-success" : "badge-warning"}`;
  }
  if (resumoDecisaoSubtitulo) {
    const layaTxt = statusDec.laya_local_instalado ? `Laya local (${statusDec.laya_local_estado || "ocioso"})` : "Laya ausente";
    resumoDecisaoSubtitulo.textContent = `Modo: ${statusDec.modo_ativo} · Primário: ${statusDec.modelo_primario} · Failover: ${layaTxt} → VAD v2.`;
  }
  if (!formularioDecisaoSujo) {
    const focado = document.activeElement;
    if (seletorModoDecisao && focado !== seletorModoDecisao) seletorModoDecisao.value = statusDec.modo_ativo || "decision_api";
    if (decisaoModeloPrimario && focado !== decisaoModeloPrimario) decisaoModeloPrimario.value = statusDec.modelo_primario || "gemini-decision-2";
    if (decisaoModeloSecundario && focado !== decisaoModeloSecundario) decisaoModeloSecundario.value = statusDec.modelo_secundario || "";
    if (decisaoUrlCustomizada && focado !== decisaoUrlCustomizada) decisaoUrlCustomizada.value = statusDec.url_customizada || "";
    if (decisaoMultimodalAudio) decisaoMultimodalAudio.checked = Boolean(statusDec.multimodal_audio);
  }
}

function configurarOuvintesEventos() {
  // Eventos do slider de fatias (30s–5min; descendo <30s gruda no 0, subindo de 0 salta para 30s — teclado acessível WCAG 2.1.1)
  sliderTamanhoFatia?.addEventListener("input", () => {
    const bruto = parseInt(sliderTamanhoFatia.value, 10) || 0;
    let ajustado = Math.min(300, Math.max(0, bruto));
    if (bruto > 0 && bruto < 30) {
      ajustado = ultimoValorSliderFatia === 0 ? 30 : 0;
    }
    if (ajustado !== bruto) sliderTamanhoFatia.value = String(ajustado);
    sincronizarSliderTamanhoFatia(ajustado >= 30, ajustado || 60);
  });
  sliderTamanhoFatia?.addEventListener("change", async () => {
    const valor = parseInt(sliderTamanhoFatia.value, 10) || 0;
    const segEnviar = valor < 30 ? 0 : Math.min(300, valor);
    await enviarAjusteRapido(
      { chunk_seconds: segEnviar },
      segEnviar === 0 ? "Fatiamento desligado (áudio único)." : `Fatias ajustadas para ${formatarDuracaoFatiaLegivel(segEnviar)}.`
    );
  });

  // Cliques nas marcas proporcionais do slider (Off, 30s, 1 min ... 5 min)
  marcasSliderFatia?.addEventListener("click", async (ev) => {
    const marca = ev.target.closest(".marca-slider-fatia");
    if (!marca) return;
    const seg = parseInt(marca.dataset.segundos || "60", 10);
    const ativo = seg >= 30;
    sincronizarSliderTamanhoFatia(ativo, ativo ? seg : 60);
    await enviarAjusteRapido(
      { chunk_seconds: ativo ? seg : 0 },
      !ativo ? "Fatiamento desligado (áudio único)." : `Fatias ajustadas para ${formatarDuracaoFatiaLegivel(seg)}.`
    );
  });

  // Navegação rápida de Preferências e atalhos para Galeria / BYOK
  document.querySelector(".atalhos-preferencias")?.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-alvo-secao]");
    if (!btn) return;
    document.getElementById(btn.dataset.alvoSecao)?.scrollIntoView({ behavior: "smooth", block: "start" });
  });
  botaoAbrirGaleriaAnimacoes?.addEventListener("click", () => {
    const botaoAjustes = document.getElementById("aba-btn-ajustes");
    if (botaoAjustes) ativarAba(botaoAjustes);
    requestAnimationFrame(() => {
      document.getElementById("secao-animacoes-insercao")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  });
  [botaoIrChavesByok, botaoPrefIrChavesByok].forEach((btn) => {
    btn?.addEventListener("click", () => {
      const botaoSaude = document.getElementById("aba-btn-saude");
      if (botaoSaude) ativarAba(botaoSaude);
      requestAnimationFrame(() => {
        document.getElementById("secao-byok-groq")?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  });

  // Filtros e eventos da galeria de animações de inserção
  filtrosGaleriaAnimacoes?.addEventListener("click", (ev) => {
    const pilula = ev.target.closest("[data-categoria-animacao]");
    if (!pilula) return;
    filtroCategoriaAnimacaoAtivo = pilula.dataset.categoriaAnimacao || "todos";
    filtrosGaleriaAnimacoes.querySelectorAll(".filter-pill").forEach((p) => {
      p.classList.toggle("active", p === pilula);
    });
    renderizarGaleriaAnimacoesInsercao();
  });
  galeriaAnimacoesInsercao?.addEventListener("click", async (ev) => {
    const btn = ev.target.closest(".cartao-animacao-insercao");
    if (!btn) return;
    const estilo = btn.dataset.animacaoEstilo || "raio";
    estiloAnimacaoInsercaoAtivo = estilo;
    renderizarGaleriaAnimacoesInsercao();
    await enviarAjusteRapido({ insertion_animation_style: estilo }, `Animação de inserção: ${btn.querySelector("strong")?.textContent || estilo}.`);
  });
  seletorIntensidadeAnimacao?.addEventListener("change", async () => {
    await enviarAjusteRapido(
      { insertion_animation_intensity: seletorIntensidadeAnimacao.value || "sutil" },
      `Intensidade da animação: ${seletorIntensidadeAnimacao.value}.`
    );
  });
  botaoTestarAnimacaoInsercao?.addEventListener("click", testarAnimacaoInsercaoAgora);
  botaoEstudioTestarAnimacao?.addEventListener("click", testarAnimacaoInsercaoAgora);

  // Eventos da Central de Notificações (Sininho)
  document.getElementById("aba-btn-notificacoes")?.addEventListener("click", () => carregarNotificacoesCentral(false));
  botaoAtualizarNotificacoes?.addEventListener("click", () => carregarNotificacoesCentral(false));
  botaoMarcarTodasLidas?.addEventListener("click", async () => {
    await fetch(`${BASE_API}/notificacoes/marcar-lidas`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    await carregarNotificacoesCentral(false);
    exibirNotificacao("Todos os alertas marcados como lidos.", "sucesso");
  });
  listaNotificacoesCentral?.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-notif-acao]");
    if (!btn) return;
    const acao = btn.dataset.notifAcao;
    if (acao === "marcar_lida") {
      await fetch(`${BASE_API}/notificacoes/marcar-lidas`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: btn.dataset.notifId }) });
      carregarNotificacoesCentral(false);
    } else if (acao === "remover") {
      await fetch(`${BASE_API}/notificacoes/${encodeURIComponent(btn.dataset.notifId || "")}`, { method: "DELETE" });
      carregarNotificacoesCentral(false);
    } else if (acao === "testar_chave") {
      await testarChaveByok(btn.dataset.idChave, btn);
      await carregarNotificacoesCentral(true);
    } else if (acao === "testar_decisao") {
      btn.disabled = true;
      try {
        const resp = await fetch(`${BASE_API}/decisao/testar`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ modelo: (decisaoModeloPrimario?.value || "").trim() || "gemini-decision-2" }),
        });
        const dados = await resp.json();
        if (dados.status) renderizarPainelDecisao(dados.status);
        exibirNotificacao(dados.detalhe || (dados.ok ? "Decision 2 OK!" : "Falha no teste"), dados.ok ? "sucesso" : "erro");
      } catch (erro) {
        exibirNotificacao(`Erro ao testar Decision 2: ${erro.message}`, "erro");
      } finally {
        btn.disabled = false;
      }
      await carregarNotificacoesCentral(true);
    } else if (acao === "liberar_molho") {
      await liberarMolhoChaveByok(btn.dataset.idChave, btn.dataset.escopo || null);
      await carregarNotificacoesCentral(false);
    }
  });

  // Eventos do Verificador de Continuidade (Gemini Decision 2)
  [seletorModoDecisao, decisaoModeloPrimario, decisaoModeloSecundario, decisaoUrlCustomizada, decisaoMultimodalAudio].forEach((el) => {
    el?.addEventListener("change", () => { formularioDecisaoSujo = true; });
    el?.addEventListener("input", () => { formularioDecisaoSujo = true; });
  });
  botaoSalvarRegrasDecisao?.addEventListener("click", async () => {
    await enviarAjusteRapido(
      {
        phrase_continuity_mode: seletorModoDecisao?.value || "decision_api",
        decision_primary_model: (decisaoModeloPrimario?.value || "").trim() || "gemini-decision-2",
        decision_secondary_model: (decisaoModeloSecundario?.value || "").trim(),
        decision_api_url: (decisaoUrlCustomizada?.value || "").trim(),
        decision_multimodal_audio: Boolean(decisaoMultimodalAudio?.checked),
      },
      "Configurações do verificador de continuidade salvas."
    );
    formularioDecisaoSujo = false;
    carregarStatus(true);
  });
  botaoSalvarChaveDecisao?.addEventListener("click", async () => {
    const chave = (decisaoNovaChave?.value || "").trim();
    if (!chave) {
      exibirNotificacao("Cole uma chave válida antes de salvar.", "alerta");
      return;
    }
    try {
      const resp = await fetch(`${BASE_API}/decisao/chave`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: chave, label: "Gemini Decision" }),
      });
      const dados = await resp.json();
      if (!resp.ok) throw new Error(dados.detail || `HTTP ${resp.status}`);
      if (decisaoNovaChave) decisaoNovaChave.value = "";
      if (dados.status) renderizarPainelDecisao(dados.status);
      exibirNotificacao("Chave Decision salva no cofre local (0600).", "sucesso");
    } catch (erro) {
      exibirNotificacao(`Erro ao salvar chave Decision: ${erro.message}`, "erro");
    }
  });
  botaoTestarDecisao?.addEventListener("click", async () => {
    if (botaoTestarDecisao) botaoTestarDecisao.disabled = true;
    try {
      const resp = await fetch(`${BASE_API}/decisao/testar`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ modelo: (decisaoModeloPrimario?.value || "").trim() || "gemini-decision-2" }),
      });
      const dados = await resp.json();
      if (dados.status) renderizarPainelDecisao(dados.status);
      exibirNotificacao(dados.detalhe || (dados.ok ? "Decision 2 OK!" : "Falha no teste"), dados.ok ? "sucesso" : "erro");
    } catch (erro) {
      exibirNotificacao(`Erro ao testar Decision 2: ${erro.message}`, "erro");
    } finally {
      if (botaoTestarDecisao) botaoTestarDecisao.disabled = false;
    }
  });

  botaoAtualizarTudo?.addEventListener("click", () => {
    formularioAjustesSujo = false;
    formularioByokSujo = false;
    formularioDecisaoSujo = false;
    atualizarEstadoBarraPreferencias(false);
    carregarStatus(false);
    carregarHistorico(false, true);
    carregarNotificacoesCentral(true);
    exibirNotificacao("Dados sincronizados.", "info");
  });

  botaoExecutarAutoteste?.addEventListener("click", executarAutotesteAgora);
  botaoLimparPausaGroq?.addEventListener("click", limparPausaGroq);
  botaoTestarLocal?.addEventListener("click", testarMotorLocal);

  // Protege edições não salvas contra sobrescrita durante o polling de 4.5s
  formularioConfiguracoes?.addEventListener("input", () => {
    formularioAjustesSujo = true;
    atualizarEstadoBarraPreferencias(true);
    atualizarRotuloBotaoLimpeza();
  });
  formularioConfiguracoes?.addEventListener("change", () => {
    formularioAjustesSujo = true;
    atualizarEstadoBarraPreferencias(true);
    atualizarRotuloBotaoLimpeza();
  });
  [
    byokModoRoteamento,
    byokEstrategiaRoteamento,
    byokErrosMolho,
    byokDegrausMolho,
    byokDiasAlerta,
    byokAlertasDia,
    byokMolho429,
    byokLocalEmergencia,
  ].forEach((controle) => {
    controle?.addEventListener("input", () => { formularioByokSujo = true; });
    controle?.addEventListener("change", () => { formularioByokSujo = true; });
  });

  botoesAbas.forEach((botao, indice) => {
    botao.addEventListener("click", () => ativarAba(botao));
    botao.addEventListener("keydown", (evento) => {
      if (evento.key === "Home") {
        evento.preventDefault();
        ativarAba(botoesAbas[0]);
        botoesAbas[0].focus();
        return;
      }
      if (evento.key === "End") {
        evento.preventDefault();
        const ultimo = botoesAbas[botoesAbas.length - 1];
        ativarAba(ultimo);
        ultimo.focus();
        return;
      }
      if (!["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp"].includes(evento.key)) return;
      evento.preventDefault();
      const deslocamento = (evento.key === "ArrowRight" || evento.key === "ArrowDown") ? 1 : -1;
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
      exibirNotificacao("Prédio de 5 toasts + barra semáforo disparado na tela.", "sucesso");
    } catch (erro) {
      exibirNotificacao(`Erro no teste de toasts: ${erro.message}`, "erro");
    }
  });

  rapidoFormatoRecuperacao?.addEventListener("change", (e) => {
    enviarAjusteRapido({ recovery_notification_format: e.target.value }, "Formato de recuperação atualizado.");
  });

  rapidoModoToastsFatias?.addEventListener("change", (e) => {
    enviarAjusteRapido({ chunk_toasts_mode: e.target.value }, "Modo de toasts por parte atualizado.");
  });

  rapidoTemaProgressoToast?.addEventListener("change", (e) => {
    enviarAjusteRapido({ toast_progress_color_theme: e.target.value }, "Paleta da barra de progresso atualizada.");
  });

  alternadorStreamingRapido?.addEventListener("change", (e) => {
    const ativo = Boolean(e.target.checked);
    enviarAjusteRapido(
      {
        chunk_backup_enabled: ativo,
        progressive_transcription_enabled: ativo,
        progressive_insertion_enabled: ativo,
      },
      ativo ? "Streaming por fatias reativado (padrão 1 min)." : "Fatiamento e streaming desativados (áudio único)."
    );
  });

  // Eventos BYOK Groq
  botaoAbrirFormChave?.addEventListener("click", () => {
    if (painelCadastroChave) painelCadastroChave.hidden = !painelCadastroChave.hidden;
  });
  botaoFecharFormChave?.addEventListener("click", () => {
    if (painelCadastroChave) painelCadastroChave.hidden = true;
  });
  botaoConfirmarNovaChave?.addEventListener("click", adicionarChaveGroqPainel);
  botaoImportarLoteChaves?.addEventListener("click", importarLoteChavesPainel);
  botaoLiberarMolhoByok?.addEventListener("click", () => liberarMolhoChaveByok(null));
  botaoSalvarRegrasByok?.addEventListener("click", salvarRegrasByok);
  botaoLimparAudiosAntigos?.addEventListener("click", limparAudiosAntigosPainel);

  elementoListaChavesByok?.addEventListener("click", (evento) => {
    const botao = evento.target.closest("[data-acao-chave]");
    if (!botao) return;
    const acao = botao.dataset.acaoChave;
    const idChave = botao.dataset.idChave;
    if (!idChave) return;
    if (acao === "testar") testarChaveByok(idChave, botao);
    else if (acao === "liberar") liberarMolhoChaveByok(idChave);
    else if (acao === "alternar") alternarAtivaChaveByok(idChave, botao.dataset.ativa === "true");
    else if (acao === "remover") removerChaveByok(idChave);
    else if (acao === "subir") moverPrioridadeChaveByok(idChave, -1);
    else if (acao === "descer") moverPrioridadeChaveByok(idChave, 1);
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

  botaoAtualizarLogs?.addEventListener("click", () => carregarLogsAplicativo());
  filtroNivelLogs?.addEventListener("change", () => carregarLogsAplicativo());
  filtroLimiteLogs?.addEventListener("change", () => carregarLogsAplicativo());
  filtroBuscaLogs?.addEventListener("input", () => {
    clearTimeout(temporizadorFiltroLogs);
    temporizadorFiltroLogs = setTimeout(() => carregarLogsAplicativo(), 260);
  });
  botaoCopiarLogs?.addEventListener("click", async () => {
    try {
      const texto = ultimasLinhasLogsCache
        .map((it) => `${it.timestamp} | ${it.nivel} | ${it.modulo} | ${it.mensagem}`)
        .join("\n");
      if (!texto) {
        exibirNotificacao("Nenhuma linha de log carregada para copiar.", "alerta");
        return;
      }
      await navigator.clipboard.writeText(texto);
      exibirNotificacao(`${ultimasLinhasLogsCache.length} linha(s) copiada(s).`, "sucesso");
    } catch (erro) {
      exibirNotificacao(`Não foi possível copiar os logs: ${erro.message}`, "erro");
    }
  });
  botaoLimparLogs?.addEventListener("click", async () => {
    try {
      const resp = await fetch(`${BASE_API}/logs/limpar`, { method: "POST" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      await carregarLogsAplicativo();
      exibirNotificacao("Arquivo de log limpo com sucesso.", "sucesso");
    } catch (erro) {
      exibirNotificacao(`Erro ao limpar logs: ${erro.message}`, "erro");
    }
  });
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
  if (MAPA_TITULOS_ABAS[idAlvo]) {
    document.title = MAPA_TITULOS_ABAS[idAlvo];
  }
  if (idAlvo === "tab-studio") {
    redimensionarCanvasAltaDefinicao();
    if (typeof reativarMotorOndas === "function") reativarMotorOndas();
  } else if (idAlvo === "tab-settings") {
    if (typeof reativarMotorOndas === "function") reativarMotorOndas();
  } else if (idAlvo === "tab-health") {
    carregarLogsAplicativo();
  }
}

async function carregarLogsAplicativo() {
  if (!consoleLogsApp) return;
  const params = new URLSearchParams();
  params.set("limit", filtroLimiteLogs?.value || "250");
  const nivel = filtroNivelLogs?.value || "TODOS";
  if (nivel && nivel !== "TODOS") params.set("level", nivel);
  const busca = (filtroBuscaLogs?.value || "").trim();
  if (busca) params.set("query", busca);

  try {
    const resp = await fetch(`${BASE_API}/logs?${params.toString()}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const dados = await resp.json();
    const linhas = Array.isArray(dados.linhas) ? dados.linhas : [];
    ultimasLinhasLogsCache = linhas;

    if (metaArquivoLogs) {
      const kb = ((Number(dados.total_arquivo_bytes) || 0) / 1024).toFixed(1);
      metaArquivoLogs.textContent = `${dados.caminho || "aplicativo.log"} · ${kb} KB · ${linhas.length}/${dados.total_encontradas ?? linhas.length} linha(s)`;
    }

    if (linhas.length === 0) {
      consoleLogsApp.innerHTML = `<p class="descricao-pagina">Nenhum evento encontrado para os filtros selecionados.</p>`;
      return;
    }

    const seloMapa = { ERROR: "✕ ERRO", WARNING: "⚠ AVISO", INFO: "✓ INFO" };
    // Mais recentes no topo para leitura imediata de erros
    const ordenadas = [...linhas].reverse();
    consoleLogsApp.innerHTML = ordenadas.map((item) => {
      const nivelItem = String(item.nivel || "INFO").toUpperCase();
      const classeNivel = nivelItem.toLowerCase();
      const selo = seloMapa[nivelItem] || nivelItem;
      return `
        <div class="linha-log-item nivel-${escaparHtml(classeNivel)}">
          <span class="log-ts">${escaparHtml(item.timestamp || "")}</span>
          <span class="log-selo ${escaparHtml(classeNivel)}">${escaparHtml(selo)}</span>
          <span class="log-mod">${escaparHtml(item.modulo || "app")}</span>
          <span class="log-msg">${escaparHtml(item.mensagem || "")}</span>
        </div>
      `;
    }).join("");
  } catch (erro) {
    consoleLogsApp.innerHTML = `<p class="descricao-pagina">Falha ao carregar logs: ${escaparHtml(erro.message)}</p>`;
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
      carregarStatus(true, true);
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
async function carregarStatus(emSegundoPlano = false, ignorarCache = false) {
  try {
    const urlStatus = ignorarCache ? `${BASE_API}/status?sem_cache=true` : `${BASE_API}/status`;
    const resposta = await fetch(urlStatus);
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    estadoPainel.configuracoes = dados;
    estadoPainel.estatisticas = dados.stats || {};
    estadoPainel.conectado = true;

    atualizarInterfaceStatus(dados);
    if (dados.daemon_state) aplicarEstadoTempoRealDaemon(dados.daemon_state);
    if (dados.providers_status) renderizarStatusMotores(dados.providers_status);
    if (dados.groq_byok) renderizarPainelByok(dados.groq_byok);
    if (dados.decision_status) renderizarPainelDecisao(dados.decision_status);
    if (typeof dados.notificacoes_nao_lidas === "number" && contadorAbaNotificacoes) {
      const n = dados.notificacoes_nao_lidas;
      contadorAbaNotificacoes.textContent = String(n);
      contadorAbaNotificacoes.classList.toggle("badge-sino-alerta", n > 0);
      contadorAbaNotificacoes.classList.toggle("badge-sino-zero", n === 0);
    }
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
        ? `Bateria aprovada: ${ORDEM_ETAPAS_DIAGNOSTICO.length}/${ORDEM_ETAPAS_DIAGNOSTICO.length} etapas OK (${relatorio.duracao_ms || 0}ms).`
        : "Bateria concluída com alertas — revise os cartões.",
      relatorio.ok ? "sucesso" : "alerta"
    );
  } catch (erro) {
    exibirNotificacao(`Erro no autoteste: ${erro.message}`, "erro");
  } finally {
    if (botaoExecutarAutoteste) {
      botaoExecutarAutoteste.disabled = false;
      const span = botaoExecutarAutoteste.querySelector("span");
      if (span) span.textContent = "Executar bateria (11 testes)";
    }
  }
}

async function enviarAjusteRapido(carga, mensagemSucesso) {
  try {
    const resposta = await fetch(`${BASE_API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(carga),
    });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    estadoPainel.configuracoes = { ...estadoPainel.configuracoes, ...dados };
    atualizarInterfaceStatus(estadoPainel.configuracoes);
    exibirNotificacao(mensagemSucesso, "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao atualizar preferência: ${erro.message}`, "erro");
  }
}

async function salvarRegrasByok() {
  const degraus = (byokDegrausMolho?.value || "5, 10, 120, 720")
    .split(/[,;]+/)
    .map((x) => parseInt(x.trim(), 10))
    .filter((n) => Number.isFinite(n) && n >= 1);

  const carga = {
    groq_routing_mode: byokModoRoteamento?.value || "roteamento_byok",
    groq_routing_strategy: byokEstrategiaRoteamento?.value || "prioridade",
    groq_errors_before_cooldown: Math.max(1, parseInt(byokErrosMolho?.value || "2", 10) || 2),
    groq_cooldown_steps_minutes: degraus.length ? degraus : [5, 10, 120, 720],
    groq_key_alert_after_days: Math.max(1, parseInt(byokDiasAlerta?.value || "1", 10) || 1),
    groq_key_alerts_per_day: Math.max(0, parseInt(byokAlertasDia?.value || "2", 10) || 0),
    groq_immediate_cooldown_on_429: Boolean(byokMolho429?.checked),
    local_emergency_only: Boolean(byokLocalEmergencia?.checked),
  };
  await enviarAjusteRapido(carga, "Regras de roteamento BYOK e molho salvas.");
  formularioByokSujo = false;
  carregarStatus(true);
}

function atualizarRotuloBotaoLimpeza() {
  if (!botaoLimparAudiosAntigos) return;
  const valorDigitado = parseInt(campoRetencaoAudios?.value || "0", 10) || 0;
  const diasEfetivos = valorDigitado > 0 ? valorDigitado : 30;
  botaoLimparAudiosAntigos.textContent = `Limpar > ${diasEfetivos} dias`;
}

async function adicionarChaveGroqPainel() {
  const chaveApi = (campoNovaChaveApi?.value || "").trim();
  const apelido = (campoNovaChaveApelido?.value || "").trim();
  const testarAntes = Boolean(campoNovaChaveTestar?.checked);
  if (!chaveApi) {
    exibirNotificacao("Informe a chave API Groq (gsk_...).", "alerta");
    return;
  }
  if (botaoConfirmarNovaChave) botaoConfirmarNovaChave.disabled = true;
  try {
    const resp = await fetch(`${BASE_API}/chaves-groq`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: chaveApi, label: apelido, enabled: true, test_first: testarAntes }),
    });
    const dados = await resp.json();
    if (!resp.ok) throw new Error(dados.detail || `HTTP ${resp.status}`);
    if (campoNovaChaveApi) campoNovaChaveApi.value = "";
    if (campoNovaChaveApelido) campoNovaChaveApelido.value = "";
    if (dados.resumo) renderizarPainelByok(dados.resumo);
    const msgTeste = dados.teste ? ` (${dados.teste.ok ? "teste OK" : dados.teste.detalhe})` : "";
    exibirNotificacao(`Chave adicionada ao cofre local${msgTeste}.`, dados.teste && !dados.teste.ok ? "alerta" : "sucesso");
    carregarStatus(true);
  } catch (erro) {
    exibirNotificacao(`Falha ao adicionar chave: ${erro.message}`, "erro");
  } finally {
    if (botaoConfirmarNovaChave) botaoConfirmarNovaChave.disabled = false;
  }
}

async function importarLoteChavesPainel() {
  const linhas = (campoLoteChavesTexto?.value || "").trim();
  if (!linhas) {
    exibirNotificacao("Cole ao menos uma chave para importar.", "alerta");
    return;
  }
  if (botaoImportarLoteChaves) botaoImportarLoteChaves.disabled = true;
  try {
    const resp = await fetch(`${BASE_API}/chaves-groq/importar-lote`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lines: linhas }),
    });
    const dados = await resp.json();
    if (!resp.ok) throw new Error(dados.detail || `HTTP ${resp.status}`);
    if (campoLoteChavesTexto) campoLoteChavesTexto.value = "";
    if (dados.resumo) renderizarPainelByok(dados.resumo);
    exibirNotificacao(
      `Importação concluída: ${dados.adicionadas || 0} adicionada(s), ${dados.ignoradas || 0} ignorada(s).`,
      (dados.adicionadas || 0) > 0 ? "sucesso" : "alerta"
    );
    carregarStatus(true);
  } catch (erro) {
    exibirNotificacao(`Erro na importação: ${erro.message}`, "erro");
  } finally {
    if (botaoImportarLoteChaves) botaoImportarLoteChaves.disabled = false;
  }
}

async function testarChaveByok(idChave, botao) {
  if (botao) {
    botao.disabled = true;
    botao.textContent = "Testando...";
  }
  try {
    const resp = await fetch(`${BASE_API}/chaves-groq/${encodeURIComponent(idChave)}/testar`, { method: "POST" });
    const dados = await resp.json();
    if (dados.resumo) renderizarPainelByok(dados.resumo);
    exibirNotificacao(dados.detalhe || (dados.ok ? "Chave OK." : "Chave falhou."), dados.ok ? "sucesso" : "erro");
    carregarStatus(true);
  } catch (erro) {
    exibirNotificacao(`Erro ao testar chave: ${erro.message}`, "erro");
  } finally {
    if (botao) {
      botao.disabled = false;
      botao.textContent = "Testar";
    }
  }
}

async function liberarMolhoChaveByok(idChave, escopo = null) {
  try {
    const corpo = {};
    if (idChave) corpo.id_chave = idChave;
    if (escopo) corpo.escopo = escopo;
    const resp = await fetch(`${BASE_API}/chaves-groq/liberar-molho`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(corpo),
    });
    const dados = await resp.json();
    if (dados.resumo) renderizarPainelByok(dados.resumo);
    if (dados.providers_status) renderizarStatusMotores(dados.providers_status);
    exibirNotificacao(`Molho liberado (${dados.liberadas || 0} chave(s)).`, "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao liberar molho: ${erro.message}`, "erro");
  }
}

async function alternarAtivaChaveByok(idChave, estaAtiva) {
  try {
    const resp = await fetch(`${BASE_API}/chaves-groq/${encodeURIComponent(idChave)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: !estaAtiva }),
    });
    const dados = await resp.json();
    if (!resp.ok) throw new Error(dados.detail || `HTTP ${resp.status}`);
    if (dados.resumo) renderizarPainelByok(dados.resumo);
    exibirNotificacao(!estaAtiva ? "Chave ativada no roteador." : "Chave pausada.", "info");
    carregarStatus(true);
  } catch (erro) {
    exibirNotificacao(`Erro ao atualizar chave: ${erro.message}`, "erro");
  }
}

async function removerChaveByok(idChave) {
  try {
    const resp = await fetch(`${BASE_API}/chaves-groq/${encodeURIComponent(idChave)}`, { method: "DELETE" });
    const dados = await resp.json();
    if (!resp.ok) throw new Error(dados.detail || `HTTP ${resp.status}`);
    if (dados.resumo) renderizarPainelByok(dados.resumo);
    exibirNotificacao("Chave removida do cofre local.", "info");
    carregarStatus(true);
  } catch (erro) {
    exibirNotificacao(erro.message, "alerta");
  }
}

async function moverPrioridadeChaveByok(idChave, delta) {
  const ids = chavesByokEmCache.map((c) => c.id_chave);
  const idx = ids.indexOf(idChave);
  const novoIdx = idx + delta;
  if (idx < 0 || novoIdx < 0 || novoIdx >= ids.length) return;
  [ids[idx], ids[novoIdx]] = [ids[novoIdx], ids[idx]];
  try {
    const resp = await fetch(`${BASE_API}/chaves-groq/reordenar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order: ids }),
    });
    const dados = await resp.json();
    if (dados.resumo) renderizarPainelByok(dados.resumo);
    exibirNotificacao("Ordem de prioridade atualizada.", "sucesso");
  } catch (erro) {
    exibirNotificacao(`Erro ao reordenar: ${erro.message}`, "erro");
  }
}

async function limparAudiosAntigosPainel() {
  if (botaoLimparAudiosAntigos) botaoLimparAudiosAntigos.disabled = true;
  try {
    const valorDigitado = parseInt(campoRetencaoAudios?.value || "0", 10) || 0;
    const dias = valorDigitado > 0 ? valorDigitado : 30;
    const resposta = await fetch(`${BASE_API}/manutencao/limpar-audios-antigos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ days: dias }),
    });
    const dados = await resposta.json();
    exibirNotificacao(
      `Limpeza segura (> ${dados.dias}d): ${dados.arquivos_removidos} arquivo(s) removido(s) (${dados.megabytes_liberados} MB).`,
      "sucesso"
    );
  } catch (erro) {
    exibirNotificacao(`Erro na limpeza: ${erro.message}`, "erro");
  } finally {
    if (botaoLimparAudiosAntigos) botaoLimparAudiosAntigos.disabled = false;
  }
}

function renderizarPainelByok(resumo) {
  if (!resumo || typeof resumo !== "object") return;
  chavesByokEmCache = Array.isArray(resumo.chaves) ? resumo.chaves : [];

  if (resumoByokSubtitulo) {
    const modoTxt = resumo.modo_roteamento === "unica" ? "Conta Única" : "Roteamento Automático BYOK";
    const degrausTxt = (resumo.degraus_molho_minutos || [5, 10, 120, 720]).map((m) => (m >= 60 ? `${Math.round(m / 60)}h` : `${m}m`)).join(" → ");
    const llmDisp = resumo.resumo_llm?.chaves_disponiveis ?? resumo.chaves_disponiveis ?? 0;
    const permQtd = resumo.chaves_quarentena_permanente || 0;
    resumoByokSubtitulo.textContent = `${modoTxt} · STT ${resumo.chaves_disponiveis || 0}/${resumo.chaves_no_escopo ?? resumo.chaves_ativas ?? 0} · LLM ${llmDisp}/${resumo.chaves_no_escopo ?? resumo.chaves_ativas ?? 0}${permQtd > 0 ? ` · ${permQtd} quarentena perm.` : ""} · Escada: ${degrausTxt} → Permanente.`;
  }

  if (!formularioByokSujo) {
    const focado = document.activeElement;
    if (byokModoRoteamento && focado !== byokModoRoteamento) byokModoRoteamento.value = resumo.modo_roteamento || "roteamento_byok";
    if (byokEstrategiaRoteamento && focado !== byokEstrategiaRoteamento) byokEstrategiaRoteamento.value = resumo.estrategia_roteamento || "prioridade";
    if (byokErrosMolho && focado !== byokErrosMolho) byokErrosMolho.value = resumo.erros_para_molho ?? 2;
    if (byokDegrausMolho && focado !== byokDegrausMolho) byokDegrausMolho.value = (resumo.degraus_molho_minutos || [5, 10, 120, 720]).join(", ");
    if (byokDiasAlerta && focado !== byokDiasAlerta) byokDiasAlerta.value = resumo.dias_alerta_chave_falha ?? 1;
    if (byokAlertasDia && focado !== byokAlertasDia) byokAlertasDia.value = resumo.alertas_chave_por_dia ?? 2;
    if (byokMolho429) byokMolho429.checked = resumo.molho_imediato_em_429 !== false;
  }

  if (!elementoListaChavesByok) return;
  if (chavesByokEmCache.length === 0) {
    elementoListaChavesByok.innerHTML = `<div class="empty-state"><p>Nenhuma chave Groq cadastrada. Clique em <strong>+ Adicionar chave</strong> para configurar o roteamento BYOK.</p></div>`;
    return;
  }

  const formatarSeloEscopo = (rotulo, infoEsc) => {
    if (!infoEsc) return "";
    if (infoEsc.quarentena_permanente || infoEsc.status === "quarentena_permanente") {
      return `<span class="badge badge-error">${rotulo}: Quarentena Perm.</span>`;
    }
    if (infoEsc.em_molho || infoEsc.status === "molho") {
      return `<span class="badge badge-warning">${rotulo}: Molho N${infoEsc.nivel_molho || 1}</span>`;
    }
    if (infoEsc.status === "desativada") {
      return `<span class="badge badge-neutral">${rotulo}: Pausada</span>`;
    }
    return `<span class="badge badge-success">${rotulo}: Pronta</span>`;
  };

  elementoListaChavesByok.innerHTML = chavesByokEmCache.map((c, idx) => {
    const idSeg = escaparHtml(c.id_chave);
    const infoStt = c.escopos?.stt || c;
    const infoLlm = c.escopos?.llm || null;
    const seloOrigem = c.origem === "ambiente"
      ? `<span class="badge badge-neutral">CLI / Env</span>`
      : `<span class="badge badge-neutral">Cofre local</span>`;
    const algumBloqueio = Boolean(c.em_molho || c.quarentena_permanente || infoLlm?.em_molho || infoLlm?.quarentena_permanente);
    const barraMolho = c.em_molho && !c.quarentena_permanente
      ? `<progress class="progresso-molho" value="${Math.round((c.molho_progresso || 0) * 100)}" max="100" aria-label="Progresso de recuperação do molho de ${escaparHtml(c.apelido)}"></progress>`
      : "";

    return `
      <article class="cartao-chave-byok estado-${escaparHtml(c.status || "pronta")}">
        <div class="chave-topo">
          <div class="chave-identidade">
            <span class="chave-ordem">#${idx + 1}</span>
            <strong>${escaparHtml(c.apelido)}</strong>
            <span class="chave-mascara">${escaparHtml(c.chave_mascarada)}</span>
            <span class="pilulas-escopo-chave">
              ${formatarSeloEscopo("STT", infoStt)}
              ${infoLlm ? formatarSeloEscopo("LLM", infoLlm) : ""}
            </span>
            ${seloOrigem}
          </div>
          <div class="chave-acoes">
            <button type="button" class="btn btn-ghost btn-sm" data-acao-chave="subir" data-id-chave="${idSeg}" ${idx === 0 ? "disabled" : ""} aria-label="Aumentar prioridade">↑</button>
            <button type="button" class="btn btn-ghost btn-sm" data-acao-chave="descer" data-id-chave="${idSeg}" ${idx === chavesByokEmCache.length - 1 ? "disabled" : ""} aria-label="Diminuir prioridade">↓</button>
            <button type="button" class="btn btn-outline btn-sm" data-acao-chave="testar" data-id-chave="${idSeg}">Testar</button>
            ${algumBloqueio ? `<button type="button" class="btn btn-outline btn-sm" data-acao-chave="liberar" data-id-chave="${idSeg}">Liberar</button>` : ""}
            <button type="button" class="btn btn-outline btn-sm" data-acao-chave="alternar" data-id-chave="${idSeg}" data-ativa="${c.ativa ? "true" : "false"}">${c.ativa ? "Pausar" : "Ativar"}</button>
            ${c.origem === "painel" ? `<button type="button" class="btn btn-danger-ghost btn-sm" data-acao-chave="remover" data-id-chave="${idSeg}">Excluir</button>` : ""}
          </div>
        </div>
        ${barraMolho}
        <div class="chave-rodape">
          <span>${escaparHtml(c.detalhe || "")}${c.ultimo_erro_motivo ? ` · Último erro: ${escaparHtml(c.ultimo_erro_motivo)}` : ""}</span>
          <span>STT ✓ ${infoStt.total_sucessos || 0} · ✕ ${infoStt.total_erros || 0}${infoLlm ? ` | LLM ✓ ${infoLlm.total_sucessos || 0} · 429: ${infoLlm.total_429 || 0}` : ""}</span>
        </div>
      </article>
    `;
  }).join("");
}

async function limparPausaGroq() {
  try {
    const resposta = await fetch(`${BASE_API}/provedores/resetar-cooldown`, { method: "POST" });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const dados = await resposta.json();
    if (dados.providers_status) renderizarStatusMotores(dados.providers_status);
    carregarStatus(true);
    exibirNotificacao("Cooldown e molho da Groq liberados.", "sucesso");
  } catch (erro) {
    exibirNotificacao(`Falha ao liberar pausa: ${erro.message}`, "erro");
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
  if (resumoEstudioOndaAtiva) {
    resumoEstudioOndaAtiva.textContent = `Ondas: ${MAPA_NOMES_ONDAS[estiloOverlayAtivo] || estiloOverlayAtivo}`;
  }
  if (resumoEstudioToastAtivo) {
    resumoEstudioToastAtivo.textContent = `Toast: ${MAPA_NOMES_TOASTS[estiloToastAtivo] || estiloToastAtivo}`;
  }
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
    no_focus_modal_alert: Boolean(campoModalSemFoco?.checked),
    native_toasts_enabled: Boolean(campoToastsNativos?.checked),
    insertion_method: campoMetodoInsercao?.value || "clipboard_paste",
    local_whisper_model: campoModeloWhisperLocal?.value || "auto",
    auto_start_login: Boolean(campoAutoinicio?.checked),
    chunk_backup_enabled: Boolean(campoBackupFatias?.checked),
    chunk_start_seconds: Math.max(5, parseInt(campoInicioFatias?.value || "60", 10) || 60),
    chunk_seconds: Math.max(5, Math.min(300, parseInt(campoDuracaoFatia?.value || "60", 10) || 60)),
    chunk_overlap_seconds: Math.max(0, parseFloat(campoSobreposicao?.value || "1") || 0),
    smart_pause_split_enabled: Boolean(campoCortePausa?.checked),
    smart_pause_search_window_seconds: Math.max(0, Math.min(12, parseFloat(campoJanelaPausa?.value ?? "6") || 0)),
    provider_max_retries: Math.max(1, parseInt(campoMaxTentativas?.value || "3", 10) || 3),
    silence_auto_stop_seconds: Math.max(10, parseInt(campoParadaSilencio?.value || "120", 10) || 120),
    progressive_transcription_enabled: Boolean(campoTranscricaoProgressiva?.checked),
    progressive_insertion_enabled: Boolean(campoInsercaoProgressiva?.checked),
    progressive_rewrite_enabled: Boolean(campoReescritaProgressiva?.checked),
    recovery_notification_format: campoFormatoRecuperacao?.value || "toast",
    recovery_bubble_mode: campoModoRecuperacao?.value || "sempre",
    recovery_bubble_click_action: campoAcaoCliqueRecuperacao?.value || "copiar",
    recovery_bubble_seconds: Math.max(5, parseInt(campoBolhaSegundos?.value || "30", 10) || 30),
    recovery_bubble_long_seconds: Math.max(10, parseInt(campoBolhaLongaSegundos?.value || "60", 10) || 60),
    recovery_long_threshold_seconds: Math.max(30, parseInt(campoLimiarLongaSegundos?.value || "300", 10) || 300),
    anti_hallucination_enabled: Boolean(campoAntiAlucinacao?.checked),
    chunk_toasts_mode: campoModoToastsFatias?.value || "individual",
    max_visible_toasts: Math.max(1, Math.min(8, parseInt(campoMaxToastsVisiveis?.value || "5", 10) || 5)),
    toast_progress_color_theme: campoTemaProgressoToast?.value || "semaforo",
    toast_progress_bar_enabled: Boolean(campoBarraProgressoToast?.checked),
    audio_retention_days: Math.max(0, parseInt(campoRetencaoAudios?.value || "0", 10) || 0),
    auto_restart_error_threshold: Math.max(2, parseInt(campoAutoReiniciar?.value || "3", 10) || 3),
    hotkey: campoAtalho?.value || "Alt",
    language: campoIdioma?.value || "pt",
    groq_stt_model: (campoModeloStt?.value || "").trim() || "whisper-large-v3-turbo",
    groq_llm_model: (campoModeloLlm?.value || "").trim() || "qwen/qwen3.8-27b",
    overlay_style: estiloOverlayAtivo,
    toast_style: estiloToastAtivo,
    insertion_animation_style: estiloAnimacaoInsercaoAtivo,
    insertion_animation_intensity: seletorIntensidadeAnimacao?.value || "sutil",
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
    formularioAjustesSujo = false;
    atualizarEstadoBarraPreferencias(false);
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
    overlay_style: "ondas_fluida",
    toast_style: "escadinha_gaveta",
    insertion_method: "clipboard_paste",
    local_whisper_model: "auto",
    auto_start_login: true,
    chunk_backup_enabled: true,
    chunk_start_seconds: 60,
    chunk_seconds: 60,
    chunk_overlap_seconds: 1.0,
    smart_pause_split_enabled: true,
    smart_pause_search_window_seconds: 6.0,
    anti_hallucination_enabled: true,
    phrase_continuity_mode: "decision_api",
    decision_primary_model: "gemini-decision-2",
    decision_secondary_model: "",
    decision_api_url: "",
    decision_multimodal_audio: false,
    insertion_animation_style: "raio",
    insertion_animation_intensity: "sutil",
    progressive_transcription_enabled: true,
    progressive_insertion_enabled: true,
    progressive_rewrite_enabled: true,
    recovery_notification_format: "toast",
    recovery_bubble_mode: "sempre",
    recovery_bubble_click_action: "copiar",
    chunk_toasts_mode: "individual",
    toast_progress_bar_enabled: true,
    toast_progress_color_theme: "semaforo",
    max_visible_toasts: 5,
    groq_routing_mode: "roteamento_byok",
    groq_routing_strategy: "prioridade",
    groq_errors_before_cooldown: 2,
    groq_immediate_cooldown_on_429: true,
    groq_cooldown_steps_minutes: [5, 10, 120, 720],
    groq_key_alert_after_days: 1,
    groq_key_alerts_per_day: 2,
    local_emergency_only: true,
    audio_retention_days: 0,
    provider_max_retries: 3,
    silence_auto_stop_seconds: 120,
    recovery_bubble_seconds: 30,
    recovery_bubble_long_seconds: 60,
    recovery_long_threshold_seconds: 300,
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
    const dados = await resposta.json();
    formularioAjustesSujo = false;
    formularioByokSujo = false;
    formularioDecisaoSujo = false;
    atualizarEstadoBarraPreferencias(false);
    estadoPainel.configuracoes = { ...estadoPainel.configuracoes, ...dados };
    atualizarInterfaceStatus(estadoPainel.configuracoes);
    await carregarStatus(true);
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

  if (rotuloResumoFatias) {
    const fatiamentoLigado = dados.chunk_backup_enabled !== false;
    const seg = dados.chunk_seconds || 60;
    const ov = dados.chunk_overlap_seconds ?? 1;
    const tent = dados.provider_max_retries || 3;
    rotuloResumoFatias.textContent = fatiamentoLigado
      ? `Fatias de ${formatarDuracaoFatiaLegivel(seg)} (±${ov}s overlap) · ${tent} tentativas por motor`
      : `Fatiamento desligado (áudio único) · ${tent} tentativas por motor`;
  }

  const motorEfetivo = dados.daemon_state?.provedor_ativo_efetivo || dados.active_provider || "groq";
  const motorMostrar = motorEfetivo !== "none" ? motorEfetivo : (dados.active_provider || "groq");
  if (metricaProvedor) {
    metricaProvedor.textContent = formatarNomeProvedor(motorMostrar);
  }
  if (metricaProvedorSub) {
    const baseMotor = String(motorMostrar).split(":")[0];
    if (baseMotor === "whisper_local") {
      metricaProvedorSub.textContent = `Local: ${dados.local_whisper_model || "auto"}`;
    } else if (baseMotor === "apple_speech") {
      metricaProvedorSub.textContent = "Offline nativo macOS";
    } else if (baseMotor === "sensevoice") {
      metricaProvedorSub.textContent = "SenseVoice local";
    } else {
      metricaProvedorSub.textContent = dados.groq_stt_model || "whisper-large-v3-turbo";
    }
  }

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
  const fatiamentoAtivo = dados.chunk_backup_enabled !== false;
  const transcAtiva = fatiamentoAtivo && dados.progressive_transcription_enabled !== false;
  const insercAtiva = fatiamentoAtivo && dados.progressive_insertion_enabled !== false;
  if (alternadorStreamingRapido) {
    alternadorStreamingRapido.checked = fatiamentoAtivo && transcAtiva && insercAtiva;
    alternadorStreamingRapido.indeterminate = fatiamentoAtivo && transcAtiva && !insercAtiva;
    if (textoStatusStreaming) {
      textoStatusStreaming.textContent =
        fatiamentoAtivo && transcAtiva && insercAtiva
          ? "Ativado (ao vivo)"
          : fatiamentoAtivo && transcAtiva
            ? "Parcial (só transcrição)"
            : "Desativado";
      textoStatusStreaming.classList.toggle("active", fatiamentoAtivo && transcAtiva);
    }
  }
  if (focado !== sliderTamanhoFatia) {
    sincronizarSliderTamanhoFatia(fatiamentoAtivo, dados.chunk_seconds ?? 60);
  }
  if (dados.insertion_animation_style && dados.insertion_animation_style !== estiloAnimacaoInsercaoAtivo) {
    estiloAnimacaoInsercaoAtivo = dados.insertion_animation_style;
    renderizarGaleriaAnimacoesInsercao();
  }
  if (seletorIntensidadeAnimacao && focado !== seletorIntensidadeAnimacao && dados.insertion_animation_intensity) {
    seletorIntensidadeAnimacao.value = dados.insertion_animation_intensity;
  }
  if (rapidoFormatoRecuperacao && focado !== rapidoFormatoRecuperacao) rapidoFormatoRecuperacao.value = dados.recovery_notification_format || "toast";
  if (rapidoModoToastsFatias && focado !== rapidoModoToastsFatias) rapidoModoToastsFatias.value = dados.chunk_toasts_mode || "individual";
  if (rapidoTemaProgressoToast && focado !== rapidoTemaProgressoToast) rapidoTemaProgressoToast.value = dados.toast_progress_color_theme || "semaforo";
  if (!formularioByokSujo && byokLocalEmergencia) {
    byokLocalEmergencia.checked = dados.local_emergency_only !== false;
  }

  if (!formularioAjustesSujo) {
    if (campoGramatica) campoGramatica.checked = Boolean(dados.grammar_correction);
    if (campoAdicionarCursor) campoAdicionarCursor.checked = Boolean(dados.append_at_cursor);
    if (campoCacaCampo) campoCacaCampo.checked = dados.auto_hunt_input !== false;
    if (campoCliqueFoco) campoCliqueFoco.checked = dados.click_to_focus_input !== false;
    if (campoModalSemFoco) campoModalSemFoco.checked = Boolean(dados.no_focus_modal_alert);
    if (campoToastsNativos) campoToastsNativos.checked = dados.native_toasts_enabled !== false;
    if (campoBackupFatias) campoBackupFatias.checked = dados.chunk_backup_enabled !== false;
    if (campoCortePausa) campoCortePausa.checked = dados.smart_pause_split_enabled !== false;
    if (campoTranscricaoProgressiva) campoTranscricaoProgressiva.checked = transcAtiva;
    if (campoInsercaoProgressiva) campoInsercaoProgressiva.checked = insercAtiva;
    if (campoReescritaProgressiva) campoReescritaProgressiva.checked = dados.progressive_rewrite_enabled !== false;
    if (campoBarraProgressoToast) campoBarraProgressoToast.checked = dados.toast_progress_bar_enabled !== false;
    if (campoAutoinicio) campoAutoinicio.checked = typeof dados.autostart_installed === "boolean" ? dados.autostart_installed : dados.auto_start_login !== false;

    if (campoMetodoInsercao && focado !== campoMetodoInsercao) campoMetodoInsercao.value = dados.insertion_method || "clipboard_paste";
    if (campoModeloWhisperLocal && focado !== campoModeloWhisperLocal) campoModeloWhisperLocal.value = dados.local_whisper_model || "auto";
    if (campoInicioFatias && focado !== campoInicioFatias) campoInicioFatias.value = dados.chunk_start_seconds ?? 60;
    if (campoDuracaoFatia && focado !== campoDuracaoFatia) campoDuracaoFatia.value = dados.chunk_seconds ?? 60;
    if (campoSobreposicao && focado !== campoSobreposicao) campoSobreposicao.value = dados.chunk_overlap_seconds ?? 1;
    if (campoJanelaPausa && focado !== campoJanelaPausa) campoJanelaPausa.value = dados.smart_pause_search_window_seconds ?? 6;
    if (campoMaxTentativas && focado !== campoMaxTentativas) campoMaxTentativas.value = dados.provider_max_retries ?? 3;
    if (campoParadaSilencio && focado !== campoParadaSilencio) campoParadaSilencio.value = dados.silence_auto_stop_seconds ?? 120;
    if (campoBolhaSegundos && focado !== campoBolhaSegundos) campoBolhaSegundos.value = dados.recovery_bubble_seconds ?? 30;
    if (campoBolhaLongaSegundos && focado !== campoBolhaLongaSegundos) campoBolhaLongaSegundos.value = dados.recovery_bubble_long_seconds ?? 60;
    if (campoLimiarLongaSegundos && focado !== campoLimiarLongaSegundos) campoLimiarLongaSegundos.value = dados.recovery_long_threshold_seconds ?? 300;
    if (campoAntiAlucinacao) campoAntiAlucinacao.checked = dados.anti_hallucination_enabled !== false;
    if (campoAutoReiniciar && focado !== campoAutoReiniciar) campoAutoReiniciar.value = dados.auto_restart_error_threshold ?? 3;
    if (campoFormatoRecuperacao && focado !== campoFormatoRecuperacao) campoFormatoRecuperacao.value = dados.recovery_notification_format || "toast";
    if (campoModoRecuperacao && focado !== campoModoRecuperacao) campoModoRecuperacao.value = dados.recovery_bubble_mode || "sempre";
    if (campoAcaoCliqueRecuperacao && focado !== campoAcaoCliqueRecuperacao) campoAcaoCliqueRecuperacao.value = dados.recovery_bubble_click_action || "copiar";
    if (campoModoToastsFatias && focado !== campoModoToastsFatias) campoModoToastsFatias.value = dados.chunk_toasts_mode || "individual";
    if (campoTemaProgressoToast && focado !== campoTemaProgressoToast) campoTemaProgressoToast.value = dados.toast_progress_color_theme || "semaforo";
    if (campoMaxToastsVisiveis && focado !== campoMaxToastsVisiveis) campoMaxToastsVisiveis.value = dados.max_visible_toasts ?? 5;
    if (campoRetencaoAudios && focado !== campoRetencaoAudios) campoRetencaoAudios.value = dados.audio_retention_days ?? 0;
    if (campoAtalho && focado !== campoAtalho) campoAtalho.value = dados.hotkey || "Alt";
    if (campoIdioma && focado !== campoIdioma) campoIdioma.value = dados.language || "pt";
    if (campoModeloStt && focado !== campoModeloStt) campoModeloStt.value = dados.groq_stt_model || "whisper-large-v3-turbo";
    if (campoModeloLlm && focado !== campoModeloLlm) campoModeloLlm.value = dados.groq_llm_model || "qwen/qwen3.8-27b";
    atualizarRotuloBotaoLimpeza();
  }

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
      <div class="item-resumo-motor"><strong>Ordem da cascata</strong><span>${escaparHtml(cadeia)}</span></div>
      <div class="item-resumo-motor"><strong>Groq Cloud</strong><span>${escaparHtml(status.groq?.detalhe || "")}</span></div>
      <div class="item-resumo-motor"><strong>Apple Speech Nativo</strong><span>${escaparHtml(status.apple_speech?.detalhe || "")}</span></div>
      <div class="item-resumo-motor"><strong>whisper.cpp Local</strong><span>${escaparHtml(status.whisper_local?.detalhe || "")}</span></div>
      <div class="item-resumo-motor"><strong>Último motor concluído</strong><span>${escaparHtml(formatarNomeProvedor(status.ultimo_provedor || "none"))}</span></div>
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
    const elementoEtapa = document.getElementById(`etapa-${chave}`);
    if (!elementoEtapa) return;
    const info = etapas[chave] || {};
    const ehAlerta = !info.ok && chave === "permissoes_macos" && info.microfone_ok !== false;
    elementoEtapa.classList.remove("saude-ok", "saude-alerta", "saude-falha");
    elementoEtapa.classList.add(info.ok ? "saude-ok" : (ehAlerta ? "saude-alerta" : "saude-falha"));
    const selo = elementoEtapa.querySelector(".etapa-status-selo");
    if (selo) selo.textContent = info.ok ? "✓ OK" : (ehAlerta ? "⚠ Atenção" : "✕ Falha");
    const p = elementoEtapa.querySelector(".etapa-detalhe");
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
    const inicioX = cx + capH * 0.85;
    for (let i = 0; i < n; i += 1) {
      const onda = 0.5 + 0.5 * Math.sin(tempo * 7.2 - i * 0.7);
      const alt = Math.max(4, capH * 0.18 + capH * 0.52 * Math.max(0.25, nivel) * onda);
      ctx.fillStyle = `rgba(255,255,255,${(0.65 + 0.35 * onda).toFixed(3)})`;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(inicioX + i * (lar + esp), centroY - alt / 2, lar, alt, lar / 2);
      else ctx.rect(inicioX + i * (lar + esp), centroY - alt / 2, lar, alt);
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

  const miniPrevias = Array.from(document.querySelectorAll(".preview-onda-canvas"));
  const painelEstudio = document.getElementById("tab-studio");
  const painelPreferencias = document.getElementById("tab-settings");
  const consultaMovimentoReduzido = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  let idQuadroAtivo = 0;

  const desenhar = (tempoMs) => {
    idQuadroAtivo = 0;
    const movimentoReduzido = Boolean(consultaMovimentoReduzido?.matches);
    const estudioVisivel = Boolean(painelEstudio && !painelEstudio.hidden);
    const preferenciasVisivel = Boolean(painelPreferencias && !painelPreferencias.hidden);
    if (document.hidden || (!estudioVisivel && !preferenciasVisivel)) {
      return;
    }

    const tempo = movimentoReduzido ? 0.5 : tempoMs * 0.001;
    if (estudioVisivel) {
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
    }

    if (preferenciasVisivel && miniPrevias.length > 0) {
      const nivelDemonstracao = movimentoReduzido ? 0.55 : (0.52 + 0.38 * (0.5 + 0.5 * Math.sin(tempo * 2.6)));
      const bandasDemonstracao = new Array(13).fill(0).map((_, i) =>
        Math.max(0.12, Math.min(1, nivelDemonstracao * (0.55 + 0.45 * Math.sin(tempo * 3.8 - i * 0.55))))
      );
      miniPrevias.forEach((canvasMini) => {
        const ctxMini = canvasMini.getContext("2d");
        if (ctxMini) {
          desenharEstiloOnda(ctxMini, canvasMini.width, canvasMini.height, tempo, canvasMini.dataset.estilo || "ondas_fluida", nivelDemonstracao, bandasDemonstracao);
        }
      });
    }

    // Com prefers-reduced-motion em repouso, desenha um único frame estático e pausa rAF (0% CPU)
    if (movimentoReduzido && modoVisualCanvas === "idle" && !estadoPainel.gravandoNoNavegador) {
      return;
    }
    idQuadroAtivo = requestAnimationFrame(desenhar);
  };

  const agendarQuadro = () => {
    const estudioVisivel = Boolean(painelEstudio && !painelEstudio.hidden);
    const preferenciasVisivel = Boolean(painelPreferencias && !painelPreferencias.hidden);
    if (!idQuadroAtivo && !document.hidden && (estudioVisivel || preferenciasVisivel)) {
      idQuadroAtivo = requestAnimationFrame(desenhar);
    }
  };
  reativarMotorOndas = agendarQuadro;
  document.addEventListener("visibilitychange", agendarQuadro);
  consultaMovimentoReduzido?.addEventListener?.("change", agendarQuadro);
  agendarQuadro();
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
    return escaparHtml(String(iso));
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

function corSemaforoCss(progresso, tema) {
  if (tema === "neutro") return "rgba(226, 232, 240, 0.9)";
  if (progresso < 0.3) return "var(--verde)";
  if (progresso < 0.7) return "var(--ambar)";
  return "var(--vermelho)";
}

function anunciarMensagemAcessivel(mensagem, altaPrioridade = false) {
  if (typeof document.ariaNotify === "function") {
    try {
      document.ariaNotify(mensagem, altaPrioridade ? { priority: "high" } : undefined);
      return;
    } catch {
      // Fallback para regiões live separadas abaixo
    }
  }
  const alvo = altaPrioridade ? (anunciadorAlertaAcessivel || anunciadorAcessivel) : anunciadorAcessivel;
  if (alvo) {
    alvo.textContent = "";
    requestAnimationFrame(() => {
      alvo.textContent = mensagem;
    });
  }
}

function exibirNotificacao(mensagem, tipo = "info", duracaoMs = 3800) {
  if (!conteinerNotificacoes) return;
  const iconeMapa = { sucesso: "✓", alerta: "⚠", erro: "✕", info: "●" };
  const barraAtiva = estadoPainel.configuracoes.toast_progress_bar_enabled !== false;
  const temaCor = estadoPainel.configuracoes.toast_progress_color_theme || "semaforo";
  const maxVisiveis = Math.max(1, Math.min(8, Number(estadoPainel.configuracoes.max_visible_toasts) || 5));
  const movimentoReduzido = Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);

  const elemento = document.createElement("div");
  elemento.className = `toast ${tipo}${movimentoReduzido ? "" : " entrando"}${barraAtiva ? "" : " sem-progresso"}`;

  const conteudo = document.createElement("div");
  conteudo.className = "toast-conteudo";

  const icone = document.createElement("span");
  icone.className = "toast-icone";
  icone.setAttribute("aria-hidden", "true");
  icone.textContent = iconeMapa[tipo] || "●";

  const texto = document.createElement("span");
  texto.className = "toast-texto";
  texto.textContent = String(mensagem || "");

  conteudo.appendChild(icone);
  conteudo.appendChild(texto);

  const botaoFechar = document.createElement("button");
  botaoFechar.type = "button";
  botaoFechar.className = "toast-fechar";
  botaoFechar.setAttribute("aria-label", "Fechar notificação");
  botaoFechar.textContent = "✕";

  elemento.appendChild(conteudo);
  elemento.appendChild(botaoFechar);
  conteinerNotificacoes.prepend(elemento);

  // Respeita limite máximo de toasts empilhados no prédio
  while (conteinerNotificacoes.children.length > maxVisiveis) {
    conteinerNotificacoes.lastElementChild?.remove();
  }

  const suportaPopover = Object.hasOwn(HTMLElement.prototype, "popover");
  if (suportaPopover && typeof conteinerNotificacoes.showPopover === "function") {
    try {
      if (!conteinerNotificacoes.matches(":popover-open")) {
        conteinerNotificacoes.showPopover();
      }
      conteinerNotificacoes.classList.remove("popover-fallback");
    } catch {
      conteinerNotificacoes.classList.add("popover-fallback");
    }
  } else {
    conteinerNotificacoes.classList.add("popover-fallback");
  }

  anunciarMensagemAcessivel(String(mensagem || ""), tipo === "erro");

  if (!movimentoReduzido) {
    requestAnimationFrame(() => elemento.classList.remove("entrando"));
  }

  const focoAntesToast = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  let encerrado = false;
  let pausado = false;
  let decorrido = 0;
  let ultimoTick = performance.now();

  const fechar = (devolverFoco = false) => {
    if (encerrado) return;
    encerrado = true;
    const estavaFocado = elemento.contains(document.activeElement);
    elemento.classList.add("saindo");
    const animacoesAtivas = typeof elemento.getAnimations === "function" ? elemento.getAnimations() : [];
    const atrasoSaida = (movimentoReduzido && animacoesAtivas.length === 0) ? 0 : 270;
    setTimeout(() => {
      const proximo =
        elemento.nextElementSibling?.querySelector?.(".toast-fechar")
        || elemento.previousElementSibling?.querySelector?.(".toast-fechar");
      elemento.remove();
      if (conteinerNotificacoes.children.length === 0) {
        conteinerNotificacoes.classList.remove("popover-fallback");
        if (suportaPopover && typeof conteinerNotificacoes.hidePopover === "function") {
          try {
            if (conteinerNotificacoes.matches(":popover-open")) {
              conteinerNotificacoes.hidePopover();
            }
          } catch {
            // Ignora se já fechado
          }
        }
      }
      if (devolverFoco && estavaFocado) {
        if (proximo) proximo.focus();
        else if (focoAntesToast && focoAntesToast.isConnected) focoAntesToast.focus();
      }
    }, atrasoSaida);
  };

  botaoFechar.addEventListener("click", () => fechar(true));
  elemento.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") fechar(true);
  });
  elemento.addEventListener("mouseenter", () => { pausado = true; });
  elemento.addEventListener("mouseleave", () => { pausado = false; ultimoTick = performance.now(); });
  elemento.addEventListener("focusin", () => { pausado = true; });
  elemento.addEventListener("focusout", () => { pausado = false; ultimoTick = performance.now(); });

  const animarBarra = (agora) => {
    if (encerrado) return;
    if (!pausado) {
      decorrido += Math.max(0, agora - ultimoTick);
    }
    ultimoTick = agora;
    const p = Math.min(1, decorrido / duracaoMs);
    if (barraAtiva) {
      elemento.style.setProperty("--toast-progresso", `${(p * 100).toFixed(1)}%`);
      elemento.style.setProperty("--toast-cor-barra", corSemaforoCss(p, temaCor));
    }
    if (p >= 1) {
      fechar(false);
      return;
    }
    requestAnimationFrame(animarBarra);
  };
  requestAnimationFrame(animarBarra);
}
