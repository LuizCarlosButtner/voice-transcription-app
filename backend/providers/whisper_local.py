"""Provedor local de transcrição offline utilizando whisper.cpp (whisper-cli) e modelos GGML."""

import asyncio
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from config import DIRETORIO_MODELOS, obter_configuracoes
from providers.base import ProvedorBaseSTT

ORDEM_PRIORIDADE_MODELOS = (
    "ggml-small-q5_1.bin",
    "ggml-base.bin",
    "ggml-tiny.bin",
    "ggml-small.bin",
)

MAPA_TIMEOUT_POR_MODELO = {
    "ggml-small-q5_1.bin": 90.0,
    "ggml-small.bin": 120.0,
    "ggml-base.bin": 60.0,
    "ggml-tiny.bin": 45.0,
}


def localizar_binario_whisper() -> Optional[Path]:
    """Localiza o executável `whisper-cli` instalado na máquina."""
    candidatos = [
        Path.home() / ".local" / "bin" / "whisper-cli",
        Path.home() / "programas" / "whisper.cpp" / "build" / "bin" / "whisper-cli",
    ]
    caminho_path = shutil.which("whisper-cli")
    if caminho_path:
        candidatos.append(Path(caminho_path))

    for candidato in candidatos:
        if candidato.exists() and candidato.is_file():
            return candidato
    return None


def _diretorios_busca_modelos() -> list[Path]:
    """Lista em ordem de preferência os diretórios locais que armazenam modelos GGML."""
    return [
        DIRETORIO_MODELOS,
        Path.home() / ".voice-transcription" / "models",
        Path.home() / ".dsh" / "models" / "whisper",
        Path.home() / "Library" / "Application Support" / "superwhisper",
        Path.home() / "video-mcp" / "models",
    ]


def listar_modelos_locais_disponiveis(preferencia_modelo: Optional[str] = None) -> list[tuple[str, Path]]:
    """
    Descobre modelos GGML reais em disco (ignorando modelos minúsculos de teste)
    e retorna pares `(nome_arquivo, caminho_resolvido)` ordenados da melhor opção
    leve/rápida para a mais básica.
    """
    encontrados: dict[str, Path] = {}
    for diretorio in _diretorios_busca_modelos():
        if not diretorio.exists():
            continue
        for nome_modelo in ORDEM_PRIORIDADE_MODELOS:
            if nome_modelo in encontrados:
                continue
            candidato = diretorio / nome_modelo
            try:
                if candidato.exists() and candidato.stat().st_size > 10 * 1024 * 1024:
                    encontrados[nome_modelo] = candidato.resolve()
            except Exception:
                continue

    ordenados: list[tuple[str, Path]] = []
    for nome_modelo in ORDEM_PRIORIDADE_MODELOS:
        if nome_modelo in encontrados:
            ordenados.append((nome_modelo, encontrados[nome_modelo]))

    pref = (preferencia_modelo or "").strip().lower()
    if pref and pref != "auto":
        escolhido_idx = -1
        for idx, (nome_modelo, _caminho) in enumerate(ordenados):
            if pref in nome_modelo.lower():
                escolhido_idx = idx
                break
        if escolhido_idx > 0:
            item_prioritario = ordenados.pop(escolhido_idx)
            ordenados.insert(0, item_prioritario)

    return ordenados


def verificar_binario_operacional() -> tuple[bool, str]:
    """Executa verificação rápida (`--help`) no binário whisper-cli para confirmar execução limpa."""
    binario = localizar_binario_whisper()
    if binario is None:
        return False, "Binário whisper-cli não encontrado na máquina"
    try:
        resultado = subprocess.run(
            [str(binario), "--help"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if resultado.returncode == 0 or "usage:" in (resultado.stdout + resultado.stderr).lower():
            return True, f"whisper-cli operacional ({binario})"
        return False, f"whisper-cli retornou código {resultado.returncode}"
    except Exception as erro:
        return False, f"Falha ao executar whisper-cli: {erro}"


def _rotulo_curto_modelo(nome_arquivo: str) -> str:
    """Converte `ggml-small-q5_1.bin` em `small-q5_1` para exibição limpa."""
    return nome_arquivo.removeprefix("ggml-").removesuffix(".bin")


class ProvedorWhisperLocal(ProvedorBaseSTT):
    """Executa inferência local via whisper.cpp rebaixando automaticamente de modelo se necessário."""

    def __init__(
        self,
        binario_whisper: Optional[Path] = None,
        modelos_forcados: Optional[list[tuple[str, Path]]] = None,
    ) -> None:
        self._binario_explicito = Path(binario_whisper) if binario_whisper is not None else None
        self._modelos_forcados = modelos_forcados

    @property
    def nome(self) -> str:
        return "whisper_local"

    def _obter_binario(self) -> Optional[Path]:
        if self._binario_explicito is not None:
            return self._binario_explicito if self._binario_explicito.exists() else None
        return localizar_binario_whisper()

    def _obter_modelos(self) -> list[tuple[str, Path]]:
        if self._modelos_forcados is not None:
            return [(n, p) for n, p in self._modelos_forcados if Path(p).exists()]
        preferencia = getattr(obter_configuracoes(), "modelo_whisper_local", "auto")
        return listar_modelos_locais_disponiveis(preferencia_modelo=preferencia)

    def esta_disponivel(self) -> bool:
        """Retorna True quando whisper-cli e ao menos um modelo GGML estão disponíveis."""
        return self._obter_binario() is not None and len(self._obter_modelos()) > 0

    async def _executar_modelo(
        self,
        binario: Path,
        caminho_modelo: Path,
        nome_modelo: str,
        caminho_audio: Path,
        idioma: str,
        contexto_anterior: Optional[str] = None,
    ) -> tuple[bool, str, Optional[str]]:
        """Invoca whisper-cli em subprocesso assíncrono capturando o texto limpo via `-otxt`."""
        idioma_curto = (idioma or "pt").strip().lower().split("-")[0].split("_")[0] or "pt"
        tempo_limite = MAPA_TIMEOUT_POR_MODELO.get(nome_modelo, 75.0)
        pasta_saida = Path(tempfile.mkdtemp(prefix="vt_whisper_"))
        prefixo_saida = pasta_saida / "transcricao"

        comando = [
            str(binario),
            "-m",
            str(caminho_modelo),
            "-f",
            str(caminho_audio),
            "-l",
            idioma_curto,
            "-t",
            "4",
            "--no-timestamps",
            "-otxt",
            "-of",
            str(prefixo_saida),
        ]
        if contexto_anterior and contexto_anterior.strip():
            comando.extend(["--prompt", contexto_anterior.strip()[-160:]])

        processo = None
        try:
            processo = await asyncio.create_subprocess_exec(
                *comando,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    processo.communicate(),
                    timeout=tempo_limite,
                )
            except asyncio.TimeoutError:
                try:
                    processo.kill()
                    await processo.wait()
                except Exception:
                    pass
                return False, "", f"Tempo limite excedido no modelo {nome_modelo} ({int(tempo_limite)}s)"

            if processo.returncode != 0:
                detalhe = (stderr_bytes or stdout_bytes or b"").decode("utf-8", errors="ignore").strip()
                return False, "", f"whisper-cli ({nome_modelo}) falhou (código {processo.returncode}): {detalhe[:180]}"

            arquivo_txt = Path(f"{prefixo_saida}.txt")
            if arquivo_txt.exists():
                texto = arquivo_txt.read_text(encoding="utf-8", errors="ignore").strip()
                # Remove eventuais marcadores artificiais de silêncio do whisper.cpp
                if texto in ("[BLANK_AUDIO]", "(música)", "[Música]", "[SILÊNCIO]"):
                    texto = ""
                return True, texto, None

            texto_stdout = (stdout_bytes or b"").decode("utf-8", errors="ignore").strip()
            return True, texto_stdout, None
        except Exception as erro:
            return False, "", f"Exceção ao executar whisper-cli ({nome_modelo}): {erro}"
        finally:
            shutil.rmtree(pasta_saida, ignore_errors=True)

    async def transcrever(
        self,
        caminho_audio: Path,
        idioma: str = "pt",
        contexto_anterior: Optional[str] = None,
    ) -> dict[str, Any]:
        """Transcreve localmente percorrendo os modelos GGML disponíveis até obter sucesso."""
        inicio = time.time()
        caminho = Path(caminho_audio)
        binario = self._obter_binario()
        modelos = self._obter_modelos()

        if binario is None or not modelos:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": int((time.time() - inicio) * 1000),
                "indisponivel": True,
                "error": "whisper-cli ou modelos GGML locais não encontrados na máquina",
            }

        if not caminho.exists() or caminho.stat().st_size == 0:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": int((time.time() - inicio) * 1000),
                "error": f"Arquivo de áudio inexistente ou vazio: {caminho}",
            }

        erros_modelos: list[str] = []
        for nome_modelo, caminho_modelo in modelos:
            sucesso, texto, erro = await self._executar_modelo(
                binario=binario,
                caminho_modelo=caminho_modelo,
                nome_modelo=nome_modelo,
                caminho_audio=caminho,
                idioma=idioma,
                contexto_anterior=contexto_anterior,
            )
            if sucesso:
                rotulo = _rotulo_curto_modelo(nome_modelo)
                return {
                    "ok": True,
                    "text": texto,
                    "provider": f"{self.nome}:{rotulo}",
                    "took_ms": int((time.time() - inicio) * 1000),
                    "error": None,
                }
            if erro:
                erros_modelos.append(erro)

        return {
            "ok": False,
            "text": "",
            "provider": self.nome,
            "took_ms": int((time.time() - inicio) * 1000),
            "error": " | ".join(erros_modelos) or "Todos os modelos locais whisper.cpp falharam",
        }
