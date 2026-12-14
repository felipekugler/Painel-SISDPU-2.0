"""Worker de vida curta que monta o PDF do Dossiê SIBEC FORA do processo do
servidor (mesma medida de `services._cadunico_dossie_worker`).

Entrada (stdin): JSON {"destino": "<.pdf>", "capa": {...}, "dados": {...}}
— `dados` é o que `ingestao.sibec_client.coletar` devolve.

Ordem (pedido do Defensor, 14/12/2026): capa → 1. Histórico cadastral (as 4
abas do modal) → 2. Informações cadastrais da família → 3. Pessoas →
4. Programas sociais → 5. Parcelas → 6. Extrato da folha. A4 deitado (as
tabelas do SIBEC têm até 13 colunas), com marcadores por seção.

Saída: `{"arquivo": "<caminho>", "paginas": N}` no stdout + código 0; em
falha, `ERRO: <mensagem>` em stderr + código 1."""

from __future__ import annotations

import io
import json
import re
import sys
from html import escape
from pathlib import Path

import pymupdf as fitz

_CSS = """
* { font-family: sans-serif; }
body { font-size: 9px; }
h1 { font-size: 18px; margin: 0 0 4px 0; }
h2 { font-size: 13px; margin: 0 0 8px 0; padding-bottom: 3px; border-bottom: 1.5px solid #1f4e79; color: #1f4e79; }
h3 { font-size: 10.5px; margin: 10px 0 4px 0; color: #222; }
h4 { font-size: 9.5px; margin: 6px 0 3px 0; color: #444; }
.sub { font-size: 9.5px; color: #555; margin-bottom: 12px; }
table { border-collapse: collapse; width: 100%; margin-bottom: 6px; }
td, th { border: 0.6px solid #aaa; padding: 2.5px 3.5px; text-align: left; vertical-align: top; font-size: 8.5px; }
th { background: #dde7f0; }
td.k { width: 190px; background: #f3f3f3; font-weight: bold; }
.aviso { background: #eef6fb; border: 0.6px solid #9cc3dd; padding: 4px; margin: 4px 0; font-size: 8.5px; }
.vazio { color: #777; font-style: italic; }
.nota { font-size: 8.5px; color: #555; margin-top: 8px; }
"""

_A4_DEITADO = fitz.paper_rect("a4-l")
_MARGEM = 28


def _html_para_pdf(corpo: str) -> fitz.Document:
    """HTML (pode ocupar várias páginas) → PDF A4 deitado."""
    story = fitz.Story(html=f"<body>{corpo}</body>", user_css=_CSS)
    buf = io.BytesIO()
    escritor = fitz.DocumentWriter(buf)
    area = _A4_DEITADO + (_MARGEM, _MARGEM, -_MARGEM, -_MARGEM)
    mais = True
    while mais:
        dispositivo = escritor.begin_page(_A4_DEITADO)
        mais, _ = story.place(area)
        story.draw(dispositivo)
        escritor.end_page()
    escritor.close()
    return fitz.open(stream=buf.getvalue(), filetype="pdf")


def _tabela(b: dict) -> str:
    cab, linhas = b.get("cab") or [], b.get("linhas") or []
    if not linhas:
        return "<p class='vazio'>Sem registros.</p>"
    h = ["<table>"]
    if any(cab):
        h.append("<tr>" + "".join(f"<th>{escape(c)}</th>" for c in cab) + "</tr>")
    for l in linhas:
        h.append("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in l) + "</tr>")
    h.append("</table>")
    return "".join(h)


def _responsavel(valor: str) -> str:
    """"NIS CPF 21081069149 - NOME DA PESSOA 03576767266" → legível."""
    m = re.match(r"^\s*NIS\s+CPF\s+(\d+)\s*-\s*(.+?)\s+(\d{11})\s*$", valor or "")
    if not m:
        return valor
    cpf = m.group(3)
    return f"{m.group(2)} — NIS {m.group(1)} — CPF {cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}"


def _blocos(blocos: list[dict]) -> str:
    """Blocos da tela na ordem; campos seguidos viram UMA tabela chave/valor."""
    h, campos = [], []

    def soltar_campos():
        if campos:
            h.append("<table>" + "".join(
                f"<tr><td class='k'>{escape(c['rotulo'])}</td><td>{escape(c['valor'] or '—')}</td></tr>"
                for c in campos) + "</table>")
            campos.clear()

    for b in blocos or []:
        t = b.get("tipo")
        if t == "campo":
            valor = _responsavel(b.get("valor", "")) if b.get("rotulo") == "Responsável Familiar" else b.get("valor", "")
            campos.append({"rotulo": b.get("rotulo", ""), "valor": valor})
            continue
        soltar_campos()
        if t == "tabela":
            h.append(_tabela(b))
        elif t == "titulo":
            h.append(f"<h4>{escape(b.get('texto', ''))}</h4>")
        elif t == "aviso":
            h.append(f"<div class='aviso'>{escape(b.get('texto', ''))}</div>")
        elif t == "texto":
            h.append(f"<p>{escape(b.get('texto', ''))}</p>")
    soltar_campos()
    return "".join(h) or "<p class='vazio'>Tela sem conteúdo.</p>"


def _aba(dados: dict, nome: str) -> dict:
    return next((a for a in dados.get("abas") or [] if a.get("aba") == nome), {})


def _secoes(dados: dict) -> list[tuple[str, str]]:
    s = []
    hist = ["<h2>1. Histórico cadastral da família</h2>"]
    for h in dados.get("historico") or []:
        cont = f" <span class='sub'>({escape(h['contagem'])})</span>" if h.get("contagem") else ""
        hist.append(f"<h3>{escape(h.get('aba', ''))}{cont}</h3>")
        hist.append(_blocos(h.get("blocos")) if not h.get("erro") else f"<p class='vazio'>{escape(h['erro'])}</p>")
    if not dados.get("historico"):
        hist.append("<p class='vazio'>Histórico cadastral não disponível.</p>")
    s.append(("1. Histórico cadastral da família", "".join(hist)))

    s.append(("2. Informações cadastrais da família",
              "<h2>2. Informações cadastrais da família</h2>" + _blocos(dados.get("cabecalho"))))

    s.append(("3. Pessoas", "<h2>3. Pessoas</h2>" + _blocos(_aba(dados, "PESSOAS").get("blocos"))))

    def por_programa(titulo: str, aba: dict) -> str:
        h = [f"<h2>{escape(titulo)}</h2>"]
        h += [f"<div class='aviso'>{escape(a.get('texto', ''))}</div>" for a in aba.get("avisos") or []]
        progs = aba.get("programas")
        if progs is None:
            h.append(_blocos(aba.get("blocos")))
        elif not progs:
            h.append("<p class='vazio'>Nenhum programa listado.</p>")
        for p in progs or []:
            h.append(f"<h3>{escape(p.get('nome', ''))}</h3>{_blocos(p.get('blocos'))}")
        return "".join(h)

    s.append(("4. Programas sociais", por_programa("4. Programas sociais", _aba(dados, "PROGRAMAS SOCIAIS"))))
    s.append(("5. Parcelas", por_programa("5. Parcelas", _aba(dados, "PARCELAS"))))
    s.append(("6. Extrato da folha", "<h2>6. Extrato da folha</h2>"
              + _blocos(_aba(dados, "EXTRATO DA FOLHA").get("blocos"))))
    return s


def _capa(capa: dict, sumario: list[tuple[str, int]]) -> str:
    def linha(k, v):
        return f"<tr><td class='k'>{escape(k)}</td><td>{escape(v or '—')}</td></tr>"

    h = [f"<h1>{escape(capa.get('titulo') or 'Dossiê SIBEC')}</h1>",
         "<div class='sub'>Telas do SIBEC — Sistema de Benefícios ao Cidadão (CAIXA — "
         f"beneficiossociais.caixa.gov.br), consultadas em {escape(capa.get('emitido_em', ''))}</div>",
         "<h3>Identificação</h3><table>",
         linha("PAJ", capa.get("paj", "")),
         linha("Pessoa consultada", capa.get("nome", "")),
         linha("CPF consultado", capa.get("cpf", "")),
         linha("Código familiar", capa.get("codigo_familiar", "")),
         "</table><h3>Conteúdo</h3><table><tr><th>Seção</th><th>Página</th></tr>"]
    h += [f"<tr><td>{escape(t)}</td><td>{p}</td></tr>" for t, p in sumario]
    h.append("</table>")
    for a in capa.get("avisos") or []:
        h.append(f"<div class='nota'>⚠ {escape(a)}</div>")
    return "".join(h)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        cab = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        dados, capa = cab["dados"], cab.get("capa") or {}
        partes = [(t, _html_para_pdf(html)) for t, html in _secoes(dados)]
        # capa ocupa 1 página (a montagem confere abaixo)
        sumario, pag = [], 2
        for titulo, d in partes:
            sumario.append((titulo, pag))
            pag += d.page_count
        doc_capa = _html_para_pdf(_capa(capa, sumario))
        if doc_capa.page_count != 1:  # capa maior que 1 página: renumera
            desloc = doc_capa.page_count - 1
            sumario = [(t, p + desloc) for t, p in sumario]
            doc_capa = _html_para_pdf(_capa(capa, sumario))
        saida = fitz.open()
        saida.insert_pdf(doc_capa)
        toc = [[1, "Capa e conteúdo", 1]]
        for (titulo, d), (_t, inicio) in zip(partes, sumario):
            saida.insert_pdf(d)
            toc.append([1, titulo, inicio])
        saida.set_toc(toc)
        destino = Path(cab["destino"])
        destino.parent.mkdir(parents=True, exist_ok=True)
        saida.save(str(destino), garbage=3, deflate=True)
        print(json.dumps({"arquivo": str(destino), "paginas": saida.page_count}, ensure_ascii=False))
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"ERRO: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
