"""Rota da verificação do conector Microsoft 365 (ver services.m365_status_service)."""

from fastapi import APIRouter

from services import m365_status_service

router = APIRouter()


@router.get("/api/m365/status")
async def m365_status():
    return await m365_status_service.verificar()
