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

DURACAO_MAXIMA_UNICA_SEGUNDOS = 35.0
DURACAO_SEGMENTO_SEGUNDOS = 30
SOBREPOSICAO_PADRAO_SEGUNDOS = 1.0
TAMANHO_MAXIMO_UNICO_BYTES = 10 * 1024 * 1024


def _normalizar_token_comparacao(palavra: str) -> str:
    """Remove acentos, pontuação lateral e caixa para comparar palavras na zona de overlap."""
    decomposta = unicodedata.normalize("NFKD", palavra or "")
    sem_acentos = "".join(c for c in decomposta if not unicodedata.combining(c))
    apenas_alfa = re.sub(r"[^a-zA-Z0-9]+", "", sem_acentos)
    return apenas_alfa.lower()


def mesclar_trechos_sobrepostos(texto_anterior: str, novo_trecho: str) -> str:
    """
    Une dois trechos transcritos com janela de sobreposição (±1s), removendo a repetição
    no início de `novo_trecho` enquanto preserva a pontuação natural original.
    """
    anterior = (texto_anterior or "").strip()
    novo = (novo_trecho or "").strip()
    if not anterior:
        return novo
    if not novo:
        return anterior

    palavras_ant = anterior.split()
    palavras_nov = novo.split()
    norm_ant = [_normalizar_token_comparacao(p) for p in palavras_ant]
    norm_nov = [_normalizar_token_comparacao(p) for p in palavras_nov]

    limite_janela = min(14, len(norm_ant), len(norm_nov))
    melhor_sobreposicao = 0

    for tamanho in range(limite_janela, 1, -1):
        sufixo = norm_ant[-tamanho:]
        prefixo = norm_nov[:tamanho]
        if not any(sufixo) or not any(prefixo):
            continue
        divergencias = sum(1 for a, b in zip(sufixo, prefixo) if a != b)
        tolerancia = 1 if tamanho >= 4 else 0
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
        restante_nov = palavras_nov[melhor_sobreposicao:]
        if not restante_nov:
            return anterior
        return f"{anterior} {' '.join(restante_nov)}".strip()

    return f"{anterior} {novo}".strip()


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

    def obter_provedor(self, nome: str) -> Optional[ProvedorBaseSTT]:
        """Retorna a instância do provedor pelo nome, se existir."""
        return self._provedores.get(nome)

    def registrar_cooldown(self, nome_provedor: str, segundos: float = 180.0) -> None:
        """Ativa cooldown temporário para evitar perder tempo em provedor sem cota."""
        if not nome_provedor:
            return
        self._cooldown_provedores[nome_provedor] = time.monotonic() + max(5.0, float(segundos))

    def provedor_em_cooldown(self, nome_provedor: str) -> bool:
        """Indica se o provedor está em período de pausa após erro de cota/rate-limit."""
        ate = self._cooldown_provedores.get(nome_provedor, 0.0)
        if ate <= 0.0:
            return False
        if time.monotonic() >= ate:
            self._cooldown_provedores.pop(nome_provedor, None)
            return False
        return True

    def segundos_cooldown_restantes(self, nome_provedor: str) -> int:
        """Retorna quantos segundos restam no cooldown de um provedor (0 se liberado)."""
        ate = self._cooldown_provedores.get(nome_provedor, 0.0)
        restante = ate - time.monotonic()
        if restante <= 0.0:
            self._cooldown_provedores.pop(nome_provedor, None)
            return 0
        return int(round(restante))

    def limpar_cooldown(self, nome_provedor: Optional[str] = None) -> None:
        """Limpa o cooldown de um provedor específico ou de todos os provedores."""
        if nome_provedor is None:
            self._cooldown_provedores.clear()
        else:
            self._cooldown_provedores.pop(nome_provedor, None)

    def obter_ultimo_provedor_utilizado(self) -> str:
        """Retorna o identificador do último provedor que concluiu uma transcrição."""
        return self._ultimo_provedor_utilizado

    def obter_status_provedores(self) -> dict[str, Any]:
        """Retorna diagnóstico detalhado em tempo real dos 3 níveis STT para API e painel web."""
        configuracoes = obter_configuracoes()
        chave_groq_ok = bool(obter_chave_groq())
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
            "groq": {
                "disponivel": chave_groq_ok,
                "modelo": configuracoes.modelo_stt_groq,
                "em_cooldown": self.provedor_em_cooldown("groq"),
                "cooldown_segundos": self.segundos_cooldown_restantes("groq"),
                "detalhe": (
                    f"Em cooldown ({self.segundos_cooldown_restantes('groq')}s)"
                    if self.provedor_em_cooldown("groq")
                    else ("Chave configurada" if chave_groq_ok else "GROQ_API_KEY ausente")
                ),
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
        """Monta a sequência ordenada de provedores garantindo contingência local."""
        configuracoes = obter_configuracoes()
        nome_primario = configuracoes.provedor
        nome_contingencia = configuracoes.provedor_contingencia
        cadeia_configurada = list(
            getattr(configuracoes, "cadeia_provedores_contingencia", None)
            or ["apple_speech", "whisper_local", "sensevoice"]
        )

        ordem_nomes: list[str] = []
        for candidato in [nome_primario, nome_contingencia, *cadeia_configurada, "apple_speech", "whisper_local"]:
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
                    max_tentativas=1,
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
            for _tentativa in range(max_tentativas):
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
                    return resultado

                ultimo_erro_provedor = str(
                    resultado.get("error") or f"Falha no provedor {provedor.nome}"
                )

                if resultado.get("cota_esgotada"):
                    cooldown = float(resultado.get("cooldown_segundos") or 180.0)
                    self.registrar_cooldown(provedor.nome, segundos=cooldown)
                    break

                if resultado.get("indisponivel"):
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

    async def transcrever_fatias(
        self,
        caminhos_fatias: list[Path],
        idioma: Optional[str] = None,
        ao_progredir: Optional[Callable[[int, int, str], None]] = None,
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
        provedores_usados: list[str] = []
        tempo_total_ms = 0
        contexto_atual: Optional[str] = None
        total_partes = len(partes_validas)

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
            if provedor_fatia not in provedores_usados:
                provedores_usados.append(provedor_fatia)

            trecho = (resultado_fatia.get("text") or "").strip()
            if trecho:
                texto_acumulado = mesclar_trechos_sobrepostos(texto_acumulado, trecho)
                contexto_atual = texto_acumulado[-160:]

        return {
            "ok": True,
            "text": texto_acumulado.strip(),
            "provider": provedor_principal,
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
        try:
            if caminho.exists() and caminho.stat().st_size > TAMANHO_MAXIMO_UNICO_BYTES:
                precisa_fatiar = True
            elif caminho.exists():
                import soundfile as sf

                info = sf.info(str(caminho))
                if float(info.duration or 0.0) > DURACAO_MAXIMA_UNICA_SEGUNDOS:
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
