"""Orquestrador de provedores de transcrição com cadeia automática de contingência."""

import json
from pathlib import Path
import tempfile
from typing import Any, Optional

from config import obter_configuracoes
from providers.base import ProvedorBaseSTT
from providers.groq import ProvedorGroqSTT
from providers.sensevoice import ProvedorSenseVoice

DURACAO_MAXIMA_UNICA_SEGUNDOS = 110.0
DURACAO_SEGMENTO_SEGUNDOS = 90
TAMANHO_MAXIMO_UNICO_BYTES = 10 * 1024 * 1024


class GerenciadorTranscricao:
    """Gerencia os provedores de transcrição registrados e executa a cadeia ativa."""

    def __init__(self) -> None:
        self._provedores: dict[str, ProvedorBaseSTT] = {
            "groq": ProvedorGroqSTT(),
            "sensevoice": ProvedorSenseVoice(),
        }

    def obter_provedor(self, nome: str) -> Optional[ProvedorBaseSTT]:
        """Retorna a instância do provedor pelo nome, se existir."""
        return self._provedores.get(nome)

    def obter_cadeia_ativa(self) -> list[ProvedorBaseSTT]:
        """Monta a sequência ordenada de provedores (primário e contingência)."""
        configuracoes = obter_configuracoes()
        nome_primario = configuracoes.provedor
        nome_contingencia = configuracoes.provedor_contingencia

        cadeia: list[ProvedorBaseSTT] = []
        if nome_primario in self._provedores:
            cadeia.append(self._provedores[nome_primario])
        if (
            nome_contingencia in self._provedores
            and nome_contingencia != nome_primario
        ):
            cadeia.append(self._provedores[nome_contingencia])
        return cadeia

    async def _transcrever_arquivo_unico(
        self,
        caminho_audio: Path,
        idioma_alvo: str,
        contexto_anterior: Optional[str] = None,
    ) -> dict[str, Any]:
        """Executa a cadeia ativa em uma única fatia ou arquivo curto."""
        cadeia = self.obter_cadeia_ativa()
        erros_acumulados: list[str] = []
        tempo_total_ms = 0

        for provedor in cadeia:
            try:
                if contexto_anterior and isinstance(provedor, ProvedorGroqSTT):
                    resultado = await provedor.transcrever(
                        Path(caminho_audio),
                        idioma=idioma_alvo,
                        contexto_anterior=contexto_anterior,
                    )
                else:
                    resultado = await provedor.transcrever(
                        Path(caminho_audio), idioma=idioma_alvo
                    )
            except TypeError:
                resultado = await provedor.transcrever(
                    Path(caminho_audio), idioma=idioma_alvo
                )
            tempo_total_ms += int(resultado.get("took_ms", 0) or 0)
            if resultado.get("ok"):
                return resultado
            detalhe_erro = resultado.get("error") or f"Falha no provedor {provedor.nome}"
            erros_acumulados.append(f"{provedor.nome}: {detalhe_erro}")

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
    ) -> dict[str, Any]:
        """Transcreve uma sequência ordenada de fatias encadeando contexto entre partes."""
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

        textos_transcritos: list[str] = []
        provedor_principal = "none"
        tempo_total_ms = 0
        contexto_atual: Optional[str] = None

        for indice, caminho_fatia in enumerate(partes_validas):
            resultado_fatia = await self._transcrever_arquivo_unico(
                caminho_fatia,
                idioma_alvo=idioma_alvo,
                contexto_anterior=contexto_atual,
            )
            tempo_total_ms += int(resultado_fatia.get("took_ms", 0) or 0)
            if not resultado_fatia.get("ok"):
                return {
                    "ok": False,
                    "text": " ".join(textos_transcritos).strip(),
                    "provider": resultado_fatia.get("provider") or provedor_principal,
                    "took_ms": tempo_total_ms,
                    "error": f"Falha na fatia {indice + 1}/{len(partes_validas)}: {resultado_fatia.get('error')}",
                }
            provedor_principal = resultado_fatia.get("provider") or provedor_principal
            trecho = (resultado_fatia.get("text") or "").strip()
            if trecho:
                textos_transcritos.append(trecho)
                contexto_atual = trecho[-160:]

        return {
            "ok": True,
            "text": " ".join(textos_transcritos).strip(),
            "provider": provedor_principal,
            "took_ms": tempo_total_ms,
            "error": None,
        }

    def _dividir_audio_longo(self, caminho_audio: Path) -> list[Path]:
        """Divide um arquivo longo em segmentos temporários de ~90s para envio seguro."""
        import soundfile as sf

        amostras, taxa = sf.read(str(caminho_audio), dtype="int16", always_2d=False)
        tamanho_bloco = int(DURACAO_SEGMENTO_SEGUNDOS * taxa)
        if len(amostras) <= tamanho_bloco:
            return []

        pasta_temp = Path(tempfile.mkdtemp(prefix="vt_seg_"))
        segmentos: list[Path] = []
        indice = 0
        for inicio in range(0, len(amostras), tamanho_bloco):
            pedaco = amostras[inicio : inicio + tamanho_bloco]
            if len(pedaco) == 0:
                continue
            arquivo_seg = pasta_temp / f"segmento_{indice}.ogg"
            sf.write(str(arquivo_seg), pedaco, int(taxa), format="OGG", subtype="VORBIS")
            segmentos.append(arquivo_seg)
            indice += 1
        return segmentos

    async def transcrever(
        self,
        caminho_audio: Path,
        idioma: Optional[str] = None,
    ) -> dict[str, Any]:
        """Percorre a cadeia ativa fatiando automaticamente áudios longos (> 110s ou > 10 MB)."""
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
                    return await self.transcrever_fatias(segmentos, idioma=idioma_alvo)
                finally:
                    pasta_pai = segmentos[0].parent
                    for seg in segmentos:
                        seg.unlink(missing_ok=True)
                    try:
                        pasta_pai.rmdir()
                    except Exception:
                        pass

        return await self._transcrever_arquivo_unico(caminho, idioma_alvo=idioma_alvo)

    async def transcrever_registro(
        self,
        registro: dict[str, Any],
        idioma: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Transcreve um registro do histórico priorizando fatias gravadas quando o arquivo
        principal está ausente, truncado (< 50% das fatias) ou excede o tamanho seguro.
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
                or len(fatias_validas) > 1 and tamanho_principal < int(tamanho_fatias * 0.85)
                or duracao_ms > int(DURACAO_MAXIMA_UNICA_SEGUNDOS * 1000)
            ):
                return await self.transcrever_fatias(fatias_validas, idioma=idioma)

        return await self.transcrever(caminho_audio, idioma=idioma)


transcritor = GerenciadorTranscricao()
