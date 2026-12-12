"""Edição dos PDFs da pasta Ajuizamento na página "Conferir e Preparar petição
inicial" (pedido do Defensor, 27/11/2026): juntar, dividir, extrair páginas,
girar/excluir páginas, comprimir, reordenar — e DESFAZER.

Regras:
  - NADA é apagado. Antes de cada operação, os arquivos afetados vão para
    `<PAJ>/_ajuizamento_historico/<data-hora> <operação>/` com um
    `manifesto.json` (o que entrou, o que saiu, renomes e a conferência de
    antes). "Desfazer" guarda os arquivos criados em `.../desfeito/` e devolve
    os originais — também sem apagar nada.
  - Cada operação é uma TRANSAÇÃO: se algum passo falhar (ex.: arquivo em uso
    pelo Windows), os movimentos já feitos são revertidos — a pasta nunca fica
    pela metade. Arquivo em uso é tentado de novo por alguns segundos.
  - Nomes novos saem no formato aceito pelo e-proc
    (peticao_inicial_service.nome_aceito_eproc) e sem colidir com os demais.
  - A ordem de envio é a ordem do nome (prefixo numérico "NN - "): partes de
    "28 - X" viram "28.1 - …", "28.2 - …"; a junção fica com o número do 1º.
  - Tipos no e-proc dos arquivos novos e exclusões do envio ficam na
    conferência do PAJ (peticao_inicial_conferencia.json).
  - Compressão: mesmos padrões da skill PDF-Comprimir (imagens a 150 dpi,
    JPEG 60, metadados fora; acima de 9 MB, divide por tamanho).
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

import fitz  # PyMuPDF

import config
from services import peticao_inicial_service as pis

LIMITE_MB = 9
LIMITE_BYTES = LIMITE_MB * 1024 * 1024
_PASTA_HIST = "_ajuizamento_historico"
_RE_PREFIXO = re.compile(r"^\s*(\d+(?:\.\d+)*)\s*-\s*(.*)$")


class ErroOperacao(ValueError):
    pass


# ---------------------------------------------------------------- utilidades

def _pasta_paj(paj_norm: str) -> Path:
    return Path(config.PAJS_DIR) / paj_norm


def _pasta_aj(paj_norm: str) -> Path:
    return _pasta_paj(paj_norm) / "Ajuizamento"


def _arq(paj_norm: str, nome: str) -> Path:
    if not nome or "/" in nome or "\\" in nome or nome.startswith("."):
        raise ErroOperacao(f"Nome de arquivo inválido: {nome!r}")
    p = _pasta_aj(paj_norm) / nome
    if not p.is_file():
        raise ErroOperacao(f"Arquivo não encontrado na pasta Ajuizamento: {nome}")
    return p


def separar_prefixo(nome: str) -> tuple[str, str]:
    """'28 - Dossie.pdf' → ('28', 'Dossie'); sem prefixo → ('', stem)."""
    stem = Path(nome).stem
    m = _RE_PREFIXO.match(stem)
    return (m.group(1), m.group(2).strip()) if m else ("", stem.strip())


def _nome_valido(nome: str, ocupados: set[str]) -> str:
    nome = (nome or "").strip()
    if not nome.lower().endswith(".pdf"):
        nome += ".pdf"
    nome = pis.nome_aceito_eproc(nome)
    base, n = Path(nome).stem, 2
    while nome.lower() in ocupados:
        nome = f"{base} {n}.pdf"
        n += 1
    ocupados.add(nome.lower())
    return nome


def _ocupados(paj_norm: str, liberar: list[str] = ()) -> set[str]:
    livres = {n.lower() for n in liberar}
    return {p.name.lower() for p in _pasta_aj(paj_norm).iterdir() if p.name.lower() not in livres}


def _mover(origem: Path, destino: Path) -> None:
    """Renomeia (tudo acontece dentro da pasta do PAJ — mesmo disco). Arquivo em
    uso (Windows: aberto no visualizador, num leitor de PDF…) é tentado de novo
    por ~5 s antes de desistir. NÃO usa shutil.move: quando o rename é
    recusado, ele copia e falha ao apagar a origem, deixando cópia sobrando."""
    if destino.exists():
        raise ErroOperacao(f'Já existe "{destino.name}" — nada foi alterado.')
    for tentativa in range(17):
        try:
            origem.rename(destino)
            return
        except PermissionError:
            if tentativa == 16:
                raise ErroOperacao(f'O arquivo "{origem.name}" está em uso (aberto em outro programa?) — '
                                   "feche-o e tente de novo. Nada foi alterado.") from None
            time.sleep(0.3)


class _Transacao:
    """Registra os movimentos feitos; `reverter()` desfaz na ordem inversa."""

    def __init__(self, pasta_hist: Path):
        self.pasta_hist = pasta_hist
        self.feitos: list[tuple[Path, Path]] = []

    def mover(self, origem: Path, destino: Path) -> None:
        _mover(origem, destino)
        self.feitos.append((origem, destino))

    def reverter(self) -> None:
        for origem, destino in reversed(self.feitos):
            with contextlib.suppress(Exception):
                _mover(destino, origem)
        self.feitos.clear()
        shutil.rmtree(self.pasta_hist, ignore_errors=True)


# ---------------------------------------------------------------- histórico

def _abrir_historico(paj_norm: str, operacao: str, descricao: str) -> tuple[Path, dict]:
    raiz = _pasta_paj(paj_norm) / _PASTA_HIST
    # microssegundos no nome: a ordem das pastas É a ordem das operações (o
    # Desfazer pega a última) — operações no mesmo segundo não se embaralham
    pasta = raiz / f"{datetime.now():%Y-%m-%d %H%M%S-%f} {operacao}"
    pasta.mkdir(parents=True)
    manifesto = {"operacao": operacao, "descricao": descricao,
                 "quando": datetime.now().isoformat(timespec="microseconds"),
                 "originais": [], "criados": [], "renomes": {},
                 "conferencia_antes": pis.ler_conferencia(paj_norm), "desfeito": False}
    return pasta, manifesto


def _fechar_historico(pasta_hist: Path, manifesto: dict) -> None:
    (pasta_hist / "manifesto.json").write_text(json.dumps(manifesto, ensure_ascii=False, indent=1), encoding="utf-8")


def _historicos(paj_norm: str) -> list[tuple[Path, dict]]:
    raiz = _pasta_paj(paj_norm) / _PASTA_HIST
    if not raiz.is_dir():
        return []
    out = []
    for p in sorted((x for x in raiz.iterdir() if x.is_dir()), key=lambda x: x.name):
        try:
            out.append((p, json.loads((p / "manifesto.json").read_text(encoding="utf-8"))))
        except Exception:  # noqa: BLE001
            continue
    return out


def ultima_operacao(paj_norm: str) -> dict | None:
    for _p, m in reversed(_historicos(paj_norm)):
        if not m.get("desfeito"):
            return {"operacao": m["operacao"], "descricao": m.get("descricao", ""), "quando": m.get("quando", "")}
    return None


def _atualizar_conferencia(paj_norm: str, remover: list[str], tipos_novos: dict, excluidos_novos: list[str] = ()) -> None:
    conf = pis.ler_conferencia(paj_norm)
    tipos = {k: v for k, v in conf["tipos"].items() if k not in remover}
    tipos.update({k: v for k, v in tipos_novos.items() if v})
    excl = [n for n in conf["excluidos"] if n not in remover] + list(excluidos_novos)
    pis.gravar_conferencia(paj_norm, excl, tipos)


def _trocar(paj_norm: str, operacao: str, descricao: str, originais: list[Path],
            novos: list[tuple[Path, str]]) -> None:
    """Núcleo transacional: guarda `originais` no histórico e põe os `novos`
    (arquivo temporário já salvo DENTRO da pasta do histórico, nome final) na
    pasta Ajuizamento. Falhou no meio → reverte tudo."""
    pasta_h, man = _abrir_historico(paj_norm, operacao, descricao)
    tx = _Transacao(pasta_h)
    try:
        # os temporários são gerados pelo chamador em `_tmp_dir`; trazidos
        # para o histórico antes, para a reversão os achar no mesmo lugar
        movidos = []
        for tmp, nome in novos:
            dentro = pasta_h / ("__novo__" + nome)
            _mover(tmp, dentro)
            movidos.append((dentro, nome))
        for o in originais:
            tx.mover(o, pasta_h / o.name)
            man["originais"].append(o.name)
        for dentro, nome in movidos:
            tx.mover(dentro, _pasta_aj(paj_norm) / nome)
            man["criados"].append(nome)
        _fechar_historico(pasta_h, man)
    except Exception:
        tx.reverter()
        raise


def _tmp_dir(paj_norm: str) -> Path:
    d = _pasta_paj(paj_norm) / _PASTA_HIST / "_tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _salvar_tmp(paj_norm: str, doc: fitz.Document, nome: str, **opcoes) -> Path:
    destino = _tmp_dir(paj_norm) / f"{datetime.now():%H%M%S%f}-{nome}"
    doc.save(str(destino), garbage=4, deflate=True, **opcoes)
    return destino


# ---------------------------------------------------------------- leitura

def info(paj_norm: str, nome: str) -> dict:
    p = _arq(paj_norm, nome)
    with fitz.open(str(p)) as doc:
        return {"nome": nome, "paginas": doc.page_count, "tamanho": p.stat().st_size}


def miniatura(paj_norm: str, nome: str, pagina: int, largura: int = 160) -> bytes:
    p = _arq(paj_norm, nome)
    with fitz.open(str(p)) as doc:
        if not 0 <= pagina < doc.page_count:
            raise ErroOperacao("Página inexistente.")
        pg = doc[pagina]
        escala = max(0.05, largura / max(1.0, pg.rect.width))
        return pg.get_pixmap(matrix=fitz.Matrix(escala, escala), alpha=False).tobytes("png")


# ---------------------------------------------------------------- operações

def juntar(paj_norm: str, nomes: list[str], novo_nome: str, tipo: str) -> dict:
    if len(nomes) < 2:
        raise ErroOperacao("Marque pelo menos dois arquivos para juntar.")
    arquivos = [_arq(paj_norm, n) for n in nomes]
    destino_nome = _nome_valido(novo_nome or nomes[0], _ocupados(paj_norm, liberar=nomes))
    with fitz.open() as saida:
        for a in arquivos:
            with fitz.open(str(a)) as d:
                saida.insert_pdf(d)
        tmp = _salvar_tmp(paj_norm, saida, destino_nome)
    _trocar(paj_norm, "juntar", f"Juntou {len(nomes)} arquivos em {destino_nome}", arquivos, [(tmp, destino_nome)])
    _atualizar_conferencia(paj_norm, nomes, {destino_nome: tipo})
    tam = (_pasta_aj(paj_norm) / destino_nome).stat().st_size
    return {"criados": [destino_nome], "tamanho": tam, "acima_limite": tam > LIMITE_BYTES}


def repartir(paj_norm: str, nome: str, partes: list[dict], operacao: str = "dividir") -> dict:
    """Troca `nome` por N arquivos. `partes` = [{paginas: [0-based], nome, tipo}]
    e as páginas das partes têm de cobrir o original inteiro, sem repetir
    (Dividir e Extrair páginas usam isto; nenhuma página se perde)."""
    origem = _arq(paj_norm, nome)
    with fitz.open(str(origem)) as doc:
        total = doc.page_count
        todas = sorted(p for parte in partes for p in parte.get("paginas") or [])
        if len(partes) < 2 or any(not parte.get("paginas") for parte in partes):
            raise ErroOperacao("Cada parte precisa de ao menos uma página, e são precisas duas partes ou mais.")
        if todas != list(range(total)):
            raise ErroOperacao("As partes têm de cobrir todas as páginas do arquivo, sem repetir.")
        ocupados = _ocupados(paj_norm, liberar=[nome])
        nomes_finais = [_nome_valido(parte.get("nome") or nome, ocupados) for parte in partes]
        novos = []
        for parte, nn in zip(partes, nomes_finais):
            with fitz.open() as novo:
                for pg in parte["paginas"]:
                    novo.insert_pdf(doc, from_page=pg, to_page=pg)
                novos.append((_salvar_tmp(paj_norm, novo, nn), nn))
    excluido_antes = nome in pis.ler_conferencia(paj_norm)["excluidos"]
    _trocar(paj_norm, operacao,
            f"{'Dividiu' if operacao == 'dividir' else 'Extraiu páginas de'} {nome} em {len(partes)} arquivos",
            [origem], novos)
    _atualizar_conferencia(paj_norm, [nome], {nn: parte.get("tipo") or "" for parte, nn in zip(partes, nomes_finais)},
                           excluidos_novos=nomes_finais if excluido_antes else [])
    return {"criados": nomes_finais}


def copiar_paginas(paj_norm: str, nome: str, paginas: list[int], novo_nome: str, tipo: str) -> dict:
    """Cria um documento NOVO com as `paginas` (0-based, na ordem dada) de
    `nome`, sem alterar o original (ex.: 2 páginas do processo administrativo
    para o ajuizamento — Defensor, 11/12/2026). Desfazer remove o novo."""
    origem = _arq(paj_norm, nome)
    try:
        sel = list(dict.fromkeys(int(p) for p in paginas or []))
    except (TypeError, ValueError):
        raise ErroOperacao("Páginas inválidas.") from None
    if not sel:
        raise ErroOperacao("Marque ao menos uma página para o documento novo.")
    destino_nome = _nome_valido(novo_nome or nome, _ocupados(paj_norm))
    with fitz.open(str(origem)) as doc:
        if any(not 0 <= p < doc.page_count for p in sel):
            raise ErroOperacao("Página inexistente no documento de origem.")
        with fitz.open() as novo:
            for pg in sel:
                novo.insert_pdf(doc, from_page=pg, to_page=pg)
            tmp = _salvar_tmp(paj_norm, novo, destino_nome)
    _trocar(paj_norm, "copiar", f"Copiou {len(sel)} página(s) de {nome} para {destino_nome}", [], [(tmp, destino_nome)])
    _atualizar_conferencia(paj_norm, [], {destino_nome: tipo})
    tam = (_pasta_aj(paj_norm) / destino_nome).stat().st_size
    return {"criados": [destino_nome], "tamanho": tam, "acima_limite": tam > LIMITE_BYTES}


def editar_paginas(paj_norm: str, nome: str, rotacoes: dict, excluir: list[int]) -> dict:
    """Gira (graus por página, múltiplos de 90) e/ou exclui páginas, no próprio
    arquivo (o original vai para o histórico)."""
    origem = _arq(paj_norm, nome)
    excluir = sorted({int(p) for p in excluir or []})
    rot = {int(k): int(v) % 360 for k, v in (rotacoes or {}).items() if int(v) % 360}
    if not excluir and not rot:
        raise ErroOperacao("Nenhuma página girada ou marcada para excluir.")
    if any(v % 90 for v in rot.values()):
        raise ErroOperacao("Rotação deve ser múltipla de 90°.")
    with fitz.open(str(origem)) as doc:
        if len(excluir) >= doc.page_count:
            raise ErroOperacao("Não dá para excluir todas as páginas — tire o arquivo do ajuizamento em vez disso.")
        for p, g in rot.items():
            if 0 <= p < doc.page_count:
                doc[p].set_rotation((doc[p].rotation + g) % 360)
        if excluir:
            doc.delete_pages(excluir)
        tmp = _salvar_tmp(paj_norm, doc, nome)
    desc = ", ".join(x for x in (f"{len(rot)} página(s) girada(s)" if rot else "",
                                 f"{len(excluir)} página(s) excluída(s)" if excluir else "") if x)
    _trocar(paj_norm, "paginas", f"{nome}: {desc}", [origem], [(tmp, nome)])
    return {"criados": [nome]}


def comprimir(paj_norm: str, nome: str, dividir_se_preciso: bool = True) -> dict:
    origem = _arq(paj_norm, nome)
    antes = origem.stat().st_size
    with fitz.open(str(origem)) as doc:
        doc.rewrite_images(dpi_threshold=160, dpi_target=150, quality=60, lossy=True, lossless=True,
                           bitonal=True, color=True, gray=True)
        doc.set_metadata({})
        tmp = _salvar_tmp(paj_norm, doc, nome, clean=True)
    depois = tmp.stat().st_size
    if depois >= antes:
        tmp.unlink()
        comprimido, depois = False, antes
    else:
        _trocar(paj_norm, "comprimir", f"Comprimiu {nome} ({antes // 1024} KB → {depois // 1024} KB)", [origem], [(tmp, nome)])
        comprimido = True
    res = {"criados": [nome], "antes": antes, "depois": depois, "comprimido": comprimido, "dividido": False}
    if depois > LIMITE_BYTES and dividir_se_preciso:
        partes = _partes_por_tamanho(origem)
        if len(partes) > 1:
            tipo = pis.ler_conferencia(paj_norm)["tipos"].get(nome, "")
            pref, resto = separar_prefixo(nome)
            r = repartir(paj_norm, nome, [{"paginas": pp, "tipo": tipo,
                                          "nome": (f"{pref}.{i} - {resto} - parte {i}" if pref else f"{resto} - parte {i}")}
                                         for i, pp in enumerate(partes, 1)], operacao="dividir")
            res.update(criados=r["criados"], dividido=True)
    return res


def _partes_por_tamanho(arquivo: Path) -> list[list[int]]:
    """Agrupa páginas em blocos que, salvos, fiquem abaixo de LIMITE_BYTES."""
    with fitz.open(str(arquivo)) as doc:
        partes, atual = [], []

        def tamanho(pgs):
            with fitz.open() as d:
                d.insert_pdf(doc, from_page=pgs[0], to_page=pgs[-1])
                return len(d.tobytes(garbage=4, deflate=True))

        for p in range(doc.page_count):
            tentativa = atual + [p]
            if atual and tamanho(tentativa) > LIMITE_BYTES * 0.95:
                partes.append(atual)
                atual = [p]
            else:
                atual = tentativa
        if atual:
            partes.append(atual)
    return partes


# "Documentos a verificar" (07/12/2026): marcador no NOME do arquivo, o mesmo
# que a skill de organização já usa ("17 - VERIFICAR HISCRE ..."). Anexos do
# ajuizamento: "NN - nome" (00, 01, 02... = ordem de envio). A verificar:
# "VERIFICAR - nome" (sem número; não vão para o e-proc).
_RE_VERIFICAR = re.compile(r"^\s*(?:\d+(?:\.\d+)*\s*-\s*)?VERIFICAR\b\s*-?\s*")


def e_verificar(nome: str) -> bool:
    return bool(_RE_VERIFICAR.match(Path(nome).stem))


def nome_base(nome: str) -> str:
    """'17 - VERIFICAR - HISCRE.pdf' / '03 - HISCRE.pdf' → 'HISCRE'."""
    stem = Path(nome).stem
    m = _RE_VERIFICAR.match(stem)
    if m:
        return stem[m.end():].strip(" -") or stem
    return separar_prefixo(nome)[1]


def e_peticao_inicial(nome: str) -> bool:
    n = re.sub(r"[_\s]+", " ", pis._norm(nome_base(nome)))
    return bool(re.search(r"peticao ?inicial", n)) and not re.search(r"acao de|autos|interdicao|processo", n)


def organizar(paj_norm: str, anexos: list[str], verificar: list[str]) -> dict:
    """Renomeia a pasta Ajuizamento de uma vez: `anexos` (na ordem) viram
    "00 - nome", "01 - nome"...; `verificar` vira "VERIFICAR - nome". A
    petição inicial fica sempre em 00. As duas listas juntas têm de conter
    todos os PDFs da pasta. Transacional, com histórico (Desfazer)."""
    pasta = _pasta_aj(paj_norm)
    atuais = sorted(p.name for p in pasta.glob("*.pdf"))
    if sorted(list(anexos) + list(verificar)) != atuais or len(set(anexos) | set(verificar)) != len(atuais):
        raise ErroOperacao("A lista de documentos não confere com os arquivos da pasta — recarregue a página.")
    anexos = list(anexos)
    pi = [n for n in anexos if e_peticao_inicial(n)]
    if pi:  # petição inicial fixa no topo
        anexos = pi[:1] + [n for n in anexos if n != pi[0]]
    largura = max(2, len(str(max(len(anexos) - 1, 0))))
    alvo = {}
    for i, nome in enumerate(anexos):
        alvo[nome] = f"{i:0{largura}d} - {nome_base(nome)}.pdf"
    for nome in verificar:
        alvo[nome] = f"VERIFICAR - {nome_base(nome)}.pdf"
    ocupados = {p.name.lower() for p in pasta.iterdir() if p.name not in alvo}
    renomes = {}
    for nome in list(anexos) + list(verificar):
        novo = _nome_valido(alvo[nome], ocupados)
        if novo != nome:
            renomes[nome] = novo
    if not renomes:
        return {"renomes": {}}
    n_inc = sum(1 for n in anexos if e_verificar(n))
    n_exc = sum(1 for n in verificar if not e_verificar(n))
    partes = [f"{n_inc} incluído(s) no ajuizamento" if n_inc else "",
              f"{n_exc} movido(s) para verificar" if n_exc else ""]
    desc = "Organizou os documentos: " + (", ".join(x for x in partes if x) or "nova ordem dos anexos")
    pasta_h, man = _abrir_historico(paj_norm, "organizar", desc)
    tx = _Transacao(pasta_h)
    try:
        temporarios = {}
        for antigo in renomes:  # 2 fases: evita colisão entre nomes antigos e novos
            t = pasta / f"__org__{len(temporarios)}.pdf"
            tx.mover(pasta / antigo, t)
            temporarios[antigo] = t
        for antigo, novo in renomes.items():
            tx.mover(temporarios[antigo], pasta / novo)
        man["renomes"] = {novo: antigo for antigo, novo in renomes.items()}
        _fechar_historico(pasta_h, man)
    except Exception:
        tx.reverter()
        raise
    conf = pis.ler_conferencia(paj_norm)
    # a exclusão agora é o próprio marcador VERIFICAR no nome — a lista
    # antiga de excluídos é zerada para o que foi organizado aqui
    pis.gravar_conferencia(paj_norm, [renomes.get(n, n) for n in conf["excluidos"] if n not in alvo],
                           {renomes.get(k, k): v for k, v in conf["tipos"].items()})
    return {"renomes": renomes}


def reordenar(paj_norm: str, ordem: list[str]) -> dict:
    """Compatibilidade: nova ordem com os "VERIFICAR" mantidos à parte."""
    return organizar(paj_norm, [n for n in ordem if not e_verificar(n)], [n for n in ordem if e_verificar(n)])


def desfazer(paj_norm: str) -> dict:
    pendentes = [(p, m) for p, m in _historicos(paj_norm) if not m.get("desfeito")]
    if not pendentes:
        raise ErroOperacao("Não há operação para desfazer.")
    pasta_h, man = pendentes[-1]
    pasta = _pasta_aj(paj_norm)
    tx = _Transacao(pasta_h)
    try:
        if man["operacao"] in ("reordenar", "organizar"):
            if any(not (pasta / novo).exists() for novo in man["renomes"]):
                raise ErroOperacao("Os arquivos mudaram depois da reordenação — não dá para desfazer automaticamente.")
            temporarios = {}
            for novo in man["renomes"]:
                t = pasta / f"__desf__{len(temporarios)}.pdf"
                tx.mover(pasta / novo, t)
                temporarios[novo] = t
            for novo, antigo in man["renomes"].items():
                tx.mover(temporarios[novo], pasta / antigo)
        else:
            faltando = [n for n in man["criados"] if not (pasta / n).exists()]
            if faltando:
                raise ErroOperacao("Arquivo(s) criado(s) pela operação não estão mais na pasta: " + ", ".join(faltando))
            colisao = [n for n in man["originais"] if (pasta / n).exists() and n not in man["criados"]]
            if colisao:
                raise ErroOperacao("Já existe arquivo com o nome do original: " + ", ".join(colisao))
            guarda = pasta_h / "desfeito"
            guarda.mkdir(exist_ok=True)
            for n in man["criados"]:
                tx.mover(pasta / n, guarda / n)
            for n in man["originais"]:
                tx.mover(pasta_h / n, pasta / n)
    except Exception:
        # reverte os movimentos, mas a pasta do histórico tem de ficar
        for origem, destino in reversed(tx.feitos):
            with contextlib.suppress(Exception):
                _mover(destino, origem)
        raise
    antes = man.get("conferencia_antes") or {}
    pis.gravar_conferencia(paj_norm, antes.get("excluidos") or [], antes.get("tipos") or {})
    man["desfeito"] = True
    man["desfeito_em"] = datetime.now().isoformat(timespec="seconds")
    _fechar_historico(pasta_h, man)
    return {"desfeito": man.get("descricao", man["operacao"])}
