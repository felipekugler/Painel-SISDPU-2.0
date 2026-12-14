"""SIBEC — Sistema de Benefícios ao Cidadão (CAIXA), só CONSULTA.

Usado pelo "Dossiê SIBEC" (services/dossie_sibec_service.py), pedido do
Defensor em 14/12/2026 — o CadÚnico ganhou um segundo sistema de consulta
(o antigo item passou a se chamar "Dossiê CadÚnico V7").

Roda no MESMO navegador do CadÚnico V7 (`ingestao.cadunico_client`: perfil
`_cadunico_profile`, porta CDP própria), numa aba só do SIBEC: o login é o
mesmo Login CAIXA (Keycloak em login.caixa.gov.br), feito automaticamente pelo
cofre "cadunico" quando a sessão não existe.

A aplicação é AngularJS e as telas são lidas COMO APARECEM (blocos de título,
campo, tabela e aviso, na ordem da tela) — mapeado ao vivo em 14/12/2026:
  Consultar Família (#/localizarFamilia, campo #cpf, botão "Buscar Família")
  → Detalhar Família (#/detalharFamilia): cabeçalho "Informações cadastrais da
  família" (LABEL + valor), botão "Histórico cadastral" (modal com as abas
  Histórico Cadastral / Marcas Cadastrais / Marcas de Membros / Pendências
  Cadastrais, cada uma com "Resultados por Página") e as abas PROGRAMAS
  SOCIAIS / PESSOAS / PARCELAS / EXTRATO DA FOLHA (programas em
  `ul.nav-stacked > li > a`, que abrem o detalhe ao clicar).

NUNCA clica em ações de escrita do SIBEC ("Liberar ações e pendências",
restrições, manutenção de benefício): só abas, programas e o histórico."""

from __future__ import annotations

import asyncio
import contextlib
import time

SIBEC_URL = "https://www.beneficiossociais.caixa.gov.br/sibec2/sisgrSibec#/principal"
_HOST = "beneficiossociais.caixa.gov.br"

ABAS = ["PROGRAMAS SOCIAIS", "PESSOAS", "PARCELAS", "EXTRATO DA FOLHA"]
ABAS_HISTORICO = ["Histórico Cadastral", "Marcas Cadastrais", "Marcas de Membros", "Pendências Cadastrais"]


class SibecErro(Exception):
    pass


# Leitor genérico de tela: blocos {tipo: titulo|campo|tabela|aviso} na ordem.
# Vem como FUNÇÃO sem argumento: passado como expressão, o Playwright tratava o
# valor da atribuição (a própria arrow function) como função e a chamava sem
# raiz — "Cannot read properties of null" (1º teste real, 14/12/2026).
_JS_EXTRATOR = r"""() => {
window.__sibecExtrair = (root) => {
  if (!root) return [];
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const limpa = s => (s || '').replace(/\s+/g, ' ').trim();
  const blocos = [];
  const walk = (el) => {
    if (!el || !vis(el) || /^(SCRIPT|STYLE|SELECT|BUTTON|INPUT)$/.test(el.tagName)) return;
    const tag = el.tagName, cls = String(el.className || '');
    if (tag === 'TABLE') {
      const trsH = [...el.querySelectorAll(':scope > thead > tr')].filter(vis);
      const corpo = [...el.querySelectorAll(':scope > tbody > tr')].filter(vis);
      // célula com colspan vira 1 valor + vazios, para não deslocar as colunas
      // (linhas BRC/BCO dos benefícios e "Total" das parcelas — 14/12/2026)
      const celulas = tr => [...tr.children].filter(c => /^T[DH]$/.test(c.tagName))
          .flatMap(c => [limpa(c.innerText), ...Array(Math.max(0, (c.colSpan || 1) - 1)).fill('')]);
      const linhas = corpo.map(celulas).filter(l => l.some(Boolean));
      const ncol = Math.max(0, ...linhas.map(l => l.length));
      let cab = [];
      for (const tr of trsH.reverse()) {
        const ths = celulas(tr);
        if (ths.length >= ncol - 1 && !/Resultados por P/i.test(ths.join(' '))) { cab = ths; break; }
      }
      // tira colunas sem cabeçalho e sem conteúdo (ícones de expandir, ações)
      const usadas = [...Array(Math.max(cab.length, ncol)).keys()].filter(i => (cab[i] || '') || linhas.some(l => l[i]));
      if (linhas.length || cab.length)
        blocos.push({ tipo: 'tabela', cab: usadas.map(i => cab[i] || ''), linhas: linhas.map(l => usadas.map(i => l[i] || '')) });
      return;
    }
    if (el.matches('ul.nav-stacked > li > a')) { const t = limpa(el.innerText); if (t) blocos.push({ tipo: 'titulo', texto: t, programa: true }); return; }
    if (/^H[1-6]$/.test(tag) || /panel-title|card-title/.test(cls)) { const t = limpa(el.innerText); if (t) blocos.push({ tipo: 'titulo', texto: t }); return; }
    if (/\balert\b/.test(cls)) { const t = limpa(el.innerText); if (t) blocos.push({ tipo: 'aviso', texto: t }); return; }
    const lab = [...el.children].find(c => c.tagName === 'LABEL' && vis(c));
    if (lab && !el.querySelector('table') && limpa(el.innerText).length < 400) {
      const rot = limpa(lab.innerText);
      const val = limpa(el.innerText).slice(rot.length).trim();
      if (rot) blocos.push({ tipo: 'campo', rotulo: rot, valor: val });
      return;
    }
    if (el.children.length === 0) { const t = limpa(el.innerText); if (t && t.length > 2 && !/^(Filtro|Resultados por P)/i.test(t)) blocos.push({ tipo: 'texto', texto: t }); return; }
    for (const c of el.children) walk(c);
  };
  walk(root);
  return blocos;
};
return true;
}"""

_JS_ESTADO = r"""()=>{
  if (/login\.caixa\.gov\.br/.test(location.host)) return 'login';
  if (!location.host.includes('beneficiossociais.caixa.gov.br')) return 'fora';
  const menu = [...document.querySelectorAll('a')].some(a => /Consultar Fam[ií]lia/i.test(a.innerText||''));
  return menu ? 'logado' : 'carregando';
}"""

_JS_BUSCAR = r"""(cpf)=>{
  const vis = e => e.getClientRects().length > 0;
  const campo = [...document.querySelectorAll('input')].filter(vis).find(i => i.id === 'cpf' || i.name === 'cpf');
  const bt = [...document.querySelectorAll('button')].filter(vis).find(b => /Buscar Fam/i.test(b.innerText));
  if (!campo || !bt) return false;
  campo.focus(); campo.value = cpf;
  for (const ev of ['input', 'change', 'blur']) campo.dispatchEvent(new Event(ev, {bubbles: true}));
  bt.click();
  return true;
}"""

_JS_RESULTADO_BUSCA = r"""()=>{
  const vis = e => e.getClientRects().length > 0;
  if (/detalharFamilia/.test(location.hash) && /C[oó]digo Familiar/i.test(document.body.innerText)) return {ok: true};
  const avisos = [...document.querySelectorAll('.alert, .toast, .ui-notification, .modal-body, .text-danger')]
    .filter(vis).map(e => e.innerText.replace(/\s+/g, ' ').trim()).filter(t => t && t.length < 300);
  return {ok: false, aviso: avisos.join(' / ')};
}"""

_JS_CABECALHO = r"""()=>{
  const tit = [...document.querySelectorAll('*')].find(e => e.children.length < 3 &&
      /^Informa[cç][oõ]es cadastrais da fam[ií]lia$/i.test((e.innerText || '').trim()));
  let box = tit;
  for (let i = 0; i < 6 && box && !/C[oó]digo Familiar/i.test(box.innerText); i++) box = box.parentElement;
  return box ? window.__sibecExtrair(box).filter(b => b.tipo === 'campo') : [];
}"""

_JS_ABRIR_ABA = r"""(nome)=>{
  const vis = e => e.getClientRects().length > 0;
  const a = [...document.querySelectorAll('a')].filter(vis).filter(x => !x.closest('aside, .app-aside, .modal'))
      .find(x => x.innerText.replace(/\s+/g, ' ').trim().toUpperCase().endsWith(nome));
  if (!a) return false;
  a.click();
  return true;
}"""

# painel (tab-pane ativo) da aba principal aberta
_JS_PAINEL_ABA = r"""(nome)=>{
  const vis = e => e.getClientRects().length > 0;
  const a = [...document.querySelectorAll('a')].filter(vis).filter(x => !x.closest('aside, .app-aside, .modal'))
      .find(x => x.innerText.replace(/\s+/g, ' ').trim().toUpperCase().endsWith(nome));
  let c = a && a.closest('ul');
  while (c && !c.querySelector('.tab-content')) c = c.parentElement;
  const tc = c && c.querySelector('.tab-content');
  if (!tc) return null;
  return [...tc.children].find(p => p.classList.contains('active') && vis(p)) || tc;
}"""

_JS_LER_ABA = "(nome)=>{ const p = (" + _JS_PAINEL_ABA + ")(nome); return p ? window.__sibecExtrair(p) : []; }"

_JS_PROGRAMAS = "(nome)=>{ const p = (" + _JS_PAINEL_ABA + r""")(nome); if (!p) return [];
  return [...p.querySelectorAll('ul.nav-stacked > li > a')].filter(a => a.getClientRects().length)
    .map(a => ({nome: a.innerText.replace(/\s+/g, ' ').trim(), aberto: a.parentElement.classList.contains('active')})); }"""

_JS_CLICAR_PROGRAMA = "([aba, prog])=>{ const p = (" + _JS_PAINEL_ABA + r""")(aba); if (!p) return false;
  const a = [...p.querySelectorAll('ul.nav-stacked > li > a')].find(a => a.innerText.replace(/\s+/g, ' ').trim() === prog);
  if (!a) return false; a.click(); return true; }"""

_JS_MODAL_HIST = r"""()=>[...document.querySelectorAll('.modal')].find(m =>
    /Hist[oó]rico cadastral da fam/i.test(m.innerText) && getComputedStyle(m).display !== 'none') || null"""

_JS_ABRIR_HIST = r"""()=>{
  const b = [...document.querySelectorAll('button, a')].filter(e => e.getClientRects().length)
      .find(e => /hist[oó]rico cadastral/i.test((e.innerText || '') + ' ' + (e.title || '') + ' ' + (e.getAttribute('aria-label') || ''))
                 && !e.closest('.modal'));
  if (!b) return false; b.click(); return true;
}"""

_JS_HIST_ABA = "(nome)=>{ const m = (" + _JS_MODAL_HIST + r""")(); if (!m) return {ok: false};
  const a = [...m.querySelectorAll('a')].find(x => x.innerText.trim() === nome);
  if (!a) return {ok: false};
  a.click();
  return {ok: true};
}"""

_JS_HIST_MAX_PAGINA = "()=>{ const m = (" + _JS_MODAL_HIST + r""")(); if (!m) return '';
  const vis = e => e.getClientRects().length > 0;
  const pane = [...m.querySelectorAll('.tab-pane.active')].find(vis) || m;
  const sel = [...pane.querySelectorAll('select')].find(vis);
  if (!sel || !sel.options.length) return '';
  const melhor = [...sel.options].reduce((a, o) => (parseInt(o.text) || 0) > (parseInt(a.text) || 0) ? o : a);
  if (sel.value !== melhor.value) { sel.value = melhor.value; sel.dispatchEvent(new Event('change', {bubbles: true})); }
  return melhor.text.trim();
}"""

_JS_HIST_LER = "()=>{ const m = (" + _JS_MODAL_HIST + r""")(); if (!m) return {blocos: [], contagem: ''};
  const vis = e => e.getClientRects().length > 0;
  const pane = [...m.querySelectorAll('.tab-pane.active')].find(vis) || m;
  const cont = (pane.innerText.match(/\d+\s*-\s*\d+\s+de\s+\d+/) || [''])[0];
  return {blocos: window.__sibecExtrair(pane).filter(b => b.tipo !== 'texto' || !/^\d+\s*-\s*\d+\s+de\s+\d+$/.test(b.texto)), contagem: cont};
}"""

_JS_FECHAR_HIST = "()=>{ const m = (" + _JS_MODAL_HIST + r""")(); if (!m) return true;
  const b = [...m.querySelectorAll('button')].find(b => /Fechar/i.test(b.innerText) || b.classList.contains('close'));
  if (b) b.click(); return !!b; }"""


async def _esperar(page, js: str, timeout_s: float = 30, arg=None):
    fim = time.monotonic() + timeout_s
    ultimo = None
    while time.monotonic() < fim:
        with contextlib.suppress(Exception):
            ultimo = await (page.evaluate(js, arg) if arg is not None else page.evaluate(js))
            if ultimo and (not isinstance(ultimo, dict) or ultimo.get("ok")):
                return ultimo
        await page.wait_for_timeout(500)
    return ultimo


async def abrir_aba_sibec(ctx):
    """Aba do SIBEC no navegador do CadÚnico (reaproveita se já existir). Abas
    paradas no Login CAIXA, sobras de tentativa interrompida (ex.: painel
    reiniciado no meio), são fechadas — senão a nova tentativa disputa o login."""
    sibec = next((p for p in ctx.pages if _HOST in (p.url or "")), None)
    for p in list(ctx.pages):
        if p is not sibec and "login.caixa.gov.br" in (p.url or ""):
            with contextlib.suppress(Exception):
                await p.close()
    return sibec or await ctx.new_page()


async def _estado(page) -> str:
    try:
        return await page.evaluate(_JS_ESTADO)
    except Exception:  # noqa: BLE001 — página navegando (redirect do Login CAIXA)
        return "carregando"


async def garantir_login(page, log, timeout_s: int = 900) -> bool:
    """Abre o SIBEC; no Login CAIXA, usa o login automático do CadÚnico V7
    (mesmo cofre) e, no que faltar, espera o Defensor completar na janela."""
    from ingestao import cadunico_client as cad

    if _HOST not in (page.url or ""):
        with contextlib.suppress(Exception):
            await page.goto(SIBEC_URL, wait_until="domcontentloaded", timeout=60000)
    await _esperar(page, "()=>{ const e = (" + _JS_ESTADO + ")(); return e === 'logado' || e === 'login'; }", 30)
    estado = await _estado(page)
    if estado == "logado":
        return True
    with contextlib.suppress(Exception):
        await page.bring_to_front()
    if estado == "login":
        # O login automático é o do CadÚnico V7 e só reconhece o FIM do login
        # pela tela do CadÚnico: no SIBEC ele esperaria até o tempo limite
        # (visto em 14/12/2026 — logado às 18:34, parado até 18:48). Roda em
        # paralelo e é encerrado assim que o SIBEC aparece logado.
        tarefa = asyncio.ensure_future(cad._login_automatico(page, log, timeout_s))
        try:
            while not tarefa.done():
                if await _estado(page) == "logado":
                    tarefa.cancel()
                    with contextlib.suppress(BaseException):
                        await tarefa
                    log("ok", "Login CAIXA concluído — SIBEC aberto.")
                    return True
                await asyncio.sleep(2)
            with contextlib.suppress(BaseException):
                tarefa.result()
        except Exception as e:  # noqa: BLE001 — o manual continua valendo
            log("aviso", f"Login automático interrompido ({type(e).__name__}: {e}).")
    ini = time.monotonic()
    avisou = False
    while time.monotonic() - ini < timeout_s:
        estado = await _estado(page)
        if estado == "logado":
            return True
        if estado == "fora" and not avisou:
            with contextlib.suppress(Exception):
                await page.goto(SIBEC_URL, wait_until="domcontentloaded", timeout=60000)
        if not avisou:
            log("aviso", "Faça o login na janela do SIBEC (o que faltar) — a coleta continua sozinha depois.")
            avisou = True
        await page.wait_for_timeout(2000)
    return False


async def coletar(page, cpf: str, log) -> dict:
    """Busca a família pelo CPF e lê as telas. Devolve
    {cabecalho: [campos], historico: [{aba, blocos, contagem}],
     abas: [{aba, blocos | programas: [{nome, blocos}]}]}"""
    await page.evaluate(_JS_EXTRATOR)
    await page.evaluate("()=>{ location.hash = '#/localizarFamilia'; }")
    pronto = await _esperar(page, r"""()=>!![...document.querySelectorAll('input')].find(i => i.getClientRects().length && (i.id === 'cpf' || i.name === 'cpf'))""", 30)
    if not pronto:
        raise SibecErro("A tela Consultar Família do SIBEC não abriu.")
    digitos = "".join(c for c in cpf if c.isdigit())
    if not await page.evaluate(_JS_BUSCAR, digitos):
        raise SibecErro("Campo CPF ou botão Buscar Família não encontrado no SIBEC.")
    res = await _esperar(page, _JS_RESULTADO_BUSCA, 45)
    if not (res or {}).get("ok"):
        aviso = (res or {}).get("aviso") or ""
        raise SibecErro("O SIBEC não abriu a família deste CPF" + (f": {aviso}" if aviso else
                        " (nenhuma família encontrada ou tela inesperada — confira na janela)."))
    await page.wait_for_timeout(1500)
    await page.evaluate(_JS_EXTRATOR)
    dados: dict = {"cabecalho": await page.evaluate(_JS_CABECALHO), "historico": [], "abas": []}

    # 1) Histórico cadastral (modal com 4 abas) — vem PRIMEIRO no dossiê
    if await page.evaluate(_JS_ABRIR_HIST):
        await _esperar(page, "()=>(" + _JS_MODAL_HIST + ")() !== null", 20)
        await page.wait_for_timeout(1200)
        for aba in ABAS_HISTORICO:
            if not (await page.evaluate(_JS_HIST_ABA, aba)).get("ok"):
                dados["historico"].append({"aba": aba, "blocos": [], "contagem": "", "erro": "aba não encontrada"})
                continue
            await page.wait_for_timeout(1500)
            if await page.evaluate(_JS_HIST_MAX_PAGINA):
                await page.wait_for_timeout(1500)
            lido = await page.evaluate(_JS_HIST_LER)
            dados["historico"].append({"aba": aba, **lido})
            log("info", f"Histórico cadastral — {aba}: lido.")
        await page.evaluate(_JS_FECHAR_HIST)
        await page.wait_for_timeout(1000)
    else:
        log("aviso", "Botão \"Histórico cadastral\" não encontrado no SIBEC.")

    # 2) Abas da família, na ordem da tela
    for aba in ABAS:
        if not await page.evaluate(_JS_ABRIR_ABA, aba):
            dados["abas"].append({"aba": aba, "blocos": [], "erro": "aba não encontrada"})
            log("aviso", f"Aba {aba} não encontrada no SIBEC.")
            continue
        await page.wait_for_timeout(2500)
        progs = await page.evaluate(_JS_PROGRAMAS, aba)
        if aba in ("PROGRAMAS SOCIAIS", "PARCELAS") and progs:
            # cada programa abre o seu detalhe ao clicar (pode fechar o anterior):
            # lê programa a programa, só o trecho que segue o título dele
            base = await page.evaluate(_JS_LER_ABA, aba)
            avisos = [b for b in base if b["tipo"] == "aviso"]
            lista = []
            for p in progs:
                if not p["aberto"]:
                    await page.evaluate(_JS_CLICAR_PROGRAMA, [aba, p["nome"]])
                    await page.wait_for_timeout(2500)
                blocos = await page.evaluate(_JS_LER_ABA, aba)
                lista.append({"nome": p["nome"], "blocos": _trecho_do_programa(blocos, p["nome"])})
            dados["abas"].append({"aba": aba, "avisos": avisos, "programas": lista})
        else:
            dados["abas"].append({"aba": aba, "blocos": await page.evaluate(_JS_LER_ABA, aba)})
        log("info", f"Aba {aba.title()}: lida.")
    return dados


def _trecho_do_programa(blocos: list[dict], nome: str) -> list[dict]:
    """Blocos depois do título do programa `nome`, até o próximo título de programa."""
    saida, dentro = [], False
    for b in blocos:
        if b.get("programa"):
            if dentro:
                break
            dentro = b["texto"] == nome
            continue
        if dentro and b["tipo"] != "aviso":
            saida.append(b)
    return saida
