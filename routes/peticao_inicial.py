"""Rotas do botão "Preparar Petição Inicial no eproc" (fluxo de benefício por
incapacidade) — ver services.peticao_inicial_service (plano, só leitura) e
ingestao.eproc_peticao_inicial (automação do e-proc).

Pós-ajuizamento (gerenciamento + movimentação "Petição inicial" no SISDPU) NÃO
mora aqui: o front reaproveita os módulos já existentes
(/api/acoes-eproc/gerenciar e o console "Ações no SISDPU" da página do PAJ)."""

import asyncio
import re

from fastapi import APIRouter, Body, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ingestao import eproc_peticao_inicial
from services import peticao_inicial_service
from services.paj_service import PajNorm

router = APIRouter()


@router.get("/paj/{paj_norm}/peticao-inicial", response_class=HTMLResponse)
async def pagina(request: Request, paj_norm: PajNorm):
    """Página própria "Preparar petição inicial" (27/11/2026): o mesmo conteúdo
    do modal + visualizador lateral dos PDFs da pasta Ajuizamento, para conferir,
    reclassificar e tirar documentos do envio sem sair do painel."""
    from services.paj_service import ler_paj
    dados = ler_paj(paj_norm)
    if not dados:
        return RedirectResponse(f"/paj/{paj_norm}")
    template = request.app.state.jinja.get_template("peticao_inicial_pagina.html")
    return HTMLResponse(template.render(request=request, dados=dados, paj_norm=paj_norm,
                                        ambiente=getattr(request.app.state, "ambiente", {})))


@router.post("/api/peticao-inicial/conferencia/{paj_norm}")
async def conferencia(paj_norm: PajNorm, payload: dict = Body(...)):
    """Body: {"excluidos": [nome...], "tipos": {nome: tipo}} — grava o estado
    da conferência (nada é apagado da pasta)."""
    conf = peticao_inicial_service.gravar_conferencia(
        paj_norm, payload.get("excluidos") or [], payload.get("tipos") or {})
    return JSONResponse({"ok": True, "conferencia": conf})


# ---- Edição dos PDFs da pasta Ajuizamento (27/11/2026) — services/ajuizamento_pdf_service

def _estado_arquivos(paj_norm: str) -> dict:
    from services import ajuizamento_pdf_service as pdfs
    renomeados, arquivos = peticao_inicial_service.arquivos_conferidos(paj_norm)
    return {"ok": True, "arquivos": arquivos, "renomeados": renomeados,
            "ultima_operacao": pdfs.ultima_operacao(paj_norm), "limite_bytes": pdfs.LIMITE_BYTES}


@router.get("/api/peticao-inicial/arquivos/{paj_norm}")
async def arquivos(paj_norm: PajNorm):
    return JSONResponse(await asyncio.to_thread(_estado_arquivos, paj_norm))


@router.get("/api/peticao-inicial/pdf/{paj_norm}/info")
async def pdf_info(paj_norm: PajNorm, nome: str):
    from services import ajuizamento_pdf_service as pdfs
    try:
        return JSONResponse({"ok": True, **await asyncio.to_thread(pdfs.info, paj_norm, nome)})
    except pdfs.ErroOperacao as e:
        return JSONResponse({"ok": False, "erro": str(e)}, status_code=400)


@router.get("/api/peticao-inicial/pdf/{paj_norm}/miniatura")
async def pdf_miniatura(paj_norm: PajNorm, nome: str, pagina: int, largura: int = 160):
    from services import ajuizamento_pdf_service as pdfs
    try:
        png = await asyncio.to_thread(pdfs.miniatura, paj_norm, nome, pagina, max(60, min(largura, 1600)))
    except pdfs.ErroOperacao as e:
        return JSONResponse({"ok": False, "erro": str(e)}, status_code=404)
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/api/peticao-inicial/pdf/{paj_norm}/{operacao}")
async def pdf_operacao(paj_norm: PajNorm, operacao: str, payload: dict = Body(default={})):
    """juntar {nomes, nome, tipo} · repartir {nome, partes:[{paginas,nome,tipo}], operacao}
    · paginas {nome, rotacoes:{pag:graus}, excluir:[pag]} · comprimir {nomes, dividir}
    · reordenar {ordem} · desfazer {}. Devolve o resultado + o estado novo dos arquivos."""
    from services import ajuizamento_pdf_service as pdfs
    p = payload or {}

    def executar():
        if operacao == "juntar":
            return pdfs.juntar(paj_norm, p.get("nomes") or [], p.get("nome") or "", p.get("tipo") or "")
        if operacao == "repartir":
            return pdfs.repartir(paj_norm, p.get("nome") or "", p.get("partes") or [],
                                 "extrair" if p.get("operacao") == "extrair" else "dividir")
        if operacao == "copiar":  # documento novo com páginas de outro; original intacto
            return pdfs.copiar_paginas(paj_norm, p.get("nome") or "", p.get("paginas") or [],
                                       p.get("novo_nome") or "", p.get("tipo") or "")
        if operacao == "paginas":
            return pdfs.editar_paginas(paj_norm, p.get("nome") or "", p.get("rotacoes") or {}, p.get("excluir") or [])
        if operacao == "comprimir":
            res = [pdfs.comprimir(paj_norm, n, bool(p.get("dividir", True))) for n in p.get("nomes") or []]
            return {"resultados": res, "criados": [c for r in res for c in r["criados"]]}
        if operacao == "reordenar":
            return pdfs.reordenar(paj_norm, p.get("ordem") or [])
        if operacao == "organizar":
            # anexos (na ordem) + documentos a verificar — 07/12/2026
            return pdfs.organizar(paj_norm, p.get("anexos") or [], p.get("verificar") or [])
        if operacao == "desfazer":
            return pdfs.desfazer(paj_norm)
        raise pdfs.ErroOperacao(f"Operação desconhecida: {operacao}")

    try:
        res = await asyncio.to_thread(executar)
    except pdfs.ErroOperacao as e:
        return JSONResponse({"ok": False, "erro": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "erro": f"{type(e).__name__}: {e}"[:300]}, status_code=500)
    return JSONResponse({"ok": True, "resultado": res, **await asyncio.to_thread(_estado_arquivos, paj_norm)})


@router.get("/api/peticao-inicial/plano/{paj_norm}")
async def plano(paj_norm: PajNorm):
    res = peticao_inicial_service.montar_plano(paj_norm)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@router.post("/api/peticao-inicial/preparar/{paj_norm}")
async def preparar(paj_norm: PajNorm, payload: dict = Body(...)):
    """Body: {"arquivos": [{"caminho": "Ajuizamento/x.pdf", "tipo": "..."}],
    "dados": {...dados do plano, ajustados no modal}}. Para antes de Finalizar."""
    if peticao_inicial_service.inicial_ajuizada(paj_norm) and not payload.get("novo_ajuizamento"):
        return JSONResponse({"ok": False, "erro": "A petição inicial deste PAJ já foi ajuizada — marque \"Trata-se de novo ajuizamento\" para prosseguir."},
                            status_code=400)
    arquivos = payload.get("arquivos") or []
    dados = payload.get("dados") or {}
    if not arquivos:
        return JSONResponse({"ok": False, "erro": "Nenhum arquivo selecionado."}, status_code=400)
    bi = (dados.get("fluxo") or "bi") == "bi"
    faltando = [c for c in (("valor_causa", "nb") if bi else ("valor_causa",)) if not str(dados.get(c) or "").strip()]
    if not (dados.get("autor") or {}).get("cpf"):
        faltando.append("CPF do autor")
    if bi and not dados.get("especialidades"):
        faltando.append("especialidade da perícia")
    if bi and len(re.sub(r"\D", "", (dados.get("autor") or {}).get("telefone") or "")) < 10:
        # o e-proc exige "Telefone do autor" no formulário de BI — sem ele a
        # preparação parava nas Partes, depois de enviar todos os documentos
        faltando.append("telefone do autor")
    rep = dados.get("representante") or {}
    if not bi and rep.get("presente") and len(re.sub(r"\D", "", rep.get("documento") or "")) not in (11, 14):
        faltando.append("CPF/CNPJ do curador")
    sem_tipo = [a.get("caminho", "").split("/")[-1] for a in arquivos if not (a.get("tipo") or "").strip()]
    if sem_tipo:
        faltando.append("tipo de documento de " + ", ".join(sem_tipo))
    if faltando:
        return JSONResponse({"ok": False, "erro": "Campos obrigatórios vazios: " + ", ".join(faltando) + "."},
                            status_code=400)
    try:
        docs = eproc_peticao_inicial.resolver_documentos(paj_norm, arquivos)
    except ValueError as e:
        return JSONResponse({"ok": False, "erro": str(e)}, status_code=400)
    res = await eproc_peticao_inicial.preparar({"documentos": docs, "dados": dados})
    return JSONResponse(res)


@router.get("/api/peticao-inicial/retomavel")
async def retomavel():
    """Há preparação interrompida que dá para retomar? (só olha as abas do e-proc)"""
    try:
        return JSONResponse(await eproc_peticao_inicial.preparacao_interrompida())
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"retomavel": False, "erro": str(e)[:200]})


@router.post("/api/peticao-inicial/retomar/{paj_norm}")
async def retomar(paj_norm: PajNorm, payload: dict = Body(...)):
    """Continua a preparação na aba do e-proc que parou (das Partes em diante,
    05/12/2026). Body: {"dados": {...}} — os mesmos dados do modal. Para antes
    de Finalizar, como o preparar."""
    dados = payload.get("dados") or {}
    if not (dados.get("autor") or {}).get("cpf"):
        return JSONResponse({"ok": False, "erro": "Campos obrigatórios vazios: CPF do autor."}, status_code=400)
    res = await eproc_peticao_inicial.retomar({"dados": dados})
    return JSONResponse(res)


@router.post("/api/peticao-inicial/ajuizar/{paj_norm}")
async def ajuizar(paj_norm: PajNorm, payload: dict = Body(default={})):
    """DISTRIBUI o processo (Finalizar + Confirmar ajuizamento) — irreversível;
    o front só chama depois do clique explícito em "Prosseguir com ajuizamento"."""
    if peticao_inicial_service.inicial_ajuizada(paj_norm) and not payload.get("novo_ajuizamento"):
        return JSONResponse({"ok": False, "erro": "A petição inicial deste PAJ já consta como ajuizada e o novo ajuizamento não foi confirmado — nada foi feito."})
    res = await eproc_peticao_inicial.ajuizar(peticao_inicial_service.nome_autor(paj_norm))
    if res.get("ok"):
        try:
            peticao_inicial_service.registrar_ajuizamento(paj_norm, res)
        except Exception:  # noqa: BLE001 — marcador é conveniência; o ajuizamento já ocorreu
            pass
        from services import historico_painel
        historico_painel.registrar({
            "paj": payload.get("paj_label", ""), "paj_norm": paj_norm,
            "origem": "eproc", "atividade": "Ajuizamento de petição inicial (e-proc)",
            "movimentacao": res.get("classe") or "Petição inicial", "tramitado_para": "",
            "concluido": False,
            "detalhe": f"Processo {res.get('numero')} — chave {res.get('chave')}"[:300],
        })
    return JSONResponse(res)
