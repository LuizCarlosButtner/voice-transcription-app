## Resumo das Alterações

Descreva de forma clara e objetiva o que foi implementado, corrigido ou otimizado.

- **Motivação:**
- **Principais arquivos alterados:**

---

## Checklist Obrigatório

- [ ] **Documentação (`README.md`) atualizada**: novas ferramentas, configurações, rotas ou comportamentos refletidos no `README.md`.
- [ ] **`CHANGELOG.md` atualizado**: item registrado na seção correspondente.
- [ ] **Testes automatizados adicionados/atualizados**: cada nova ferramenta ou correção possui teste dedicado (incluindo cobertura de roteamento BYOK, failover e regressão quando aplicável).
- [ ] **Suíte completa verde**: `node --check frontend/js/app.js && ./venv/bin/pytest -v` passou 100%.
- [ ] **Conformidade PT-BR**: código, comentários, funções, variáveis e commits estritamente em Português (PT-BR), sem Portinglês (`tests/test_conformidade_ptbr.py` passando).
- [ ] **Segurança e Zero Segredos**: varredura de segredos do workflow CI (`.github/workflows/testes.yml`) aprovada com `0` ocorrências; nenhuma chave de API, token, caminho pessoal ou `.env` versionado.
