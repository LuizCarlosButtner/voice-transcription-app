"""
Trabalhador sob demanda para o modelo Laya Local (`convaiinnovations/laya`) e
guarda-costas de consumo de CPU/RAM do serviço `laya-worker` (:8323) em repouso.

Garantias de projeto:
- Zero consumo em repouso: o subprocesso sob demanda só nasce quando efetivamente chamado
  (modo `laya_local` ou failover do `gemini-decision-2`) e encerra após 10 min ocioso.
- Cold start não bloqueante: durante o carregamento (~13s), retorna `carregando=True` em <2ms
  para o verificador cair imediatamente no VAD acústico sem atrasar a transcrição.
- Guarda-costas: monitora o worker `:8323` no boot; se estiver em `idle` consumindo >1% CPU,
  sinaliza alerta no sininho sem jamais desinstalar nada sem confirmação do usuário.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from registrador_logs import registrar_evento

URL_SAUDE_LAYA_PORTA_8323 = "http://127.0.0.1:8323/health"
CAMINHO_PYTHON_LAYA_PADRAO = Path.home() / "programas" / "geral" / "skill-gate" / ".venv" / "bin" / "python"
TEMPO_OCIOSIDADE_SAIDA_SEGUNDOS = 600.0
LIMIAR_CPU_ALERTA_IDLE = 1.0
LIMIAR_RAM_MB_ALERTA_IDLE = 400.0

_SCRIPT_SUBPROCESSO_LAYA = r'''
import json, os, sys, time
os.environ.setdefault("LAYA_DEVICE", "cpu")
try:
    import torch
    torch.set_num_threads(2)
    from laya import Router
    modelo = Router(device="cpu", max_loaded=1)
    sys.stdout.write(json.dumps({"evento": "pronto"}) + "\n")
    sys.stdout.flush()
except Exception as erro:
    sys.stdout.write(json.dumps({"evento": "erro", "detalhe": str(erro)}) + "\n")
    sys.stdout.flush()
    sys.exit(1)

for linha in sys.stdin:
    linha = linha.strip()
    if not linha:
        continue
    try:
        req = json.loads(linha)
        if req.get("comando") == "encerrar":
            break
        texto = str(req.get("texto") or "")[:900]
        perguntas = req.get("perguntas") or {}
        res = modelo.predict(texto, perguntas, model="multilingual", max_len=384)
        sys.stdout.write(json.dumps({"ok": True, "respostas": res.get("answers", {})}) + "\n")
    except Exception as erro:
        sys.stdout.write(json.dumps({"ok": False, "erro": str(erro)}) + "\n")
    sys.stdout.flush()
'''


def localizar_python_laya() -> Optional[Path]:
    """Localiza o interpretador Python com `laya` instalado no Mac (reaproveita `skill-gate/.venv`)."""
    caminho_env = os.environ.get("LAYA_PYTHON_BIN")
    if caminho_env:
        cand = Path(caminho_env).expanduser()
        if cand.exists() and cand.is_file():
            return cand
    if CAMINHO_PYTHON_LAYA_PADRAO.exists() and CAMINHO_PYTHON_LAYA_PADRAO.is_file():
        return CAMINHO_PYTHON_LAYA_PADRAO
    return None


def verificar_saude_laya_repouso(timeout_segundos: float = 0.8) -> dict[str, Any]:
    """
    Guarda-costas de consumo do `laya-worker` (:8323) existente no Mac:
    - Consulta `GET /health` em `:8323` e mede CPU/RAM via `ps`.
    - Retorna `alerta_consumo_ocioso=True` apenas se o worker estiver `idle` com CPU > 1.0%
      ou RAM excessiva (>400 MB), sem nunca encerrar ou desinstalar o serviço.
    """
    info_http: dict[str, Any] = {}
    worker_ativo = False
    try:
        with httpx.Client(timeout=timeout_segundos) as cliente:
            resp = cliente.get(URL_SAUDE_LAYA_PORTA_8323)
            if resp.status_code == 200:
                info_http = resp.json() if isinstance(resp.json(), dict) else {}
                worker_ativo = True
    except Exception:
        worker_ativo = False

    cpu_pct = 0.0
    rss_mb = float(info_http.get("rss_mb") or 0.0)
    pid_worker: Optional[int] = None
    pid_health = info_http.get("pid")
    meu_pid = os.getpid()

    try:
        saida = subprocess.run(
            ["ps", "-axo", "pid,pcpu,rss,command"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        for linha in (saida.stdout or "").splitlines():
            partes = linha.strip().split(None, 3)
            if len(partes) < 4:
                continue
            try:
                pid_cand = int(partes[0])
            except ValueError:
                continue
            if pid_cand == meu_pid:
                continue
            cmd_min = partes[3].lower()
            eh_match_pid = pid_health is not None and str(pid_cand) == str(pid_health)
            eh_match_python = (
                "python" in cmd_min
                and ("skill-gate/worker.py" in cmd_min or "laya-worker" in cmd_min)
                and not cmd_min.lstrip().startswith(("grep ", "tail ", "cat ", "less ", "rg "))
            )
            if eh_match_pid or eh_match_python:
                pid_worker = pid_cand
                cpu_pct = float(partes[1].replace(",", "."))
                rss_mb = max(rss_mb, round(float(partes[2]) / 1024.0, 1))
                break
    except Exception:
        pass

    estado = str(info_http.get("state") or ("ausente" if not worker_ativo else "desconhecido"))
    alerta_cpu = bool(estado == "idle" and cpu_pct > LIMIAR_CPU_ALERTA_IDLE)
    alerta_ram = bool(estado == "idle" and rss_mb > LIMIAR_RAM_MB_ALERTA_IDLE)
    alerta_consumo = bool(alerta_cpu or alerta_ram)
    python_laya = localizar_python_laya()

    if alerta_consumo:
        motivo_recurso = (
            f"{cpu_pct:.1f}% CPU / {rss_mb:.1f} MB RAM"
            if (alerta_cpu and alerta_ram)
            else (f"{cpu_pct:.1f}% CPU" if alerta_cpu else f"{rss_mb:.1f} MB RAM")
        )
        detalhe = (
            f"laya-worker (:8323) em idle consumindo {motivo_recurso} — "
            "avalie revisão antes de qualquer remoção"
        )
    elif worker_ativo:
        detalhe = f"laya-worker (:8323) {estado} · {cpu_pct:.1f}% CPU · {rss_mb:.1f} MB RAM (saudável)"
    elif python_laya is not None:
        detalhe = "Laya local instalado e pronto sob demanda (0,0% CPU em repouso)"
    else:
        detalhe = "Laya local não encontrado (failover usará VAD acústico)"

    return {
        "ok": not alerta_consumo,
        "instalado": python_laya is not None,
        "worker_8323_ativo": worker_ativo,
        "estado": estado,
        "pid": pid_worker,
        "cpu_pct": round(cpu_pct, 2),
        "rss_mb": round(rss_mb, 1),
        "alerta_cpu": alerta_cpu,
        "alerta_ram": alerta_ram,
        "alerta_consumo_ocioso": alerta_consumo,
        "detalhe": detalhe,
    }


class TrabalhadorLayaLocal:
    """
    Gerencia um subprocesso Laya multilingual sob demanda com desligamento automático por
    ociosidade (10 min) e aquecimento não bloqueante (cold start nunca segura a transcrição).
    """

    def __init__(self, tempo_ociosidade_segundos: float = TEMPO_OCIOSIDADE_SAIDA_SEGUNDOS) -> None:
        self._trava = threading.Lock()
        self._processo: Optional[subprocess.Popen] = None
        self._processo_aquecendo: Optional[subprocess.Popen] = None
        self._geracao: int = 0
        self._estado: str = "ocioso"  # ocioso | carregando | pronto | indisponivel
        self._indisponivel_ate: float = 0.0
        self._ultimo_uso: float = 0.0
        self._tempo_ociosidade = max(30.0, float(tempo_ociosidade_segundos))
        self._thread_ociosidade: Optional[threading.Thread] = None

    @staticmethod
    def _finalizar_processo_fora_trava(proc: Optional[subprocess.Popen]) -> None:
        """
        Encerra subprocesso de forma segura fora do lock.
        IMPORTANTE: encerra/mata o processo ANTES de fechar `proc.stdout` para evitar deadlock
        no `_io.BufferedReader` do CPython quando uma thread leitora está bloqueada em `readline()`.
        """
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write(json.dumps({"comando": "encerrar"}) + "\n")
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
        # Só fecha os pipes DEPOIS que o processo terminou (quando readline() já retornou EOF)
        for fluxo in (proc.stdin, proc.stdout):
            if fluxo is not None:
                try:
                    if not fluxo.closed:
                        fluxo.close()
                except Exception:
                    pass

    @property
    def estado(self) -> str:
        with self._trava:
            return self._estado

    def esta_instalado(self) -> bool:
        return localizar_python_laya() is not None

    def _garantir_monitor_ociosidade(self) -> None:
        if self._thread_ociosidade is not None and self._thread_ociosidade.is_alive():
            return

        def _vigiar() -> None:
            try:
                while True:
                    time.sleep(20.0)
                    proc_encerrar: Optional[subprocess.Popen] = None
                    with self._trava:
                        if self._processo is None:
                            return
                        if (
                            self._estado == "pronto"
                            and (time.monotonic() - self._ultimo_uso) > self._tempo_ociosidade
                        ):
                            proc_encerrar = self._processo
                            self._processo = None
                            self._estado = "ocioso"
                            self._geracao += 1
                    if proc_encerrar is not None:
                        self._finalizar_processo_fora_trava(proc_encerrar)
                        return
            finally:
                with self._trava:
                    if self._thread_ociosidade is threading.current_thread():
                        self._thread_ociosidade = None

        self._thread_ociosidade = threading.Thread(
            target=_vigiar, name="OciosidadeLayaLocalThread", daemon=True
        )
        self._thread_ociosidade.start()

    def _iniciar_aquecimento_background(self) -> bool:
        """Dispara o subprocesso Laya em segundo plano sem bloquear a chamada atual. Retorna True se iniciou."""
        python_bin = localizar_python_laya()
        if python_bin is None:
            self._estado = "indisponivel"
            self._indisponivel_ate = time.monotonic() + 60.0
            return False

        self._estado = "carregando"
        self._ultimo_uso = time.monotonic()
        self._geracao += 1
        geracao_local = self._geracao

        def _carregar() -> None:
            proc: Optional[subprocess.Popen] = None
            try:
                proc = subprocess.Popen(
                    [str(python_bin), "-u", "-c", _SCRIPT_SUBPROCESSO_LAYA],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
                with self._trava:
                    if geracao_local != self._geracao:
                        proc_cancelado = proc
                        proc = None
                    else:
                        self._processo_aquecendo = proc
                        proc_cancelado = None
                if proc_cancelado is not None:
                    self._finalizar_processo_fora_trava(proc_cancelado)
                    return

                dados_pronto: dict[str, Any] = {}
                evento_fim = threading.Event()

                def _ler_ate_pronto() -> None:
                    try:
                        assert proc is not None and proc.stdout is not None
                        for linha in proc.stdout:
                            limpa = linha.strip()
                            if not limpa.startswith("{"):
                                continue
                            try:
                                parsed = json.loads(limpa)
                            except Exception:
                                continue
                            if isinstance(parsed, dict) and parsed.get("evento") in ("pronto", "erro"):
                                dados_pronto.update(parsed)
                                break
                    except Exception:
                        pass
                    finally:
                        evento_fim.set()

                leitor_boot = threading.Thread(target=_ler_ate_pronto, daemon=True)
                leitor_boot.start()
                leitor_boot.join(timeout=45.0)

                proc_descartar: Optional[subprocess.Popen] = None
                with self._trava:
                    if self._processo_aquecendo is proc:
                        self._processo_aquecendo = None
                    if (
                        geracao_local == self._geracao
                        and evento_fim.is_set()
                        and dados_pronto.get("evento") == "pronto"
                        and proc is not None
                        and proc.poll() is None
                    ):
                        self._processo = proc
                        self._estado = "pronto"
                        self._ultimo_uso = time.monotonic()
                        self._garantir_monitor_ociosidade()
                        registrar_evento(
                            "laya_local",
                            "pronto",
                            "Subprocesso Laya local aquecido e pronto para failover",
                        )
                    else:
                        proc_descartar = proc
                        if geracao_local == self._geracao:
                            self._estado = "indisponivel"
                            self._indisponivel_ate = time.monotonic() + 60.0
                if proc_descartar is not None:
                    self._finalizar_processo_fora_trava(proc_descartar)
            except Exception as erro:
                with self._trava:
                    if self._processo_aquecendo is proc:
                        self._processo_aquecendo = None
                    if geracao_local == self._geracao:
                        self._estado = "indisponivel"
                        self._indisponivel_ate = time.monotonic() + 60.0
                if proc is not None:
                    self._finalizar_processo_fora_trava(proc)
                registrar_evento(
                    "laya_local",
                    "erro_carga",
                    "Não foi possível aquecer o modelo Laya local",
                    nivel="WARNING",
                    erro=str(erro)[:120],
                )

        threading.Thread(target=_carregar, name="AquecimentoLayaLocalThread", daemon=True).start()
        return True

    def _desanexar_processos_bloqueado(self) -> list[subprocess.Popen]:
        procs: list[subprocess.Popen] = []
        if self._processo is not None:
            procs.append(self._processo)
            self._processo = None
        if self._processo_aquecendo is not None:
            procs.append(self._processo_aquecendo)
            self._processo_aquecendo = None
        self._geracao += 1
        self._estado = "ocioso"
        return procs

    def encerrar(self) -> None:
        """Encerra explicitamente qualquer subprocesso sob demanda liberando 100% da RAM."""
        with self._trava:
            procs = self._desanexar_processos_bloqueado()
        for proc in procs:
            self._finalizar_processo_fora_trava(proc)

    def consultar_decisao(
        self,
        texto: str,
        perguntas: dict[str, dict[str, Any]],
        timeout_segundos: float = 1.5,
    ) -> dict[str, Any]:
        """
        Executa decisão no Laya local. Se o modelo ainda não estiver carregado, inicia
        aquecimento em background e retorna imediatamente `carregando=True` (0ms de espera!).
        """
        proc_encerrar: Optional[subprocess.Popen] = None
        resultado_retorno: Optional[dict[str, Any]] = None

        with self._trava:
            if self._processo is not None and self._processo.poll() is not None:
                self._processo = None
                self._estado = "ocioso"

            if self._estado == "indisponivel" and time.monotonic() >= self._indisponivel_ate:
                self._estado = "ocioso"

            if self._estado == "ocioso":
                iniciou = self._iniciar_aquecimento_background()
                if not iniciou:
                    return {
                        "ok": False,
                        "carregando": False,
                        "motivo": "Laya local não instalado neste computador",
                    }
                return {
                    "ok": False,
                    "carregando": True,
                    "motivo": "Laya local em aquecimento em segundo plano (usando VAD nesta fatia)",
                }

            if self._estado == "carregando":
                return {
                    "ok": False,
                    "carregando": True,
                    "motivo": "Laya local carregando modelo (usando VAD nesta fatia)",
                }

            if self._estado != "pronto" or self._processo is None:
                return {
                    "ok": False,
                    "carregando": False,
                    "motivo": "Laya local indisponível",
                }

            proc = self._processo
            self._ultimo_uso = time.monotonic()

            try:
                assert proc.stdin is not None and proc.stdout is not None
                carga = json.dumps({"texto": texto, "perguntas": perguntas}, ensure_ascii=False)
                proc.stdin.write(carga + "\n")
                proc.stdin.flush()

                resultado_obj: list[dict[str, Any]] = []

                def _ler() -> None:
                    try:
                        assert proc.stdout is not None
                        for linha_raw in proc.stdout:
                            limpa = linha_raw.strip()
                            if not limpa.startswith("{"):
                                continue
                            try:
                                parsed = json.loads(limpa)
                            except Exception:
                                continue
                            if isinstance(parsed, dict) and "ok" in parsed:
                                resultado_obj.append(parsed)
                                break
                    except Exception:
                        pass

                leitor = threading.Thread(target=_ler, daemon=True)
                leitor.start()
                leitor.join(timeout=max(0.2, float(timeout_segundos)))
                if leitor.is_alive() or not resultado_obj:
                    proc_encerrar = self._processo
                    self._processo = None
                    self._estado = "ocioso"
                    self._geracao += 1
                    resultado_retorno = {
                        "ok": False,
                        "carregando": False,
                        "motivo": f"Timeout no Laya local ({timeout_segundos}s)",
                    }
                else:
                    resposta = resultado_obj[0]
                    if resposta.get("ok"):
                        resultado_retorno = {"ok": True, "respostas": resposta.get("respostas") or {}}
                    else:
                        resultado_retorno = {
                            "ok": False,
                            "carregando": False,
                            "motivo": str(resposta.get("erro") or "Falha no Laya local"),
                        }
            except Exception as erro:
                proc_encerrar = self._processo
                self._processo = None
                self._estado = "ocioso"
                self._geracao += 1
                resultado_retorno = {
                    "ok": False,
                    "carregando": False,
                    "motivo": f"Exceção no Laya local: {type(erro).__name__}",
                }

        if proc_encerrar is not None:
            self._finalizar_processo_fora_trava(proc_encerrar)
        return resultado_retorno or {"ok": False, "carregando": False, "motivo": "Laya local indisponível"}


trabalhador_laya_local = TrabalhadorLayaLocal()
