"""O conector Microsoft 365 está autenticado para o Claude CLI do painel?

O Login CAIXA (Dossiê CadÚnico V7 e Dossiê SIBEC) lê o código de validação
do e-mail pelo conector "claude.ai Microsoft 365", via `claude -p`
(`services.codigo_email_service`). Quando a autorização vence, o CLI marca o
servidor como "needs-auth" e a leitura falha no meio do login (visto em
14/12/2026). Antes desses dossiês o front pergunta aqui e, se faltar
autorização, mostra um modal com o passo a passo para reautenticar.

Como verifica: abre `claude -p --output-format stream-json --verbose` e lê só
a 1ª linha (evento "system/init", que lista o status de cada servidor MCP);
encerra o processo em seguida — não lê e-mail nenhum. "connected" fica em
cache por 10 minutos."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time

_CACHE_OK_S = 600
_cache: dict = {"em": 0.0, "status": ""}


async def _status_do_cli(timeout_s: float = 60) -> str:
    from services.chat_service import CLAUDE_CMD

    proc = await asyncio.create_subprocess_exec(
        *CLAUDE_CMD, "-p", "--model", "haiku", "--output-format", "stream-json", "--verbose",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        proc.stdin.write("OK".encode())
        await proc.stdin.drain()
        proc.stdin.close()
        fim = time.monotonic() + timeout_s
        while time.monotonic() < fim:
            linha = await asyncio.wait_for(proc.stdout.readline(), timeout=max(1, fim - time.monotonic()))
            if not linha:
                break
            with contextlib.suppress(ValueError):
                ev = json.loads(linha)
                if ev.get("type") == "system" and "mcp_servers" in ev:
                    srv = [s for s in ev["mcp_servers"] if "microsoft 365" in (s.get("name") or "").lower()
                           and s.get("source") == "claudeai"]
                    return (srv[0].get("status") or "desconhecido") if srv else "ausente"
        return "desconhecido"
    finally:
        with contextlib.suppress(Exception):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=5)


async def verificar() -> dict:
    """{"ok": bool, "status": "connected" | "needs-auth" | "ausente" | "desconhecido" | "erro"}.
    Em dúvida (erro, tempo esgotado) devolve ok=True para não travar o dossiê —
    o login continua caindo no modo manual como antes."""
    if _cache["status"] == "connected" and time.monotonic() - _cache["em"] < _CACHE_OK_S:
        return {"ok": True, "status": "connected", "cache": True}
    try:
        status = await _status_do_cli()
    except Exception as e:  # noqa: BLE001
        return {"ok": True, "status": "erro", "detalhe": f"{type(e).__name__}: {e}"[:200]}
    _cache.update(em=time.monotonic(), status=status)
    return {"ok": status not in ("needs-auth", "ausente", "failed"), "status": status}
