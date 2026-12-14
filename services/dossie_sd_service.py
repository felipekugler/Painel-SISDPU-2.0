"""Botão "Dossiê Seguro-Desemprego Web" (menu Consultas da página do PAJ) —
gera, por automação direta (sem IA), os dossiês das skills
/SD-DossieVinculos, /SD-DossieRequerimentos ou ambos (/SD-Dossies) e salva o(s)
PDF(s) na subpasta `Seguro Desemprego Web/` da pasta do PAJ (pedido do usuário,
2026-10-02 — separada da `Arquivos/` padrão, como a `Arquivos SAT/`; nome
"Seguro Desemprego Web" pedido em 2026-10-06, antes "Arquivos SD Web").

ONE-CLICK: CPF e nome vêm do `metadata.json`. Fluxo (ver `ingestao.sd_client`):
  1. Abre o Chromium próprio do SD e loga no GERID do MTE com as credenciais do
     SAT (cofre) + 2FA pela seed do SAT.
  2. Roda o(s) coletor(es) JS da skill na aba logada (Vínculos, depois
     Requerimentos — a sessão JSF é uma só, nunca em paralelo). Sessão
     expirada no meio → reloga e repete só a etapa que falhou (1 vez).
  3. Monta o PDF com o montador Python da skill, num subprocesso sem rede
     (`services/_sd_dossie_worker.py`), que também apaga os pacotes JSON.
     "Completo" = UM ÚNICO PDF unificado, com linha do tempo (montador
     `SD-Dossies/sd_dossie_unificado.py`, que recebe os 2 pacotes) — a skill
     SD-Dossies passou a gerar assim em 2026-10-02.
  4. FECHA o navegador ao final, sempre (pedido do usuário, 2026-10-02).
  5. Em sucesso, o front PERGUNTA se junta os PDFs ao SISDPU. Sim → `juntar()`:
     movimentação igual à da juntada do SAT Central (`sat_service`: fase
     "Juntada de documento", anexos como "Documentos do Assistido", sem
     tramitar nem concluir), só com a descrição "Dossiê do Seguro Desemprego
     Web". Roda como task no loop PRINCIPAL do painel (onde vive a sessão do
     SISDPU) — nunca na thread/loop próprio do dossiê.

Job em thread própria, desacoplado da conexão HTTP (sair da página não
cancela); o front só faz polling de `get_status`. Um job por PAJ."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from config import PAJS_DIR
from services import historico, juntada_dossie_service

# etapas = coletas, na ordem (a sessão JSF é uma só); a montagem vem depois,
# com todos os pacotes coletados.
TIPOS = {
    "completo": {"rotulo": "Dossiê Completo", "etapas": ["vinculos", "requerimentos"]},
    "vinculos": {"rotulo": "Dossiê de Vínculos", "etapas": ["vinculos"]},
    "requerimentos": {"rotulo": "Dossiê de Seguro-Desemprego", "etapas": ["requerimentos"]},
}
_ROTULO_ETAPA = {"vinculos": "Dossiê de Vínculos", "requerimentos": "Dossiê de Requerimentos"}

_WORKER = Path(__file__).resolve().parent / "_sd_dossie_worker.py"
SUBPASTA_SD = "Seguro Desemprego Web"  # renomeada de "Arquivos SD Web" em 2026-10-06
MOV_DESCRICAO = "Dossiê do Seguro Desemprego Web"

# {paj_norm: {"status": "running"|"done"|"error", "tipo": ..., "log": [...], "arquivos": [...]}}
_execucoes: dict[str, dict] = {}
_ultimos: dict[str, dict] = {}  # resultado final (em memória) p/ o front ler após o término
_lock = threading.Lock()


def get_status(paj_norm: str) -> dict:
    with _lock:
        sess = _execucoes.get(paj_norm) or _ultimos.get(paj_norm)
        if sess:
            return {k: (list(v) if isinstance(v, list) else v) for k, v in sess.items()}
    return {"status": "idle", "log": [], "arquivos": []}


def _dados_assistido(paj_norm: str) -> tuple[str, str, str]:
    """(cpf, nome, paj_label) do metadata.json."""
    p = PAJS_DIR / paj_norm / "metadata.json"
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return "", "", ""
    raw = meta.get("sisdpu_raw") or {}
    cpf = (raw.get("cpf_assistido") or "").strip()
    if not cpf:
        pf = raw.get("assistidos_pf") or []
        if pf and isinstance(pf[0], dict):
            cpf = (pf[0].get("cpf") or "").strip()
    nome = (meta.get("assistido_caixa") or raw.get("assistido") or "").strip()
    return cpf, nome, (meta.get("paj") or "").strip()


def _cpf_valido(cpf: str) -> bool:
    d = re.sub(r"\D", "", cpf or "")
    if len(d) != 11 or d == d[0] * 11:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        if (soma * 10 % 11) % 10 != int(d[n]):
            return False
    return True


def pessoas(paj_norm: str) -> list[dict]:
    """Pessoas do PAJ com CPF, para escolher de quem é o dossiê (14/12/2026 —
    nem sempre é o assistido: membro da família, representante legal…).
    Assistidos (principal primeiro), representantes legais e as pessoas da
    qualificação conferida; sem CPF repetido."""
    p = PAJS_DIR / paj_norm / "metadata.json"
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    raw = meta.get("sisdpu_raw") or {}
    out: list[dict] = []
    vistos: set[str] = set()

    def add(cpf: str, nome: str, papel: str) -> None:
        d = re.sub(r"\D", "", cpf or "")
        if len(d) != 11 or d in vistos:
            return
        vistos.add(d)
        out.append({"cpf": f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}", "nome": (nome or "").strip(), "papel": papel})

    pf = sorted(raw.get("assistidos_pf") or [], key=lambda a: not a.get("principal"))
    for a in pf:
        add(a.get("cpf"), a.get("nome"), "Assistido" + (" (principal)" if a.get("principal") else ""))
    if not pf:
        add(raw.get("cpf_assistido"), meta.get("assistido_caixa") or raw.get("assistido"), "Assistido (principal)")
    for r in raw.get("representantes_legais") or []:
        rotulo = "Representante legal" + (f" de {r['representado'].strip()}" if (r.get("representado") or "").strip() else "")
        add(r.get("cpf"), r.get("nome"), rotulo)
    with contextlib.suppress(Exception):
        from services import qualificacao_service

        q = qualificacao_service.obter(paj_norm) or {}
        papeis = {"autor": "Autor (qualificação)", "representante": "Representante (qualificação)"}
        for pq in q.get("pessoas") or []:
            add(pq.get("cpf"), pq.get("nome"),
                papeis.get(pq.get("papel"), (pq.get("vinculo") or pq.get("papel") or "Pessoa").capitalize() + " (qualificação)"))
    return out


def _credenciais_sat() -> tuple[str, str]:
    with contextlib.suppress(Exception):
        from services import cofre_service

        creds = cofre_service.get_credenciais("sat")
        if creds:
            return creds
    return "", ""


def _montar(tipo: str, pacotes: list[str], destino: Path, paj: str, nome: str, cpf_fmt: str) -> dict:
    from ingestao import sd_client

    if tipo == "vinculos":
        montador = sd_client.MONTADOR_VINCULOS
        extras = ["--paj", paj, "--nome", nome]
    elif tipo == "requerimentos":
        montador = sd_client.MONTADOR_REQUERIMENTOS
        extras = ["--paj", paj, "--nome", nome, "--cpf", cpf_fmt]
    else:  # completo: pacotes = [vínculos, requerimentos]
        montador = sd_client.MONTADOR_UNIFICADO
        extras = ["--paj", paj, "--nome", nome, "--cpf", cpf_fmt]
    r = subprocess.run([sys.executable, str(_WORKER), str(montador), str(len(pacotes)),
                        str(destino), *extras],
                       input=b"\x00".join(p.encode("utf-8") for p in pacotes),
                       capture_output=True, timeout=1200,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    out = r.stdout.decode("utf-8", errors="replace").strip()
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError((err or out or "falha na montagem do PDF")[-500:])
    linha = next((ln for ln in reversed(out.splitlines()) if ln.strip().startswith("{")), "")
    return json.loads(linha) if linha else {}


async def _executar(paj_norm: str, sess: dict) -> None:
    from ingestao import sd_client

    def log(level: str, msg: str) -> None:
        sess["log"].append({"level": level, "msg": msg,
                            "ts": datetime.now().isoformat(timespec="seconds")})

    cpf, nome, paj_label = _dados_assistido(paj_norm)
    if sess.get("cpf"):  # pessoa escolhida (familiar, representante, terceiro)
        d = re.sub(r"\D", "", sess["cpf"])
        cpf = sess["cpf"]
        nome = sess.get("nome_consultado") or f"CPF {d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    cpf_fmt = sd_client.formatar_cpf(cpf)
    if not cpf_fmt:
        raise RuntimeError("CPF do assistido não encontrado no PAJ.")
    log("info", f"Consultando {nome} (CPF {cpf_fmt}).")
    destino = PAJS_DIR / paj_norm / SUBPASTA_SD
    usuario, senha = _credenciais_sat()
    etapas = TIPOS[sess["tipo"]]["etapas"]

    pw = browser = None
    try:
        pw, browser, page = await sd_client.conectar()
        log("info", "Abrindo o Seguro-Desemprego Web…")
        if not await sd_client.garantir_login(page, usuario, senha, log):
            raise RuntimeError("Login no Seguro-Desemprego Web não concluído (tempo esgotado).")
        log("ok", "Sessão ativa no Seguro-Desemprego Web.")

        pacotes: list[str] = []
        for etapa in etapas:
            rotulo = _ROTULO_ETAPA[etapa]
            coletar = (sd_client.coletar_vinculos if etapa == "vinculos"
                       else sd_client.coletar_requerimentos)
            log("info", f"{rotulo}: coletando dados…")
            try:
                pacote = await coletar(page, cpf_fmt)
            except sd_client.SessaoExpirada:
                log("aviso", f"{rotulo}: sessão expirou — relogando e repetindo…")
                if not await sd_client.garantir_login(page, usuario, senha, log):
                    raise RuntimeError("Sessão expirada e novo login não concluído.")
                pacote = await coletar(page, cpf_fmt)
            pacotes.append(pacote)
            log("ok", f"{rotulo}: dados coletados.")
    finally:
        await sd_client.desconectar(pw, browser)
        with contextlib.suppress(Exception):
            sd_client.fechar_navegador()

    # montagem só depois de fechar o navegador — não precisa mais do site
    log("info", "Montando o PDF…")
    res = await asyncio.to_thread(_montar, sess["tipo"], pacotes, destino,
                                  paj_label, nome, cpf_fmt)
    del pacotes
    arq = Path(res.get("arquivo") or "").name
    if not arq:
        raise RuntimeError("o montador não informou o arquivo gerado")
    sess["arquivos"].append(arq)
    log("ok", f"{sess['rotulo']} salvo em {SUBPASTA_SD}/{arq}")


def iniciar(paj_norm: str, tipo: str, cpf: str = "", nome: str = "") -> dict:
    """`cpf`/`nome` (opcionais): de quem é o dossiê — vazio = assistido
    principal, como antes. Terceiro sem nome usa "CPF 000.000.000-00"."""
    if tipo not in TIPOS:
        return {"ok": False, "erro": "Tipo de dossiê inválido."}
    if not (PAJS_DIR / paj_norm).exists():
        return {"ok": False, "erro": "Pasta do PAJ não encontrada."}
    cpf = (cpf or "").strip()
    if cpf and not _cpf_valido(cpf):
        return {"ok": False, "erro": "CPF inválido — confira os dígitos."}
    with _lock:
        if any(s.get("status") == "running" for s in _execucoes.values()):
            return {"ok": False, "erro": "Já há um Dossiê do Seguro-Desemprego Web sendo gerado "
                                         "(o site só permite uma coleta por vez)."}
        # juntada: None = ainda não perguntado | "dispensada" | "running" | "ok" | "erro"
        sess = {"status": "running", "tipo": tipo, "rotulo": TIPOS[tipo]["rotulo"],
                "log": [], "arquivos": [], "juntada": None,
                "cpf": cpf, "nome_consultado": (nome or "").strip()}
        _execucoes[paj_norm] = sess
        _ultimos.pop(paj_norm, None)

    def _run() -> None:
        try:
            asyncio.run(_executar(paj_norm, sess))
            sess["status"] = "done"
        except Exception as e:  # noqa: BLE001
            sess["status"] = "error"
            sess["erro"] = f"{e}"[:400]
            sess["log"].append({"level": "erro", "msg": sess["erro"],
                                "ts": datetime.now().isoformat(timespec="seconds")})
        with contextlib.suppress(Exception):
            historico.registrar(paj_norm, "dossie_sd", status=sess["status"],
                                resumo=(f"{sess['rotulo']} gerado: " + ", ".join(sess["arquivos"])
                                        if sess["status"] == "done"
                                        else f"{sess['rotulo']}: {sess.get('erro', '')}"))
        time.sleep(1)
        with _lock:
            _ultimos[paj_norm] = sess
            _execucoes.pop(paj_norm, None)

    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True}


# --------------------------------------------------------------------------
# Juntada ao SISDPU (opcional, perguntada ao Defensor após o sucesso)
# --------------------------------------------------------------------------

def _sessao_final(paj_norm: str) -> dict | None:
    with _lock:
        return _ultimos.get(paj_norm)


def dispensar_juntada(paj_norm: str) -> dict:
    return juntada_dossie_service.dispensar(_sessao_final(paj_norm))


# Mantidos como apelidos — outros serviços ainda importam daqui.
_ler_meta = juntada_dossie_service.ler_meta
_id_processo_local = juntada_dossie_service.id_processo_local


def juntar(paj_norm: str) -> dict:
    """Dispara a juntada (rotina única em `juntada_dossie_service`) — chamar
    de uma rota async (loop principal do uvicorn, o da sessão do SISDPU)."""
    sess = _sessao_final(paj_norm)
    if not sess or sess.get("status") != "done":
        return {"ok": False, "erro": "Nenhum dossiê recém-gerado para juntar neste PAJ."}
    return juntada_dossie_service.disparar(
        paj_norm, sess, pasta=PAJS_DIR / paj_norm / SUBPASTA_SD, descricao=MOV_DESCRICAO,
        origem="sd web", atividade="Juntada do Dossiê do Seguro Desemprego Web",
        chave_historico="dossie_sd_juntada")
