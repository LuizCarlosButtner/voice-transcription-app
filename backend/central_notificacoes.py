"""
Central persistente de notificações (`~/.voice-transcription/notificacoes.json`, chmod 0600)
para o sininho (🔔) no Painel Web, na barra de menus e nos toasts nativos de alerta de modelo.
"""

from __future__ import annotations

import datetime
import json
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

import config as modulo_config
from roteador_chaves_groq import _gravar_json_atomico_restrito, redigir_segredos

LIMITE_MAXIMO_NOTIFICACOES = 100


class CentralNotificacoes:
    """Gerencia notificações persistentes com deduplicação, leitura e ações rápidas."""

    def __init__(self) -> None:
        self._trava = threading.RLock()
        self._observadores: list[Any] = []

    def registrar_observador(self, observador) -> None:
        """Registra callback acionado sempre que notificações forem criadas, lidas ou removidas."""
        with self._trava:
            if observador is not None and observador not in self._observadores:
                self._observadores.append(observador)

    def _notificar_observadores(self) -> None:
        with self._trava:
            lista = list(self._observadores)
        for obs in lista:
            try:
                obs()
            except Exception:
                pass

    def _caminho_arquivo(self) -> Path:
        return Path(modulo_config.DIRETORIO_BASE_APP) / "notificacoes.json"

    def _ler_itens(self) -> list[dict[str, Any]]:
        caminho = self._caminho_arquivo()
        if not caminho.exists():
            return []
        try:
            bruto = json.loads(caminho.read_text(encoding="utf-8"))
            if isinstance(bruto, dict) and isinstance(bruto.get("itens"), list):
                return [dict(i) for i in bruto["itens"] if isinstance(i, dict)]
        except Exception:
            pass
        return []

    def _gravar_itens(self, itens: list[dict[str, Any]]) -> None:
        _gravar_json_atomico_restrito(
            self._caminho_arquivo(),
            {"versao": 1, "itens": itens[:LIMITE_MAXIMO_NOTIFICACOES]},
        )

    def adicionar(
        self,
        titulo: str,
        mensagem: str,
        tipo: str = "alerta_modelo",
        escopo: str = "",
        id_chave: str = "",
        apelido_chave: str = "",
        acoes: Optional[list[str]] = None,
        chave_dedupe: str = "",
    ) -> dict[str, Any]:
        """Registra nova notificação (sem segredos) atualizando duplicata não lida recente se informada."""
        with self._trava:
            itens = self._ler_itens()
            agora_iso = datetime.datetime.now().astimezone().isoformat()
            titulo_limpo = redigir_segredos(str(titulo or "Alerta do sistema"))[:120]
            mensagem_limpa = redigir_segredos(str(mensagem or ""))[:320]
            tipo_limpo = str(tipo or "alerta_modelo").strip().lower()
            acoes_limpas = [str(a) for a in (acoes or []) if a]

            if chave_dedupe:
                for existente in itens:
                    if existente.get("chave_dedupe") == chave_dedupe and not existente.get("lida"):
                        existente["titulo"] = titulo_limpo
                        existente["mensagem"] = mensagem_limpa
                        existente["atualizado_em"] = agora_iso
                        existente["ocorrencias"] = int(existente.get("ocorrencias", 1)) + 1
                        self._gravar_itens(itens)
                        resultado_dup = dict(existente)
                        break
                else:
                    resultado_dup = None
                if resultado_dup is not None:
                    self._notificar_observadores()
                    return resultado_dup

            nova = {
                "id": f"ntf_{uuid.uuid4().hex[:12]}",
                "criado_em": agora_iso,
                "atualizado_em": agora_iso,
                "tipo": tipo_limpo,
                "titulo": titulo_limpo,
                "mensagem": mensagem_limpa,
                "lida": False,
                "escopo": str(escopo or ""),
                "id_chave": str(id_chave or ""),
                "apelido_chave": redigir_segredos(str(apelido_chave or ""))[:80],
                "acoes": acoes_limpas,
                "chave_dedupe": str(chave_dedupe or ""),
                "ocorrencias": 1,
            }
            itens.insert(0, nova)
            self._gravar_itens(itens)
        self._notificar_observadores()
        return dict(nova)

    def listar(
        self, apenas_nao_lidas: bool = False, limite: int = 50
    ) -> dict[str, Any]:
        """Lista notificações mais recentes e o total de não lidas para o badge do sininho."""
        with self._trava:
            itens = self._ler_itens()
            nao_lidas = sum(1 for i in itens if not bool(i.get("lida", False)))
            filtrados = (
                [i for i in itens if not bool(i.get("lida", False))]
                if apenas_nao_lidas
                else itens
            )
            return {
                "nao_lidas": nao_lidas,
                "total": len(itens),
                "notificacoes": filtrados[: max(1, min(100, int(limite or 50)))],
            }

    def contar_nao_lidas(self) -> int:
        with self._trava:
            return sum(1 for i in self._ler_itens() if not bool(i.get("lida", False)))

    def marcar_lida(self, id_notificacao: Optional[str] = None) -> int:
        """Marca uma notificação específica ou todas como lidas."""
        with self._trava:
            itens = self._ler_itens()
            alteradas = 0
            for item in itens:
                if id_notificacao is None or item.get("id") == id_notificacao:
                    if not item.get("lida"):
                        item["lida"] = True
                        alteradas += 1
            if alteradas > 0:
                self._gravar_itens(itens)
        if alteradas > 0:
            self._notificar_observadores()
        return alteradas

    def remover(self, id_notificacao: str) -> bool:
        """Remove uma notificação pelo identificador."""
        with self._trava:
            itens = self._ler_itens()
            restantes = [i for i in itens if i.get("id") != id_notificacao]
            if len(restantes) == len(itens):
                return False
            self._gravar_itens(restantes)
        self._notificar_observadores()
        return True


central_notificacoes = CentralNotificacoes()
