"""Item "Dossiê SIBEC" (menu Consultas da página do PAJ) — pedido do Defensor
em 14/12/2026: o CadÚnico ganhou um segundo sistema de consulta, o SIBEC
(Sistema de Benefícios ao Cidadão, CAIXA), e o dossiê dele fica ao lado do
"Dossiê CadÚnico V7".

Fluxo (ver `ingestao.sibec_client`): abre o SIBEC numa aba do navegador do
CadÚnico V7 (mesmo Login CAIXA, automático pelo cofre "cadunico"), busca a
família pelo CPF da pessoa escolhida — assistido, representante legal, pessoa
da qualificação ou terceiro (mesma janela de escolha do Dossiê
Seguro-Desemprego) — e lê as telas. O PDF (`_sibec_dossie_worker.py`, em
subprocesso) traz o HISTÓRICO CADASTRAL PRIMEIRO e depois informações da
família, pessoas, programas sociais, parcelas e extrato da folha. Salvo em
`SIBEC/` do PAJ; em sucesso o front pergunta se junta ao SISDPU (mesma rotina
dos demais dossiês, descrição "Dossiê do SIBEC").

Só CONSULTA: a automação nunca aciona as ações de escrita do SIBEC."""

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
from services.dossie_sd_service import _cpf_valido, _dados_assistido

SUBPASTA = "SIBEC"
ROTULO = "Dossiê SIBEC"
MOV_DESCRICAO = "Dossiê do SIBEC"
_WORKER = Path(__file__).resolve().parent / "_sibec_dossie_worker.py"

_execucoes: dict[str, dict] = {}
_ultimos: dict[str, dict] = {}
_lock = threading.Lock()


def get_status(paj_norm: str) -> dict:
    with _lock:
        sess = _execucoes.get(paj_norm) or _ultimos.get(paj_norm)
        if sess:
            return {k: (list(v) if isinstance(v, list) else v) for k, v in sess.items()}
    return {"status": "idle", "log": [], "arquivos": []}


def caminho_arquivo(paj_norm: str, nome: str) -> Path | None:
    base = Path(nome or "").name  # anti path-traversal
    p = PAJS_DIR / paj_norm / SUBPASTA / base
    return p if base.lower().endswith(".pdf") and p.is_file() else None


def _cpf_fmt(cpf: str) -> str:
    d = re.sub(r"\D", "", cpf or "")
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}" if len(d) == 11 else ""


def _nome_arquivo(codigo_familiar: str, nome: str) -> str:
    limpo = re.sub(r'[<>:"/\\|?*]+', " ", nome or "").strip()
    return re.sub(r"\s+", " ", f"Dossiê SIBEC - Família {codigo_familiar} - {limpo} - "
                               f"{datetime.now():%Y-%m-%d}.pdf")


def _montar(cab: dict) -> dict:
    r = subprocess.run([sys.executable, str(_WORKER)],
                       input=json.dumps(cab, ensure_ascii=False).encode("utf-8"),
                       capture_output=True, timeout=600,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    out = r.stdout.decode("utf-8", errors="replace").strip()
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError((err or out or "falha na montagem do PDF")[-500:])
    linha = next((ln for ln in reversed(out.splitlines()) if ln.strip().startswith("{")), "")
    return json.loads(linha) if linha else {}


def _cadunico_rodando() -> bool:
    with contextlib.suppress(Exception):
        from services import dossie_cadunico_service as dc

        with dc._lock:
            return any(s.get("status") == "running" for s in dc._execucoes.values())
    return False


async def _executar(paj_norm: str, sess: dict) -> None:
    from ingestao import cadunico_client as cad
    from ingestao import sibec_client as sibec

    def log(level: str, msg: str) -> None:
        sess["log"].append({"level": level, "msg": msg,
                            "ts": datetime.now().isoformat(timespec="seconds")})

    cpf_ass, nome_ass, paj_label = _dados_assistido(paj_norm)
    cpf = sess.get("cpf") or cpf_ass
    nome = sess.get("nome_consultado") or (nome_ass if not sess.get("cpf") else f"CPF {_cpf_fmt(cpf)}")
    cpf_fmt = _cpf_fmt(cpf)
    if not cpf_fmt:
        raise RuntimeError("CPF do assistido não encontrado no PAJ.")
    log("info", f"Consultando {nome} (CPF {cpf_fmt}).")

    ja_aberto = cad._porta_aberta(cad._CDP_PORT)  # navegador do CadÚnico já estava aberto?
    pw = browser = spage = None
    try:
        pw, browser, page = await cad.conectar()
        spage = await sibec.abrir_aba_sibec(page.context)
        log("info", "Abrindo o SIBEC…")
        if not await sibec.garantir_login(spage, log):
            raise RuntimeError("Login no SIBEC não concluído (tempo esgotado).")
        sess["aguardando_login"] = False
        log("ok", "Sessão ativa no SIBEC.")
        dados = await sibec.coletar(spage, cpf_fmt, log)
    except sibec.SibecErro as e:
        raise RuntimeError(str(e)) from None
    finally:
        if spage is not None:
            with contextlib.suppress(Exception):
                await spage.close()
        await cad.desconectar(pw, browser)
        # fecha a janela só se ela foi aberta para este dossiê e nenhum
        # Dossiê CadÚnico V7 está usando
        if browser is not None and not ja_aberto and not _cadunico_rodando():
            await asyncio.to_thread(cad.fechar_navegador)

    cod = next((c.get("valor") for c in dados.get("cabecalho") or [] if c.get("rotulo") == "Código Familiar"), "") or "?"
    log("info", f"Família {cod}: montando o PDF…")
    destino = PAJS_DIR / paj_norm / SUBPASTA / _nome_arquivo(cod, nome)
    capa = {"titulo": "Dossiê SIBEC — Sistema de Benefícios ao Cidadão", "paj": paj_label, "nome": nome,
            "cpf": cpf_fmt, "codigo_familiar": cod, "emitido_em": datetime.now().strftime("%d/%m/%Y %H:%M")}
    res = await asyncio.to_thread(_montar, {"destino": str(destino), "capa": capa, "dados": dados})
    arq = Path(res.get("arquivo") or "").name
    if not arq:
        raise RuntimeError("o montador não informou o arquivo gerado")
    sess["arquivos"].append(arq)
    log("ok", f"Dossiê salvo em {SUBPASTA}/{arq}")


def iniciar(paj_norm: str, cpf: str = "", nome: str = "") -> dict:
    """`cpf`/`nome` (opcionais): de quem é a consulta — vazio = assistido principal."""
    if not (PAJS_DIR / paj_norm).exists():
        return {"ok": False, "erro": "Pasta do PAJ não encontrada."}
    cpf = (cpf or "").strip()
    if cpf and not _cpf_valido(cpf):
        return {"ok": False, "erro": "CPF inválido — confira os dígitos."}
    if _cadunico_rodando():
        return {"ok": False, "erro": "Há um Dossiê CadÚnico V7 sendo gerado — o SIBEC usa a mesma janela; "
                                     "aguarde ele terminar."}
    with _lock:
        if any(s.get("status") == "running" for s in _execucoes.values()):
            return {"ok": False, "erro": "Já há um Dossiê SIBEC sendo gerado (uma consulta por vez)."}
        sess = {"status": "running", "tipo": "completo", "rotulo": ROTULO, "mov_descricao": MOV_DESCRICAO,
                "log": [], "arquivos": [], "juntada": None, "aguardando_login": True,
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
        sess["aguardando_login"] = False
        with contextlib.suppress(Exception):
            historico.registrar(paj_norm, "dossie_sibec", status=sess["status"],
                                resumo=(f"{ROTULO} gerado: " + ", ".join(sess["arquivos"])
                                        if sess["status"] == "done" else f"{ROTULO}: {sess.get('erro', '')}"))
        time.sleep(1)
        with _lock:
            _ultimos[paj_norm] = sess
            _execucoes.pop(paj_norm, None)

    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True}


def _sessao_final(paj_norm: str) -> dict | None:
    with _lock:
        return _ultimos.get(paj_norm)


def dispensar_juntada(paj_norm: str) -> dict:
    return juntada_dossie_service.dispensar(_sessao_final(paj_norm))


def juntar(paj_norm: str) -> dict:
    """Juntada ao SISDPU — chamar de rota async (loop principal do uvicorn)."""
    sess = _sessao_final(paj_norm)
    if not sess or sess.get("status") != "done":
        return {"ok": False, "erro": "Nenhum dossiê recém-gerado para juntar neste PAJ."}
    return juntada_dossie_service.disparar(
        paj_norm, sess, pasta=PAJS_DIR / paj_norm / SUBPASTA, descricao=MOV_DESCRICAO,
        origem="sibec", atividade=f"Juntada: {MOV_DESCRICAO}", chave_historico="dossie_sibec_juntada")
