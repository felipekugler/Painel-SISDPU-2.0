"""Rotas do item "Dossiê SIBEC" (ver services.dossie_sibec_service)."""

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse, JSONResponse

from services import dossie_sibec_service
from services.paj_service import PajNorm

router = APIRouter()


@router.post("/api/dossie-sibec/iniciar/{paj_norm}")
async def dossie_sibec_iniciar(paj_norm: PajNorm, payload: dict = Body(default={})):
    """Body opcional {cpf, nome}: de quem é a consulta (vazio = assistido principal)."""
    p = payload or {}
    result = dossie_sibec_service.iniciar(paj_norm, p.get("cpf") or "", p.get("nome") or "")
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@router.get("/api/dossie-sibec/status/{paj_norm}")
async def dossie_sibec_status(paj_norm: PajNorm):
    return dossie_sibec_service.get_status(paj_norm)


@router.post("/api/dossie-sibec/juntar/{paj_norm}")
async def dossie_sibec_juntar(paj_norm: PajNorm):
    """Rota async de propósito: a task roda no loop principal (sessão do SISDPU)."""
    result = dossie_sibec_service.juntar(paj_norm)
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


@router.post("/api/dossie-sibec/dispensar-juntada/{paj_norm}")
async def dossie_sibec_dispensar_juntada(paj_norm: PajNorm):
    return dossie_sibec_service.dispensar_juntada(paj_norm)


@router.get("/api/dossie-sibec/arquivo/{paj_norm}")
async def dossie_sibec_arquivo(paj_norm: PajNorm, nome: str):
    """Serve INLINE um PDF de `SIBEC/` — botão "Visualizar" do modal de juntada."""
    p = dossie_sibec_service.caminho_arquivo(paj_norm, nome)
    if not p:
        return JSONResponse({"erro": "arquivo não encontrado"}, status_code=404)
    return FileResponse(str(p), media_type="application/pdf", filename=p.name,
                        content_disposition_type="inline")
