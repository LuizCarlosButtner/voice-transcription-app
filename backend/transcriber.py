"""Orquestrador de provedores de transcrição com cascata de 3 tentativas, cooldown e overlap ±1s."""

import json
import re
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Optional

from config import obter_chave_groq, obter_configuracoes
from providers.apple_speech import (
    ProvedorAppleSpeech,
    obter_status_reconhecimento_fala_macos,
    suporta_reconhecimento_offline_macos,
)
from providers.base import ProvedorBaseSTT
from providers.groq import ProvedorGroqSTT
from providers.sensevoice import ProvedorSenseVoice
from providers.whisper_local import (
    ProvedorWhisperLocal,
    listar_modelos_locais_disponiveis,
    localizar_binario_whisper,
)
from roteador_chaves_groq import roteador_chaves_groq

DURACAO_MAXIMA_UNICA_SEGUNDOS = 65.0
DURACAO_SEGMENTO_SEGUNDOS = 60
SOBREPOSICAO_PADRAO_SEGUNDOS = 1.0
TAMANHO_MAXIMO_UNICO_BYTES = 10 * 1024 * 1024

_PADRAO_MARCADORES_SOM_WHISPER = re.compile(
    r"(?:\[\s*(?:m[uú]sica(?:\s+de\s+fundo)?|som\s+de[^\]]*|aplausos?|risos?|sil[eê]ncio|ru[ií]do[^\]]*|music|applause|laughter|blank_audio)\s*\]"
    r"|\(\s*(?:m[uú]sica(?:\s+de\s+fundo)?|som\s+de[^\)]*|aplausos?|risos?|sil[eê]ncio|music|applause)\s*\)"
    r"|\*\s*(?:m[uú]sica|aplausos?|risos?|sil[eê]ncio)\s*\*|[♪♫]+)",
    re.IGNORECASE,
)

_FRASES_ALUCINACAO_EXATAS = {
    "obrigado por assistir",
    "obrigada por assistir",
    "obrigado por nos assistir",
    "muito obrigado por assistir",
    "obrigado por ouvir",
    "inscreva se no canal",
    "inscreva se",
    "curta e compartilhe",
    "deixe seu like",
    "ate o proximo video",
    "legendas pela comunidade amara org",
    "legendas por amara org",
    "amara org",
    "subtitles by the amara org community",
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "music",
    "musica",
    "musica de fundo",
    "som de fundo",
}

_FRASES_CURTAS_SUSPEITAS_SILENCIO = {
    "e ai",
    "oi",
    "ola",
    "alo",
    "tchau",
    "obrigado",
    "obrigada",
    "whats up",
    "you",
    "bye",
}


def _normalizar_frase_filtro(texto: str) -> str:
    """Normaliza frase inteira sem acentos, pontuação nem espaços extras para o filtro anti-alucinação."""
    decomposta = unicodedata.normalize("NFKD", texto or "")
    sem_acentos = "".join(c for c in decomposta if not unicodedata.combining(c))
    apenas_palavras = re.sub(r"[^a-zA-Z0-9\s]+", " ", sem_acentos)
    return re.sub(r"\s+", " ", apenas_palavras).strip().lower()


def filtrar_alucinacao_whisper(
    texto: str,
    no_speech_prob: float = 0.0,
    duracao_ms: int = 0,
    rms_vocal_max: float = 0.0,
) -> tuple[str, bool]:
    """
    Camada 3 anti-alucinação pós-STT:
    - Remove marcadores de som ambiente (`[MÚSICA DE FUNDO]`, `[Som de ...]`, `♪`);
    - Descarta frases fantasma clássicas de treinamento do Whisper ("Obrigado por assistir", "Amara.org");
    - Descarta interjeições curtas alucinadas em silêncio ("E aí") quando `no_speech_prob` é alta
      ou o áudio é curto com baixa energia vocal.

    Retorna `(texto_limpo, foi_descartado_como_alucinacao)`.
    """
    original = (texto or "").strip()
    if not original:
        return "", False

    limpo = _PADRAO_MARCADORES_SOM_WHISPER.sub(" ", original)
    limpo = re.sub(r"\s+", " ", limpo).strip(" \t\r\n-–—.,;:!?")
    if not limpo:
        return "", True

    normalizado = _normalizar_frase_filtro(limpo)
    if not normalizado or normalizado in _FRASES_ALUCINACAO_EXATAS:
        return "", True

    if normalizado in _FRASES_CURTAS_SUSPEITAS_SILENCIO:
        sinal_fraco = rms_vocal_max > 0.0 and rms_vocal_max < 220.0
        audio_curto_suspeito = duracao_ms > 0 and duracao_ms <= 2000 and (sinal_fraco or no_speech_prob >= 0.30)
        if no_speech_prob >= 0.45 or sinal_fraco or audio_curto_suspeito:
            return "", True

    # Preserva pontuação original caso nada tenha sido removido por regex de som ambiente
    if _PADRAO_MARCADORES_SOM_WHISPER.search(original):
        return re.sub(r"\s+", " ", _PADRAO_MARCADORES_SOM_WHISPER.sub(" ", original)).strip(), False
    return original, False


def _normalizar_token_comparacao(palavra: str) -> str:
    """Remove acentos, pontuação lateral e caixa para comparar palavras na zona de overlap."""
    decomposta = unicodedata.normalize("NFKD", palavra or "")
    sem_acentos = "".join(c for c in decomposta if not unicodedata.combining(c))
    apenas_alfa = re.sub(r"[^a-zA-Z0-9]+", "", sem_acentos)
    return apenas_alfa.lower()


def extrair_delta_sobreposto(texto_anterior: str, novo_trecho: str) -> tuple[str, str]:
    """
    Une dois trechos transcritos com janela de sobreposição (±1s) e retorna
    `(texto_acumulado_mesclado, delta_inedito_para_inserir)`, garantindo zero
    repetição de palavras ao inserir fatias progressivamente no cursor.
    """
    anterior = (texto_anterior or "").strip()
    novo = (novo_trecho or "").strip()
    if not anterior:
        return novo, novo
    if not novo:
        return anterior, ""

    palavras_ant = anterior.split()
    palavras_nov = novo.split()
    # Ignora tokens de pontuação isolada (ex.: "...") na comparação mantendo o índice original
    pares_ant = [(idx, _normalizar_token_comparacao(p)) for idx, p in enumerate(palavras_ant)]
    pares_nov = [(idx, _normalizar_token_comparacao(p)) for idx, p in enumerate(palavras_nov)]
    norm_ant = [tok for _idx, tok in pares_ant if tok]
    pares_nov_validos = [(idx, tok) for idx, tok in pares_nov if tok]
    norm_nov = [tok for _idx, tok in pares_nov_validos]

    limite_janela = min(14, len(norm_ant), len(norm_nov))
    melhor_sobreposicao = 0

    for tamanho in range(limite_janela, 1, -1):
        sufixo = norm_ant[-tamanho:]
        prefixo = norm_nov[:tamanho]
        if not any(sufixo) or not any(prefixo):
            continue
        divergencias = sum(1 for a, b in zip(sufixo, prefixo) if a != b)
        # Com tolerância 1 (ex.: "trinta" vs "30"), exige âncora exata na última palavra
        # para jamais apagar substantivos inéditos na fronteira ("casa" vs "praia").
        tolerancia = 1 if (tamanho >= 4 and sufixo[-1] == prefixo[-1]) else 0
        if divergencias <= tolerancia:
            melhor_sobreposicao = tamanho
            break

    # Caso especial: 1 única palavra longa idêntica exatamente na fronteira
    if melhor_sobreposicao == 0 and norm_ant and norm_nov:
        ultima_ant = norm_ant[-1]
        primeira_nov = norm_nov[0]
        if len(ultima_ant) >= 5 and ultima_ant == primeira_nov:
            melhor_sobreposicao = 1

    if melhor_sobreposicao > 0:
        indice_corte_original = pares_nov_validos[melhor_sobreposicao - 1][0] + 1
        restante_nov = palavras_nov[indice_corte_original:]
        if not restante_nov:
            return anterior, ""
        delta = " ".join(restante_nov).strip()
        return f"{anterior} {delta}".strip(), delta

    return f"{anterior} {novo}".strip(), novo


def mesclar_trechos_sobrepostos(texto_anterior: str, novo_trecho: str) -> str:
    """
    Une dois trechos transcritos com janela de sobreposição (±1s), removendo a repetição
    no início de `novo_trecho` enquanto preserva a pontuação natural original.
    """
    mesclado, _delta = extrair_delta_sobreposto(texto_anterior, novo_trecho)
    return mesclado


class GerenciadorTranscricao:
    """Gerencia os provedores STT registrados, cooldown de cota e cadeia resiliente de contingência."""

    def __init__(self) -> None:
        self._provedores: dict[str, ProvedorBaseSTT] = {
            "groq": ProvedorGroqSTT(),
            "apple_speech": ProvedorAppleSpeech(),
            "whisper_local": ProvedorWhisperLocal(),
            "sensevoice": ProvedorSenseVoice(),
        }
        self._cooldown_provedores: dict[str, float] = {}
        self._ultimo_provedor_utilizado: str = "none"

    @property
    def provedor_groq(self) -> Optional[ProvedorBaseSTT]:
        """Expõe o provedor Groq STT registrado para gerenciamento do pool HTTP keep-alive."""
        return self._provedores.get("groq")

    @provedor_groq.setter
    def provedor_groq(self, valor: ProvedorBaseSTT) -> None:
        self._provedores["groq"] = valor

    def obter_provedor(self, nome: str) -> Optional[ProvedorBaseSTT]:
        """Retorna a instância do provedor pelo nome, se existir."""
        return self._provedores.get(nome)

    def registrar_cooldown(self, nome_provedor: str, segundos: float = 180.0) -> None:
        """Ativa cooldown temporário para evitar perder tempo em provedor sem cota."""
        if not nome_provedor:
            return
        self._cooldown_provedores[nome_provedor] = time.monotonic() + max(5.0, float(segundos))

    def _roteador_groq_ativo(self):
        """Retorna o roteador BYOK associado ao provedor Groq ativo (explícito ou global)."""
        prov = self._provedores.get("groq")
        if isinstance(prov, ProvedorGroqSTT) and prov._chave_explicita is None:
            return prov._obter_roteador()
        return None

    def provedor_em_cooldown(self, nome_provedor: str) -> bool:
        """Indica se o provedor está em período de pausa; no Groq respeita estritamente o escopo `stt`."""
        if nome_provedor == "groq":
            roteador_ativo = self._roteador_groq_ativo()
            if roteador_ativo is not None and roteador_ativo.possui_chave_disponivel(escopo="stt"):
                self._cooldown_provedores.pop("groq", None)
                return False
        ate = self._cooldown_provedores.get(nome_provedor, 0.0)
        if ate <= 0.0:
            return False
        if time.monotonic() >= ate:
            self._cooldown_provedores.pop(nome_provedor, None)
            return False
        return True

    def segundos_cooldown_restantes(self, nome_provedor: str) -> int:
        """Retorna quantos segundos restam no cooldown de um provedor (0 se liberado no escopo `stt`)."""
        if nome_provedor == "groq":
            roteador_ativo = self._roteador_groq_ativo()
            if roteador_ativo is not None and roteador_ativo.possui_chave_disponivel(escopo="stt"):
                self._cooldown_provedores.pop("groq", None)
                return 0
        ate = self._cooldown_provedores.get(nome_provedor, 0.0)
        restante = ate - time.monotonic()
        if restante <= 0.0:
            self._cooldown_provedores.pop(nome_provedor, None)
            return 0
        return int(round(restante))

    def limpar_cooldown(
        self,
        nome_provedor: Optional[str] = None,
        limpar_molho_byok: bool = True,
    ) -> None:
        """Limpa o cooldown em memória e, opcionalmente, libera o molho do roteador BYOK Groq."""
        if nome_provedor is None:
            self._cooldown_provedores.clear()
            if limpar_molho_byok:
                roteador_chaves_groq.liberar_molho(None)
        else:
            self._cooldown_provedores.pop(nome_provedor, None)
            if nome_provedor == "groq" and limpar_molho_byok:
                roteador_chaves_groq.liberar_molho(None)

    def obter_ultimo_provedor_utilizado(self) -> str:
        """Retorna o identificador do último provedor que concluiu uma transcrição."""
        return self._ultimo_provedor_utilizado

    def obter_status_provedores(self) -> dict[str, Any]:
        """Retorna diagnóstico detalhado em tempo real dos motores STT e do roteador BYOK Groq."""
        configuracoes = obter_configuracoes()
        resumo_byok = roteador_chaves_groq.obter_resumo(escopo="stt")
        resumo_llm = resumo_byok.get("resumo_llm") or {}
        chaves_disponiveis = int(resumo_byok.get("chaves_disponiveis", 0))
        chaves_ativas = int(resumo_byok.get("chaves_ativas", 0))
        chaves_no_escopo = int(resumo_byok.get("chaves_no_escopo", chaves_ativas))
        chaves_em_molho = int(resumo_byok.get("chaves_em_molho", 0))
        chaves_permanentes = int(resumo_byok.get("chaves_quarentena_permanente", 0))
        menor_molho = int(resumo_byok.get("menor_molho_segundos", 0))
        chave_groq_ok = chaves_no_escopo > 0 or bool(obter_chave_groq())
        groq_em_cooldown = self.provedor_em_cooldown("groq") or (
            chaves_no_escopo > 0 and chaves_disponiveis == 0
        )
        cooldown_groq_seg = max(self.segundos_cooldown_restantes("groq"), menor_molho)

        if groq_em_cooldown:
            if chaves_permanentes >= chaves_no_escopo and chaves_no_escopo > 0:
                detalhe_groq = f"Todas as {chaves_no_escopo} chave(s) em quarentena permanente (STT)"
            else:
                detalhe_groq = f"Todas as {chaves_no_escopo} chave(s) ativas de molho no STT ({cooldown_groq_seg}s)"
        elif chaves_no_escopo > 1:
            detalhe_groq = (
                f"BYOK STT: {chaves_disponiveis}/{chaves_no_escopo} pronta(s)"
                + (f" · {chaves_em_molho} molho" if chaves_em_molho > 0 else "")
                + f" | LLM: {int(resumo_llm.get('chaves_disponiveis', 0))}/{chaves_no_escopo}"
            )
        elif chave_groq_ok:
            modo_txt = "Conta Única" if resumo_byok.get("modo_roteamento") == "unica" else "Groq"
            detalhe_groq = f"{modo_txt}: 1 chave pronta (STT)"
        else:
            detalhe_groq = "Nenhuma GROQ_API_KEY ativa"

        status_fala_macos = obter_status_reconhecimento_fala_macos()
        suporta_offline_macos = suporta_reconhecimento_offline_macos(configuracoes.idioma)
        apple_ok = status_fala_macos == "Authorized" and suporta_offline_macos

        binario_whisper = localizar_binario_whisper()
        modelos_locais = listar_modelos_locais_disponiveis(configuracoes.modelo_whisper_local)
        whisper_ok = binario_whisper is not None and len(modelos_locais) > 0

        sensevoice = self._provedores.get("sensevoice")
        sensevoice_ok = bool(
            sensevoice is not None
            and hasattr(sensevoice, "esta_disponivel")
            and sensevoice.esta_disponivel()
        )

        return {
            "ultimo_provedor": self._ultimo_provedor_utilizado,
            "tentativas_por_provedor": int(
                getattr(configuracoes, "tentativas_por_provedor", 3) or 3
            ),
            "groq_byok": resumo_byok,
            "groq": {
                "disponivel": chave_groq_ok and not groq_em_cooldown,
                "configurado": chave_groq_ok,
                "modelo": configuracoes.modelo_stt_groq,
                "modo_roteamento": resumo_byok.get("modo_roteamento"),
                "chaves_total": resumo_byok.get("total_chaves", 0),
                "chaves_ativas": chaves_ativas,
                "chaves_disponiveis": chaves_disponiveis,
                "chaves_em_molho": chaves_em_molho,
                "chaves_quarentena_permanente": chaves_permanentes,
                "llm_chaves_disponiveis": int(resumo_llm.get("chaves_disponiveis", 0)),
                "llm_chaves_em_molho": int(resumo_llm.get("chaves_em_molho", 0)),
                "em_cooldown": groq_em_cooldown,
                "cooldown_segundos": cooldown_groq_seg,
                "detalhe": detalhe_groq,
            },
            "apple_speech": {
                "disponivel": apple_ok,
                "status_permissao": status_fala_macos,
                "suporta_offline": suporta_offline_macos,
                "detalhe": (
                    "Pronto (offline nativo macOS)"
                    if apple_ok
                    else (
                        f"Suporte offline OK — permissão: {status_fala_macos}"
                        if suporta_offline_macos
                        else f"Indisponível ({status_fala_macos})"
                    )
                ),
            },
            "whisper_local": {
                "disponivel": whisper_ok,
                "binario": str(binario_whisper) if binario_whisper else None,
                "modelos": [nome for nome, _caminho in modelos_locais],
                "modelo_preferido": configuracoes.modelo_whisper_local,
                "detalhe": (
                    f"{len(modelos_locais)} modelo(s): {', '.join(n.removeprefix('ggml-').removesuffix('.bin') for n, _ in modelos_locais)}"
                    if whisper_ok
                    else "whisper-cli ou modelos GGML ausentes"
                ),
            },
            "sensevoice": {
                "disponivel": sensevoice_ok,
                "detalhe": "Instalado" if sensevoice_ok else "Não instalado (opcional)",
            },
            "cadeia_ativa": [p.nome for p in self.obter_cadeia_ativa()],
        }

    def obter_cadeia_ativa(self) -> list[ProvedorBaseSTT]:
        """Monta a sequência ordenada priorizando Groq BYOK e mantendo locais para emergência."""
        configuracoes = obter_configuracoes()
        nome_primario = configuracoes.provedor
        nome_contingencia = configuracoes.provedor_contingencia
        cadeia_configurada = list(
            getattr(configuracoes, "cadeia_provedores_contingencia", None)
            or ["apple_speech", "whisper_local", "sensevoice"]
        )
        local_apenas_emergencia = bool(
            getattr(configuracoes, "local_apenas_emergencia", True)
        )

        candidatos_brutos = (
            ["groq", nome_primario, nome_contingencia, *cadeia_configurada, "apple_speech", "whisper_local"]
            if local_apenas_emergencia and "groq" in self._provedores
            else [nome_primario, nome_contingencia, *cadeia_configurada, "apple_speech", "whisper_local"]
        )

        ordem_nomes: list[str] = []
        for candidato in candidatos_brutos:
            if candidato and candidato in self._provedores and candidato not in ordem_nomes:
                ordem_nomes.append(candidato)

        return [self._provedores[nome] for nome in ordem_nomes]

    def _provedor_esta_disponivel(self, provedor: ProvedorBaseSTT, idioma: str) -> bool:
        """Verifica disponibilidade de provedor local antes de gastar tentativas."""
        if not hasattr(provedor, "esta_disponivel"):
            return True
        try:
            return bool(provedor.esta_disponivel(idioma=idioma))
        except TypeError:
            try:
                return bool(provedor.esta_disponivel())
            except Exception:
                return False
        except Exception:
            return False

    async def _invocar_provedor(
        self,
        provedor: ProvedorBaseSTT,
        caminho_audio: Path,
        idioma_alvo: str,
        contexto_anterior: Optional[str] = None,
    ) -> dict[str, Any]:
        """Executa uma chamada única ao provedor respeitando parâmetros suportados."""
        if isinstance(provedor, ProvedorGroqSTT):
            try:
                return await provedor.transcrever(
                    Path(caminho_audio),
                    idioma=idioma_alvo,
                    contexto_anterior=contexto_anterior,
                    max_tentativas=None,
                )
            except TypeError:
                try:
                    return await provedor.transcrever(
                        Path(caminho_audio),
                        idioma=idioma_alvo,
                        contexto_anterior=contexto_anterior,
                    )
                except TypeError:
                    return await provedor.transcrever(Path(caminho_audio), idioma=idioma_alvo)
        if isinstance(provedor, ProvedorWhisperLocal):
            try:
                return await provedor.transcrever(
                    Path(caminho_audio),
                    idioma=idioma_alvo,
                    contexto_anterior=contexto_anterior,
                )
            except TypeError:
                return await provedor.transcrever(Path(caminho_audio), idioma=idioma_alvo)
        return await provedor.transcrever(Path(caminho_audio), idioma=idioma_alvo)

    async def _transcrever_arquivo_unico(
        self,
        caminho_audio: Path,
        idioma_alvo: str,
        contexto_anterior: Optional[str] = None,
        ao_trocar_provedor: Optional[Callable[[str], None]] = None,
        rms_vocal_max: float = 0.0,
    ) -> dict[str, Any]:
        """
        Executa a cascata STT tentando cada nível elegível em até `tentativas_por_provedor` (3)
        vezes antes de rebaixar para o nível local seguinte.
        """
        configuracoes = obter_configuracoes()
        max_tentativas = max(
            1, int(getattr(configuracoes, "tentativas_por_provedor", 3) or 3)
        )

        cadeia_completa = self.obter_cadeia_ativa()
        cadeia_sem_cooldown = [
            p for p in cadeia_completa if not self.provedor_em_cooldown(p.nome)
        ]
        cadeia = cadeia_sem_cooldown if cadeia_sem_cooldown else cadeia_completa

        erros_acumulados: list[str] = []
        tempo_total_ms = 0

        for provedor in cadeia:
            if provedor.nome != "groq" and not self._provedor_esta_disponivel(provedor, idioma_alvo):
                erros_acumulados.append(f"{provedor.nome}: indisponível")
                continue

            if ao_trocar_provedor is not None:
                try:
                    ao_trocar_provedor(provedor.nome)
                except Exception:
                    pass

            ultimo_erro_provedor = f"Falha no provedor {provedor.nome}"
            eh_groq = isinstance(provedor, ProvedorGroqSTT)
            tentativas_este = max(2, max_tentativas) if eh_groq else max_tentativas
            for _tentativa in range(tentativas_este):
                resultado = await self._invocar_provedor(
                    provedor,
                    Path(caminho_audio),
                    idioma_alvo=idioma_alvo,
                    contexto_anterior=contexto_anterior,
                )
                tempo_total_ms += int(resultado.get("took_ms", 0) or 0)

                if resultado.get("ok"):
                    provedor_efetivo = str(resultado.get("provider") or provedor.nome)
                    self._ultimo_provedor_utilizado = provedor_efetivo
                    if bool(getattr(configuracoes, "filtro_silencio_alucinacao_ativo", True)):
                        texto_bruto_res = str(resultado.get("text") or "")
                        prob_sil = float(resultado.get("no_speech_prob_media") or 0.0)
                        texto_filtrado, foi_alucinacao = filtrar_alucinacao_whisper(
                            texto_bruto_res,
                            no_speech_prob=prob_sil,
                            rms_vocal_max=rms_vocal_max,
                        )
                        resultado["text"] = texto_filtrado
                        if foi_alucinacao or (
                            not texto_filtrado and int(resultado.get("segmentos_descartados") or 0) > 0
                        ):
                            resultado["alucinacao_filtrada"] = True
                    try:
                        from registrador_logs import registrar_evento

                        registrar_evento(
                            "transcriber",
                            "sucesso",
                            "Transcrição concluída pelo provedor",
                            provedor=provedor_efetivo,
                            chave=resultado.get("chave_apelido") or "",
                            arquivo=Path(caminho_audio).name,
                            took_ms=resultado.get("took_ms"),
                            alucinacao_filtrada=bool(resultado.get("alucinacao_filtrada")),
                        )
                    except Exception:
                        pass
                    return resultado

                ultimo_erro_provedor = str(
                    resultado.get("error") or f"Falha no provedor {provedor.nome}"
                )

                roteador_ativo = self._roteador_groq_ativo() if provedor.nome == "groq" else None
                groq_ainda_livre = bool(
                    provedor.nome == "groq"
                    and roteador_ativo is not None
                    and roteador_ativo.possui_chave_disponivel(escopo="stt")
                )

                if resultado.get("cota_esgotada"):
                    # Garante a invariante: só coloca Groq em cooldown se NENHUMA chave STT estiver livre
                    if groq_ainda_livre:
                        continue
                    cooldown = float(resultado.get("cooldown_segundos") or 180.0)
                    self.registrar_cooldown(provedor.nome, segundos=cooldown)
                    try:
                        from registrador_logs import registrar_evento

                        registrar_evento(
                            "transcriber",
                            "cooldown",
                            "Provedor entrou em cooldown por cota esgotada",
                            nivel="WARNING",
                            provedor=provedor.nome,
                            cooldown_s=int(cooldown),
                        )
                    except Exception:
                        pass
                    break

                if resultado.get("indisponivel") and not groq_ainda_livre:
                    break
                if eh_groq and not groq_ainda_livre:
                    break

            erros_acumulados.append(f"{provedor.nome}: {ultimo_erro_provedor}")

        mensagem_erro = (
            " | ".join(erros_acumulados)
            if erros_acumulados
            else "Todos os provedores de transcrição falharam"
        )
        return {
            "ok": False,
            "text": "",
            "provider": "none",
            "took_ms": tempo_total_ms,
            "error": mensagem_erro,
        }

    async def transcrever_fatia_unica(
        self,
        caminho_fatia: Path,
        idioma: Optional[str] = None,
        contexto_anterior: Optional[str] = None,
        ao_trocar_provedor: Optional[Callable[[str], None]] = None,
    ) -> dict[str, Any]:
        """Transcreve uma única fatia com contexto encadeado para o modo de streaming em tempo real."""
        configuracoes = obter_configuracoes()
        idioma_alvo = idioma or configuracoes.idioma or "pt"
        return await self._transcrever_arquivo_unico(
            Path(caminho_fatia),
            idioma_alvo=idioma_alvo,
            contexto_anterior=contexto_anterior,
            ao_trocar_provedor=ao_trocar_provedor,
        )

    async def transcrever_fatias(
        self,
        caminhos_fatias: list[Path],
        idioma: Optional[str] = None,
        ao_progredir: Optional[Callable[[int, int, str], None]] = None,
        ao_concluir_fatia: Optional[Callable[[int, int, dict[str, Any], str, str], None]] = None,
    ) -> dict[str, Any]:
        """
        Transcreve uma sequência ordenada de fatias encadeando contexto, removendo duplicações
        da zona de sobreposição (±1s) e preservando texto parcial se alguma fatia falhar.
        """
        configuracoes = obter_configuracoes()
        idioma_alvo = idioma or configuracoes.idioma or "pt"
        partes_validas = [
            Path(p) for p in caminhos_fatias if Path(p).exists() and Path(p).stat().st_size > 0
        ]
        if not partes_validas:
            return {
                "ok": False,
                "text": "",
                "provider": "none",
                "took_ms": 0,
                "error": "Nenhuma fatia de áudio válida encontrada para transcrição",
            }

        texto_acumulado = ""
        provedor_principal = "none"
        ultima_chave_apelido = ""
        provedores_usados: list[str] = []
        tempo_total_ms = 0
        contexto_atual: Optional[str] = None
        total_partes = len(partes_validas)
        fatias_alucinacao = 0

        for indice, caminho_fatia in enumerate(partes_validas):
            numero_parte = indice + 1

            def _notificar_provedor(nome_prov: str, num: int = numero_parte) -> None:
                if ao_progredir is not None:
                    ao_progredir(num, total_partes, nome_prov)

            if ao_progredir is not None:
                try:
                    ao_progredir(numero_parte, total_partes, "iniciando")
                except Exception:
                    pass

            resultado_fatia = await self._transcrever_arquivo_unico(
                caminho_fatia,
                idioma_alvo=idioma_alvo,
                contexto_anterior=contexto_atual,
                ao_trocar_provedor=_notificar_provedor,
            )
            tempo_total_ms += int(resultado_fatia.get("took_ms", 0) or 0)
            if not resultado_fatia.get("ok"):
                return {
                    "ok": False,
                    "text": texto_acumulado.strip(),
                    "text_parcial": texto_acumulado.strip(),
                    "provider": resultado_fatia.get("provider") or provedor_principal,
                    "providers_used": provedores_usados,
                    "took_ms": tempo_total_ms,
                    "error": f"Falha na fatia {numero_parte}/{total_partes}: {resultado_fatia.get('error')}",
                }

            provedor_fatia = str(resultado_fatia.get("provider") or provedor_principal)
            provedor_principal = provedor_fatia
            if resultado_fatia.get("chave_apelido"):
                ultima_chave_apelido = str(resultado_fatia["chave_apelido"])
            if provedor_fatia not in provedores_usados:
                provedores_usados.append(provedor_fatia)

            trecho = (resultado_fatia.get("text") or "").strip()
            if resultado_fatia.get("alucinacao_filtrada"):
                fatias_alucinacao += 1
            delta = ""
            if trecho:
                texto_acumulado, delta = extrair_delta_sobreposto(texto_acumulado, trecho)
                contexto_atual = texto_acumulado[-160:]

            if ao_concluir_fatia is not None:
                try:
                    ao_concluir_fatia(
                        numero_parte,
                        total_partes,
                        resultado_fatia,
                        texto_acumulado,
                        delta,
                    )
                except Exception:
                    pass

        texto_final_fatias = texto_acumulado.strip()
        return {
            "ok": True,
            "text": texto_final_fatias,
            "alucinacao_filtrada": bool(not texto_final_fatias and fatias_alucinacao > 0),
            "provider": provedor_principal,
            "chave_apelido": ultima_chave_apelido or None,
            "providers_used": provedores_usados,
            "took_ms": tempo_total_ms,
            "error": None,
        }

    def _dividir_audio_longo(self, caminho_audio: Path) -> list[Path]:
        """Divide um arquivo longo em segmentos de ~30s com sobreposição de ±1s."""
        import soundfile as sf

        configuracoes = obter_configuracoes()
        segundos_fatia = max(5, int(getattr(configuracoes, "duracao_fatia_segundos", DURACAO_SEGMENTO_SEGUNDOS) or DURACAO_SEGMENTO_SEGUNDOS))
        segundos_overlap = max(0.0, float(getattr(configuracoes, "sobreposicao_fatia_segundos", SOBREPOSICAO_PADRAO_SEGUNDOS) or 0.0))

        amostras, taxa = sf.read(str(caminho_audio), dtype="int16", always_2d=False)
        tamanho_bloco = int(segundos_fatia * taxa)
        tamanho_overlap = int(segundos_overlap * taxa)
        total_amostras = len(amostras)

        if total_amostras <= int(tamanho_bloco * 1.15):
            return []

        pasta_temp = Path(tempfile.mkdtemp(prefix="vt_seg_"))
        segmentos: list[Path] = []
        indice = 0
        inicio = 0
        while inicio < total_amostras:
            fim_logico = min(total_amostras, inicio + tamanho_bloco)
            inicio_efetivo = max(0, inicio - tamanho_overlap)
            fim_efetivo = min(total_amostras, fim_logico + tamanho_overlap)
            pedaco = amostras[inicio_efetivo:fim_efetivo]
            if len(pedaco) == 0:
                break
            arquivo_seg = pasta_temp / f"segmento_{indice}.ogg"
            sf.write(str(arquivo_seg), pedaco, int(taxa), format="OGG", subtype="VORBIS")
            segmentos.append(arquivo_seg)
            indice += 1
            if fim_logico >= total_amostras:
                break
            inicio = fim_logico

        return segmentos

    async def transcrever(
        self,
        caminho_audio: Path,
        idioma: Optional[str] = None,
        ao_progredir: Optional[Callable[[int, int, str], None]] = None,
    ) -> dict[str, Any]:
        """Percorre a cadeia ativa fatiando automaticamente áudios longos (> 35s ou > 10 MB)."""
        configuracoes = obter_configuracoes()
        idioma_alvo = idioma or configuracoes.idioma or "pt"
        caminho = Path(caminho_audio)

        precisa_fatiar = False
        fatiamento_ativo = bool(getattr(configuracoes, "backup_fatias_ativo", True))
        duracao_fatia_cfg = max(
            10.0, float(getattr(configuracoes, "duracao_fatia_segundos", DURACAO_SEGMENTO_SEGUNDOS) or DURACAO_SEGMENTO_SEGUNDOS)
        )
        limiar_fatiar = max(DURACAO_MAXIMA_UNICA_SEGUNDOS, duracao_fatia_cfg + 5.0)
        try:
            if caminho.exists() and caminho.stat().st_size > TAMANHO_MAXIMO_UNICO_BYTES:
                precisa_fatiar = True
            elif fatiamento_ativo and caminho.exists():
                import soundfile as sf

                info = sf.info(str(caminho))
                if float(info.duration or 0.0) > limiar_fatiar:
                    precisa_fatiar = True
        except Exception:
            precisa_fatiar = False

        if precisa_fatiar:
            segmentos: list[Path] = []
            try:
                segmentos = self._dividir_audio_longo(caminho)
            except Exception:
                segmentos = []
            if segmentos:
                try:
                    return await self.transcrever_fatias(
                        segmentos,
                        idioma=idioma_alvo,
                        ao_progredir=ao_progredir,
                    )
                finally:
                    pasta_pai = segmentos[0].parent
                    for seg in segmentos:
                        seg.unlink(missing_ok=True)
                    try:
                        pasta_pai.rmdir()
                    except Exception:
                        pass

        def _notificar_unico(nome_prov: str) -> None:
            if ao_progredir is not None:
                ao_progredir(1, 1, nome_prov)

        return await self._transcrever_arquivo_unico(
            caminho,
            idioma_alvo=idioma_alvo,
            ao_trocar_provedor=_notificar_unico,
        )

    async def transcrever_registro(
        self,
        registro: dict[str, Any],
        idioma: Optional[str] = None,
        ao_progredir: Optional[Callable[[int, int, str], None]] = None,
    ) -> dict[str, Any]:
        """
        Transcreve um registro do histórico priorizando fatias gravadas quando disponíveis,
        quando o arquivo principal está ausente/truncado ou excede o limite de fatia única.
        """
        caminho_audio = Path(registro.get("audio_path") or "")
        fatias_validas: list[Path] = []
        fatias_brutas = registro.get("chunk_files_json")
        if fatias_brutas:
            try:
                lista = json.loads(fatias_brutas) if isinstance(fatias_brutas, str) else fatias_brutas
                if isinstance(lista, list):
                    for item in lista:
                        if item:
                            p = Path(str(item))
                            if p.exists() and p.stat().st_size > 0:
                                fatias_validas.append(p)
            except Exception:
                fatias_validas = []

        if fatias_validas:
            tamanho_fatias = sum(f.stat().st_size for f in fatias_validas)
            tamanho_principal = (
                caminho_audio.stat().st_size
                if str(caminho_audio) and caminho_audio.exists()
                else 0
            )
            duracao_ms = int(registro.get("duration_ms") or 0)
            caminho_eh_uma_fatia = any(
                str(caminho_audio) == str(f) for f in fatias_validas
            )
            if (
                tamanho_principal == 0
                or caminho_eh_uma_fatia
                or len(fatias_validas) > 1
                or tamanho_principal < int(tamanho_fatias * 0.85)
                or duracao_ms > int(DURACAO_MAXIMA_UNICA_SEGUNDOS * 1000)
            ):
                return await self.transcrever_fatias(
                    fatias_validas,
                    idioma=idioma,
                    ao_progredir=ao_progredir,
                )

        try:
            return await self.transcrever(
                caminho_audio,
                idioma=idioma,
                ao_progredir=ao_progredir,
            )
        except TypeError:
            return await self.transcrever(caminho_audio, idioma=idioma)


transcritor = GerenciadorTranscricao()
