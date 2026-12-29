#!/usr/bin/env python3
"""
Validador local ao vivo do pool de chaves Groq BYOK (autenticação `/models` e transcrição STT curta).
Uso:
  ./venv/bin/python scripts/testar_roteamento_ao_vivo.py               # testa /models + 1 áudio real em cada chave STT
  ./venv/bin/python scripts/testar_roteamento_ao_vivo.py --somente-models  # testa apenas autenticação gratuita (/models)
Nunca exibe chaves completas na saída — apenas apelidos e finais mascarados.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
import tempfile
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "backend"))

import httpx
import numpy as np
import soundfile as sf

from config import obter_configuracoes
from providers.groq import ProvedorGroqSTT
from roteador_chaves_groq import mascarar_chave_api, roteador_chaves_groq


def _gerar_audio_teste_curto(destino: Path) -> Path:
    """Gera áudio OGG curto (~1.2s) com tom vocal modulado para teste de conectividade STT."""
    taxa = 16000
    duracao = 1.2
    t = np.linspace(0.0, duracao, int(taxa * duracao), endpoint=False)
    sinal = 0.12 * np.sin(2.0 * math.pi * 220.0 * t) + 0.06 * np.sin(2.0 * math.pi * 440.0 * t)
    amostras = np.clip(sinal * 32767.0, -32768, 32767).astype(np.int16)
    sf.write(str(destino), amostras, taxa, format="OGG", subtype="VORBIS")
    return destino


async def _executar_bateria_ao_vivo(somente_models: bool) -> int:
    resumo = roteador_chaves_groq.obter_resumo(escopo="stt")
    chaves = roteador_chaves_groq._coletar_todas_chaves()
    print(f"=== Roteador Groq BYOK (modo={resumo['modo_roteamento']}, total={len(chaves)}) ===")
    if not chaves:
        print("ERRO: Nenhuma chave Groq encontrada no ambiente ou cofre local.")
        return 1

    falhas = 0
    for idx, cand in enumerate(chaves, start=1):
        res_modelo = await roteador_chaves_groq.testar_chave_api(
            cand.id_chave, escopo="ambos", atualizar_estado=False
        )
        estado_txt = "OK" if res_modelo.get("ok") else f"FALHA ({res_modelo.get('codigo_http')})"
        print(
            f"  [{idx}] {cand.apelido} ({mascarar_chave_api(cand.chave_api)}) "
            f"| /models={estado_txt} ({res_modelo.get('tempo_ms', 0)}ms)"
        )
        if not res_modelo.get("ok"):
            falhas += 1

    if not somente_models:
        print("\n=== Teste STT ao vivo (1 requisição curta por chave ativa) ===")
        with tempfile.TemporaryDirectory(prefix="vt_live_stt_") as pasta:
            caminho_audio = _gerar_audio_teste_curto(Path(pasta) / "teste_stt.ogg")
            for idx, cand in enumerate(chaves, start=1):
                if not cand.ativa:
                    print(f"  [{idx}] {cand.apelido}: pausada manualmente (ignorada)")
                    continue
                provedor = ProvedorGroqSTT(chave_api=cand.chave_api)
                inicio = time.monotonic()
                try:
                    res_stt = await provedor.transcrever(caminho_audio, idioma="pt", max_tentativas=1)
                finally:
                    await provedor.fechar_cliente_loop_atual()
                ms = int((time.monotonic() - inicio) * 1000)
                if res_stt.get("ok"):
                    print(
                        f"  [{idx}] {cand.apelido} ({mascarar_chave_api(cand.chave_api)}) "
                        f"| STT=OK ({ms}ms)"
                    )
                else:
                    falhas += 1
                    print(
                        f"  [{idx}] {cand.apelido} ({mascarar_chave_api(cand.chave_api)}) "
                        f"| STT=FALHA ({ms}ms) -> {res_stt.get('error')}"
                    )

    resumo_final = roteador_chaves_groq.obter_resumo(escopo="stt")
    res_llm = resumo_final.get("resumo_llm") or {}
    print(
        f"\nResumo final: STT prontas={resumo_final['chaves_disponiveis']}/{resumo_final['chaves_ativas']} "
        f"| LLM prontas={res_llm.get('chaves_disponiveis', 0)}/{resumo_final['chaves_ativas']} "
        f"| Escada={resumo_final['degraus_molho_minutos']} -> Permanente"
    )
    return 0 if falhas == 0 else 2


def principal() -> None:
    analisador = argparse.ArgumentParser(
        description="Testa ao vivo todas as chaves Groq cadastradas no roteador BYOK."
    )
    analisador.add_argument(
        "--somente-models",
        action="store_true",
        help="Valida apenas GET /models (gratuito, sem enviar áudio ao STT).",
    )
    argumentos = analisador.parse_args()
    codigo_saida = asyncio.run(_executar_bateria_ao_vivo(argumentos.somente_models))
    sys.exit(codigo_saida)


if __name__ == "__main__":
    principal()
