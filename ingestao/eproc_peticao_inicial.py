"""Automação do e-proc para a PETIÇÃO INICIAL de benefício por incapacidade
(fluxo ensinado ao vivo pelo Defensor em 2026-10-08 — ver
`Estrutura de Construção/APRENDIZADO_PETICAO_INICIAL_EPROC.md` para cada
seletor e regra).

Duas etapas, mesmo espírito de `eproc_client.preparar_peticionamento` /
`confirmar_peticionamento`:

1. `preparar(plano)` — abre "Petição Inicial" numa ABA NOVA da janela do
   e-proc e percorre o assistente (Informações do processo → Assuntos →
   Partes → Informações Adicionais), PARANDO na última etapa, antes de
   "Finalizar". Nada é distribuído. A aba fica aberta pro Defensor conferir.
2. `ajuizar()` — reencontra essa aba, clica "Finalizar" e confirma o modal
   de conferência ("Confirmar ajuizamento") — DISTRIBUIÇÃO REAL,
   irreversível — e devolve nº do processo + chave de consulta.

Dois fluxos, decididos pelo assunto escolhido na etapa 2: o do BI (formulário
próprio com NB/especialidade, INSS fixo como réu, 4 etapas) e o GENÉRICO dos
outros assuntos (Partes autoras → Partes rés, 5 etapas — aula de
2026-10-23, caso-escola BPC). Cada etapa é reconhecida pelo TÍTULO/URL da
página ("Peticionamento Eletrônico (N de M) - <nome>"); se a página não for a
esperada (mudança no e-proc), a automação PARA com erro em vez de adivinhar.
"""

from __future__ import annotations

import contextlib
import logging
import re
from datetime import datetime
from pathlib import Path

import config
from ingestao import eproc_client as ec

_log = logging.getLogger("eproc.peticao_inicial")

# Acima disto, o upload vai 1 arquivo por vez (ver nota em eproc_client sobre o
# lote travar a transferência CDP com ~40MB+).
_LIMITE_LOTE_BYTES = 25 * 1024 * 1024

_ACAO_ETAPA4 = "processo_cadastrar_4"

# Mesmo `_JS_CLICAR_LINK_EXATO` do eproc_client, mas por textContent (o menu
# lateral pode estar recolhido — innerText de elemento oculto é vazio).
_JS_CLICAR_MENU = r"""(alvo)=>{
  // Ignora os nomes de ícone que o e-proc põe dentro do link (ex.: "Petição
  // Inicial arrow_drop_down" — menu virou suspenso, visto em 13/10/2026).
  const norm=s=>(s||'').replace(/\b[a-z]+(?:_[a-z]+)+\b/g,' ').replace(/\s+/g,' ').trim();
  const el=[...document.querySelectorAll('a')].find(a=>norm(a.textContent)===alvo);
  if(el){el.click(); return true;} return false;
}"""


def _n(s: str) -> str:
    return ec._normalizar_texto_autocompletar(s)


def _log_passo(passos: list, msg: str) -> None:
    _log.info(msg)
    passos.append({"hora": datetime.now().strftime("%H:%M:%S"), "msg": msg})


async def _marcar_radio(page, rid: str) -> bool:
    """Radio do e-proc no estilo Bootstrap (`custom-control-input`): o input
    fica sob o rótulo desenhado, e o `check()` do Playwright esperava 30 s pelo
    clique que o rótulo interceptava (TimeoutError visto em 13/10/2026). Clica
    no RÓTULO, como uma pessoa; se não pegar, clique forçado no input e, por
    último, o clique pela própria página. Confere o resultado."""
    campo = page.locator(f"#{rid}")
    marcado = lambda: campo.is_checked()  # noqa: E731
    with contextlib.suppress(Exception):
        await page.locator(f"label[for='{rid}']").first.click(timeout=5000)
    with contextlib.suppress(Exception):
        if await marcado():
            return True
    with contextlib.suppress(Exception):
        await campo.check(force=True, timeout=5000)
    with contextlib.suppress(Exception):
        if await marcado():
            return True
    with contextlib.suppress(Exception):
        await page.evaluate("""(id) => { const el = document.getElementById(id);
            if (el && !el.checked) el.click(); }""", rid)
    with contextlib.suppress(Exception):
        return await marcado()
    return False


async def _titulo(page) -> str:
    with contextlib.suppress(Exception):
        return await page.title()
    return ""


async def _esperar_titulo(page, trecho: str, timeout_ms: int = 30000) -> bool:
    decorrido = 0
    while decorrido < timeout_ms:
        if trecho.lower() in (await _titulo(page)).lower():
            return True
        await page.wait_for_timeout(500)
        decorrido += 500
    return False


async def _selecionar_por_rotulo(page, seletor: str, rotulo: str) -> bool:
    """`<select>` comum: escolhe a opção cujo texto normalizado == rótulo (ou
    começa com ele) e dispara change. Retorna False se não houver."""
    valor = await page.evaluate(
        """([sel, alvo]) => {
            const norm = s => (s||'').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').replace(/\\s+/g,' ').trim().toLowerCase();
            const el = document.querySelector(sel); if (!el) return null;
            const a = norm(alvo);
            const o = [...el.options].find(o => norm(o.text) === a) || [...el.options].find(o => norm(o.text).startsWith(a));
            return o ? o.value : null;
        }""", [seletor, rotulo])
    if valor is None:
        return False
    await page.locator(seletor).select_option(value=valor)
    return True


async def _digitar(page, seletor: str, texto: str) -> None:
    """Digitação REAL (campos com máscara do e-proc — CPF, CEP, valor,
    telefone — só formatam com eventos de tecla)."""
    campo = page.locator(seletor)
    await campo.click()
    await campo.fill("")
    await campo.type(texto, delay=25)


_SEL_UPLOAD = "input.qq-upload-input"


async def _campo_upload_presente(page, timeout_ms: int) -> bool:
    decorrido = 0
    while True:
        with contextlib.suppress(Exception):
            if await page.locator(_SEL_UPLOAD).count():
                return True
        if decorrido >= timeout_ms:
            return False
        await page.wait_for_timeout(500)
        decorrido += 500


async def _garantir_apoio_ia(page, passos: list) -> str:
    """"Apoio por Inteligência Artificial" (`#btnPredicao`) virou PREFERÊNCIA
    DO USUÁRIO gravada no servidor (achado em 25/11/2026, PAJ 2026/029-03982):
    - ligada → a etapa 1 pede o upload (Fine Uploader) ANTES do endereçamento;
    - desligada → a etapa 1 não tem upload nenhum e os documentos vão para a
      última etapa ("... >> Partes Autoras >> Documentos").
    Ligar (`alternarConfigPredicaoIA` do e-proc) abre um confirm() NATIVO
    "... Deseja habilitar?" — o hook único do painel DISPENSA diálogos, então
    o clique era cancelado em silêncio e a automação esperava 30 s por um
    `input.qq-upload-input` que nunca vinha. Agora o clique vai com o diálogo
    ACEITO, espera o recarregamento e confere o campo de upload. Se o e-proc
    pedir o termo de adesão da IA, PARA: aceitar termo é do Defensor.
    Devolve "" ou a mensagem de erro."""
    ia = page.locator("#btnPredicao")
    if not await ia.count():
        if await _campo_upload_presente(page, 5000):
            return ""
        return ('O e-proc não mostrou o controle "Apoio por Inteligência Artificial" nem o campo de envio de '
                "documentos na etapa 1 — o assistente de Petição Inicial pode ter mudado. Confira a janela do e-proc.")

    if not await ia.is_checked():
        async with ec._com_dialogo_aceito(page):
            with contextlib.suppress(Exception):
                await page.locator("label[for='btnPredicao']").first.click(timeout=5000)
            # o e-proc grava a preferência e RECARREGA a página (ou abre o termo)
            for _ in range(40):
                await page.wait_for_timeout(500)
                if await page.locator("#modalTermoAdesaoIAPeticaoInicial:visible").count():
                    break
                with contextlib.suppress(Exception):
                    if await page.locator("#btnPredicao").is_checked() and await page.locator(_SEL_UPLOAD).count():
                        break
            dialogo = getattr(page, "_eproc_ultimo_dialogo", "")
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
        if await page.locator("#modalTermoAdesaoIAPeticaoInicial:visible").count():
            return ('O e-proc pediu o aceite do "Termo de adesão" do Apoio por Inteligência Artificial. '
                    "Aceite o termo na janela do e-proc (o painel não aceita termos por você) e prepare de novo.")
        ligado = False
        with contextlib.suppress(Exception):
            ligado = await page.locator("#btnPredicao").is_checked()
        if not ligado:
            return ('Não consegui ligar o "Apoio por Inteligência Artificial" na Petição Inicial do e-proc'
                    + (f' (aviso do e-proc: "{dialogo}")' if dialogo else "")
                    + ". Sem ele o e-proc não pede os documentos na etapa 1. Ligue o botão na janela do e-proc "
                      "(confirmando a pergunta) e prepare de novo.")
        _log_passo(passos, 'Apoio por Inteligência Artificial estava desligado no e-proc — ligado (preferência gravada).')
    else:
        _log_passo(passos, "Apoio por Inteligência Artificial ligado.")

    if not await _campo_upload_presente(page, 20000):
        return ('O "Apoio por Inteligência Artificial" está ligado, mas o campo de envio de documentos (Fine '
                "Uploader) não apareceu na etapa 1 — o e-proc pode ter mudado o assistente. Página atual: "
                + (await _titulo(page) or page.url) + ".")
    return ""


async def _limpar_documentos_pendentes(page, passos: list) -> dict:
    """Sobras de uma preparação anterior abandonada ficam na tabela
    "Documentos selecionados e ainda não utilizados" e seriam juntadas de novo
    — remove todas (cada exclusão abre um confirm() nativo que precisa ser
    aceito)."""
    removidos = 0
    async with ec._com_dialogo_aceito(page):
        while removidos < 100:
            links = page.locator("a.btnExcluirDocumento")
            antes = await links.count()
            if antes == 0:
                break
            await links.first.click()
            for _ in range(20):
                await page.wait_for_timeout(400)
                if await page.locator("a.btnExcluirDocumento").count() < antes:
                    break
            else:
                return {"ok": False, "erro": "Não consegui remover documentos pendentes de uma preparação anterior."}
            removidos += 1
    if removidos:
        _log_passo(passos, f"{removidos} documento(s) pendente(s) de preparação anterior removido(s).")
    return {"ok": True}


async def _upload_e_tipos(page, documentos: list[dict], passos: list) -> str:
    caminhos = [Path(d["caminho_abs"]) for d in documentos]
    for c in caminhos:
        if not c.exists():
            return f"Arquivo não encontrado: {c}"
    total = sum(c.stat().st_size for c in caminhos)

    if total <= _LIMITE_LOTE_BYTES:
        if not await _campo_upload_presente(page, 10000):
            return ("O campo de envio de documentos sumiu da etapa 1 do e-proc (página: "
                    + (await _titulo(page) or page.url) + ") — confira a janela do e-proc e prepare de novo.")
        await page.locator(_SEL_UPLOAD).first.set_input_files([str(c) for c in caminhos], timeout=60000)
        decorrido = 0
        while decorrido < 240000:
            classes = await page.evaluate(
                "() => [...document.querySelectorAll('.qq-upload-list li')].map(li => li.className)")
            if any("qq-upload-fail" in c for c in classes):
                return "O e-proc rejeitou o envio de um dos arquivos."
            if len(classes) >= len(caminhos) and all("qq-upload-success" in c for c in classes):
                break
            await page.wait_for_timeout(500)
            decorrido += 500
        else:
            return "Tempo excedido enviando os arquivos ao e-proc."
        _log_passo(passos, f"{len(caminhos)} arquivo(s) enviados em lote ({total // 1024} KB).")
    else:
        for i, c in enumerate(caminhos, start=1):
            res = await ec._upload_documento(page, "", i, c)
            if not res.get("ok"):
                return res.get("erro") or f"Falha no envio de {c.name}."
            if i < len(caminhos):
                await page.locator("#lblAdicionarDocumento").click()
                await page.wait_for_timeout(700)
        _log_passo(passos, f"{len(caminhos)} arquivo(s) enviados um a um ({total // 1024 // 1024} MB).")

    for i, d in enumerate(documentos, start=1):
        if not await ec._selecionar_autocomplete(page, f"txtTipo_{i}", f"divInfraAjaxtxtTipo_{i}", d["tipo"]):
            return f'Tipo "{d["tipo"]}" não encontrado no catálogo do e-proc (documento {i}: {caminhos[i - 1].name}).'
        if _n(d["tipo"]) == "outros":
            # OUTROS abre o campo "Observação" (até 100 caracteres): o nome do
            # arquivo sem a extensão (aprendido no PAJ 2026/029-03088).
            obs = page.locator(f"#txtObservacao_{i}")
            for _ in range(10):
                if await obs.count() and await obs.is_visible():
                    break
                await page.wait_for_timeout(300)
            else:
                return f'Campo "Observação" do tipo OUTROS não apareceu (documento {i}: {caminhos[i - 1].name}).'
            await obs.fill((d.get("observacao") or caminhos[i - 1].stem)[:100])
        with contextlib.suppress(Exception):
            await page.locator(f"#selIdSigilo_{i}").select_option(value="0")
    # confere os ids ocultos (o autocomplete só "pega" com clique real)
    vazios = await page.evaluate(
        "(n) => [...Array(n)].map((_,i)=>i+1).filter(i => !(document.getElementById('selTipoArquivo_'+i)||{}).value)",
        len(documentos))
    if vazios:
        return f"Tipo não registrado pelo e-proc no(s) documento(s) {vazios}."
    _log_passo(passos, "Tipos de documento preenchidos.")

    page._eproc_ultimo_dialogo = ""
    await page.locator("#btnEnviarArquivos").click()
    for _ in range(60):
        if await page.locator("#selLocalidadeJudicial").is_visible():
            break
        if getattr(page, "_eproc_ultimo_dialogo", ""):
            break  # alert do e-proc (ex.: "Nome do documento ... inválido") — não vai avançar
        await page.wait_for_timeout(500)
    if not await page.locator("#selLocalidadeJudicial").is_visible():
        aviso = getattr(page, "_eproc_ultimo_dialogo", "")
        return ("Os campos de endereçamento não apareceram após \"Confirmar seleção de documentos\""
                + (f' — aviso do e-proc: "{aviso}"' if aviso else "") + ".")
    n_tabela = await page.evaluate(
        "() => [...document.querySelectorAll('table tr')].filter(tr => tr.cells.length > 5 && /\\.pdf/i.test(tr.innerText)).length")
    if n_tabela != len(documentos):
        return (f"A tabela de documentos do e-proc tem {n_tabela} arquivo(s), mas foram enviados {len(documentos)} "
                "(sobras de uma preparação anterior?) — remova os excedentes na janela do e-proc e prepare de novo.")
    _log_passo(passos, f"{n_tabela} documentos armazenados no e-proc.")
    return ""


async def _etapa1_enderecamento(page, d: dict, passos: list) -> str:
    if not await _selecionar_por_rotulo(page, "#selLocalidadeJudicial", d["localidade"]):
        return f'Localidade "{d["localidade"]}" não disponível.'
    await page.wait_for_timeout(2500)
    if not await _selecionar_por_rotulo(page, "#selRitoProcesso", d["rito"]):
        return f'Rito "{d["rito"]}" não disponível.'
    await page.wait_for_timeout(2500)
    if not await _selecionar_por_rotulo(page, "#selIdGrupoCompetencia", d.get("area") or "Previdenciária"):
        return "Área Previdenciária não disponível."
    await page.wait_for_timeout(2500)
    # Escolher a classe RECARREGA a página inteira (aviso do próprio e-proc).
    if not await _selecionar_por_rotulo(page, "#selIdClasseJudicial", d["classe"]):
        return f'Classe "{d["classe"]}" não disponível para esse rito/área.'
    await page.wait_for_timeout(1500)
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("domcontentloaded", timeout=20000)
    for _ in range(40):
        ok = await page.evaluate("""(c) => {
            const el = document.getElementById('selIdClasseJudicial');
            const v = document.getElementById('txtValorCausa');
            return !!(el && v && el.selectedOptions[0] && el.selectedOptions[0].text.trim().toUpperCase() === c.toUpperCase());
        }""", d["classe"])
        if ok:
            break
        await page.wait_for_timeout(500)
    else:
        return "A classe não ficou selecionada após o recarregamento da página."
    with contextlib.suppress(Exception):
        await _selecionar_por_rotulo(page, "#selIdSigilo", d.get("sigilo") or "Sem Sigilo (Nível 0)")

    digitos = re.sub(r"\D", "", d["valor_causa"] or "")
    if not digitos:
        return "Valor da causa vazio."
    await _digitar(page, "#txtValorCausa", digitos)
    await page.keyboard.press("Tab")
    valor_tela = await page.locator("#txtValorCausa").input_value()
    if re.sub(r"\D", "", valor_tela) != digitos:
        return f'Valor da causa ficou "{valor_tela}" na tela (esperado {d["valor_causa"]}).'
    await page.locator("#chkNaoAplicaValor").set_checked(False)
    await page.locator("#chkRenunciaValor").set_checked(bool(d.get("renuncia_60sm")))
    _log_passo(passos, f'Endereçamento: {d["localidade"]} · {d["rito"]} · {d["classe"]} · R$ {valor_tela}'
                       + (" · renúncia > 60 SM" if d.get("renuncia_60sm") else ""))

    await page.locator("#btnSalvar:visible").last.click()
    if not await _esperar_titulo(page, "Assuntos"):
        return f'Não avançou para "Assuntos" (página atual: {await _titulo(page)}).'
    return ""


_JS_ARVORE = r"""async (maxSeg) => {
    // jsTree #divArvore, carregado sob demanda: abre tudo até a contagem parar.
    const t = window.jQuery && jQuery('#divArvore').jstree(true);
    if (!t) return [];
    const fim = Date.now() + maxSeg * 1000;
    let antes = -1, agora = t.get_json('#', {flat: true}).length;
    while (agora !== antes && Date.now() < fim) {
        antes = agora; t.open_all('#');
        await new Promise(r => setTimeout(r, 3000));
        agora = t.get_json('#', {flat: true}).length;
    }
    const limpo = h => { const x = document.createElement('div'); x.innerHTML = h; return x.innerText.replace(/\s+/g, ' ').trim(); };
    const nos = t.get_json('#', {flat: true}).map(n => ({id: n.id, parent: n.parent,
        nome: limpo(n.text).replace(/\s*\(\d+\)\s*$/, '')}));
    t.close_all('#');
    return nos;
}"""

_JS_SELECIONADOS = r"""() => {
    const p = [...document.querySelectorAll('*')].find(e => e.children.length
        && /^Assuntos selecionados/i.test((e.innerText || '').trim()) && e.innerText.length < 6000);
    return p ? p.innerText.replace(/\s+/g, ' ') : '';
}"""


async def _capturar_arvore(page, d: dict, passos: list, tipo: str, max_seg: int) -> None:
    """Grava a árvore de assuntos (services.peticao_inicial_service) — nunca
    derruba a preparação."""
    try:
        nos = await page.evaluate(_JS_ARVORE, max_seg)
        from services import peticao_inicial_service as pis
        n = pis.gravar_assuntos(tipo, nos, d.get("area") or "", d.get("classe") or "")
        if n:
            _log_passo(passos, f"Tabela de assuntos do e-proc atualizada ({tipo}: {n}).")
    except Exception:  # noqa: BLE001
        _log.warning("captura da árvore de assuntos (%s) falhou", tipo, exc_info=True)


async def _incluir_assunto_codigo(page, codigo: str) -> bool:
    """`incluirAssunto(código)` do próprio e-proc (o 1º incluído vira o
    principal; os seguintes, "Demais Assuntos Incluídos")."""
    with contextlib.suppress(Exception):
        await page.evaluate("(c) => window.incluirAssunto(c)", codigo)
    for _ in range(16):
        await page.wait_for_timeout(500)
        if codigo in (await page.evaluate(_JS_SELECIONADOS) or ""):
            return True
    return False


async def _etapa2_assunto(page, d: dict, passos: list) -> str:
    """Assunto principal: pelo CÓDIGO escolhido no modal (tabela capturada do
    e-proc) ou, sem código, a sugestão da IA do e-proc que bate com a regra
    (vazio = 1ª). Depois os complementares, pelo código. As duas árvores
    (principal: área/classe; demais: tabela inteira do CNJ) são capturadas
    para o modal — a inteira só quando falta ou tem mais de 30 dias (~1 min)."""
    for _ in range(30):
        if await page.locator("#tblSugestaoAssuntos tr").count():
            break
        await page.wait_for_timeout(500)
    await _capturar_arvore(page, d, passos, "principais", 30)
    sugestoes = await page.evaluate(
        "() => [...document.querySelectorAll('#tblSugestaoAssuntos tr')].map(tr => tr.innerText.trim())")

    codigo = re.sub(r"\D", "", d.get("assunto_codigo") or "")
    if codigo:
        if not await _incluir_assunto_codigo(page, codigo):
            return f"O assunto {codigo} não pôde ser incluído como principal — confira na janela do e-proc."
        principal = (await page.evaluate(_JS_SELECIONADOS)).split("Assunto Principal Ações")[-1].split("Demais")[0].strip()
        _log_passo(passos, f"Assunto principal: {principal or codigo} (escolhido pelo código).")
    else:
        alvo = _n(d.get("assunto") or "")
        if not sugestoes:
            return "A IA do e-proc não sugeriu nenhum assunto — escolha o assunto principal no modal."
        # Assunto vazio (fluxo genérico sem regra para a pretensão) = 1ª sugestão.
        idx = next((i for i, s in enumerate(sugestoes) if _n(s).startswith(alvo)), -1) if alvo else 0
        if idx < 0:
            return ("O assunto \"" + (d.get("assunto") or "") + "\" não está entre as sugestões da IA do e-proc: "
                    + " | ".join(sugestoes[:5]) + ". Escolha o assunto principal no modal.")
        linha = page.locator("#tblSugestaoAssuntos tr").nth(idx)
        await linha.locator("img[src*='transportar']").first.click()
        await page.wait_for_timeout(2500)
        _log_passo(passos, f'Assunto principal: {sugestoes[idx]} (sugestão nº {idx + 1} da IA do e-proc).')

    from services import peticao_inicial_service as pis
    if pis.complementares_desatualizados():
        await _capturar_arvore(page, d, passos, "complementares", 120)
    for comp in d.get("assuntos_complementares") or []:
        cod = re.sub(r"\D", "", str(comp.get("codigo") if isinstance(comp, dict) else comp))
        if cod and not await _incluir_assunto_codigo(page, cod):
            return f"O assunto complementar {cod} não pôde ser incluído — confira na janela do e-proc."
    if d.get("assuntos_complementares"):
        _log_passo(passos, f"Assuntos complementares incluídos: {len(d['assuntos_complementares'])}.")
    await page.locator("#sbmProcessoEtapa2:visible").first.click()
    if not await _esperar_titulo(page, "Partes"):
        return f'Não avançou para "Partes" (página atual: {await _titulo(page)}).'
    return ""


async def _botao_consultar(page, n: int):
    return page.locator('input[type=button][value="Consultar"]:visible').nth(n)


async def _cadastrar_pessoa(page, a: dict, passos: list, pagina_inteira: bool = False) -> str:
    """"Cadastro de Pessoa Física" — no BI é modal (iframe #ifrSubFrm); no
    fluxo genérico é a PÁGINA `acao=pessoa_cadastrar`, que volta sozinha para
    as Partes depois do Salvar (alert "... salvo com sucesso."). Só o
    necessário: sexo, estado civil, raça/etnia, nacionalidade (genérico),
    endereço (CEP + lupa + número/complemento → Incluir) e telefone
    (→ Incluir); depois Salvar. "Pessoa com deficiência" NUNCA é marcado
    (regra do Defensor, 23/10/2026)."""
    if pagina_inteira:
        frame = fr = page
    else:
        fr = page.frame_locator("#ifrSubFrm")
        frame = next((f for f in page.frames if f.name == "ifrSubFrm" or "ifrSubFrm" in (f.name or "")), None)
        if frame is None:
            el = await page.query_selector("#ifrSubFrm")
            frame = await el.content_frame() if el else None
    if frame is None:
        return "Modal de cadastro de pessoa não encontrado."

    async def sel(sid, rotulo):
        return await _selecionar_por_rotulo(frame, sid, rotulo)

    sexo_atual = await frame.evaluate("() => (document.getElementById('selSexo')||{}).value || ''")
    if (not sexo_atual or sexo_atual in ("null", "0")) and a.get("sexo"):
        await sel("#selSexo", a["sexo"])
    if not await sel("#selEstCivil", a.get("estado_civil") or "Não Informado"):
        await sel("#selEstCivil", "Não Informado")
    with contextlib.suppress(Exception):
        await sel("#selTipoEtnia", "Não declarado")
    nac = (a.get("nacionalidade") or "").strip()
    if nac and not _n(nac).startswith("brasileir") and await frame.locator("#selNacionalidade").count():
        if await sel("#selNacionalidade", nac):
            _log_passo(passos, f"Nacionalidade: {nac}.")
        else:
            _log_passo(passos, f'⚠ Nacionalidade "{nac}" não encontrada no e-proc — ficou a padrão; confira o cadastro.')

    if a.get("cep") or a.get("logradouro"):
        # Endereço é OBRIGATÓRIO para o e-proc salvar o cadastro. CEP geral de
        # cidade (ex.: 83190-000) não traz rua pela lupa → completa à mão com
        # o que veio da qualificação (05/12/2026, PAJ 2026/029-03485).
        if a.get("cep"):
            await fr.locator("#txtCep").click()
            await fr.locator("#txtCep").fill("")
            await fr.locator("#txtCep").type(a["cep"], delay=25)
            await fr.locator("a#txtImage").click()
            await page.wait_for_timeout(3000)
        # Logradouro/bairro da qualificação PREVALECEM sobre o que a lupa traz:
        # CEP geral de cidade devolve "Rua Principal"/"Centro" (genéricos —
        # visto no PAJ 2026/029-03485, 05/12/2026).
        if a.get("logradouro"):
            await fr.locator("#txtEndLog").fill(a["logradouro"][:100])
        if a.get("bairro"):
            await fr.locator("#txtBairro").fill(a["bairro"][:60])
        if a.get("municipio"):
            cidade_ok = await frame.evaluate("""([uf, cidade]) => {
                const norm = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();
                const selC = document.getElementById('selLocalidade');
                const atual = selC && selC.selectedIndex > 0 ? selC.options[selC.selectedIndex].text : '';
                if (atual && norm(atual) === norm(cidade)) return true;
                const selUf = document.getElementById('selUf');
                if (selUf && uf && selUf.value !== uf) {
                    const o = [...selUf.options].find(o => o.value === uf || norm(o.text) === norm(uf));
                    if (o) { selUf.value = o.value; selUf.dispatchEvent(new Event('change', {bubbles: true})); }
                }
                return false;
            }""", [a.get("uf") or "", a["municipio"]])
            if not cidade_ok:
                await page.wait_for_timeout(1500)  # lista de cidades recarrega com a UF
                cidade_ok = await frame.evaluate("""(cidade) => {
                    const norm = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();
                    const sel = document.getElementById('selLocalidade');
                    const o = sel && [...sel.options].find(o => norm(o.text) === norm(cidade));
                    if (!o) return false;
                    sel.value = o.value;
                    sel.dispatchEvent(new Event('change', {bubbles: true}));
                    if (window.jQuery && jQuery(sel).selectpicker) { try { jQuery(sel).selectpicker('refresh'); } catch (e) {} }
                    return true;
                }""", a["municipio"])
            if not cidade_ok:
                _log_passo(passos, f'⚠ Cidade "{a["municipio"]}" não encontrada na lista do e-proc.')
        # O campo Número do e-proc só aceita algarismos ("Campo Número permite
        # apenas números."): "S/N" (e qualquer número que não seja só dígitos)
        # vai para o COMPLEMENTO (regra do Defensor, 05/12/2026).
        numero = (a.get("numero") or "").strip()
        complemento = (a.get("complemento") or "").strip()
        if numero and not numero.isdigit():
            if re.fullmatch(r"s\s*/?\s*n[º°o.]?", numero, re.I):
                numero, extra = "", "S/N"
            else:
                digitos = re.match(r"\d+", numero)
                extra = numero[digitos.end():].strip(" -") if digitos else numero
                numero = digitos.group(0) if digitos else ""
            complemento = " - ".join(x for x in (extra, complemento) if x)
        # Número é obrigatório no e-proc: sem número (S/N ou vazio) → "0"
        # (regra do Defensor, 05/12/2026).
        await fr.locator("#txtEndNum").fill(numero or "0")
        if complemento:
            await fr.locator("#txtEndComp").fill(complemento[:60])
        page._eproc_ultimo_dialogo = ""
        await fr.locator("#btnIncEnd").click()
        await page.wait_for_timeout(1500)
        n_end = await frame.evaluate(
            "() => [...document.querySelectorAll('#tblEnderecos tr')].filter(tr => tr.querySelector('td')).length")
        if not n_end:
            aviso = getattr(page, "_eproc_ultimo_dialogo", "")
            return ("O e-proc não aceitou o endereço do(a) autor(a) no cadastro de pessoa física"
                    + (f' (aviso: "{aviso}")' if aviso else "")
                    + " — confira o endereço na qualificação do PAJ (CEP, logradouro e cidade) ou complete na janela do e-proc.")
    else:
        return ("O CPF não consta da base do e-proc e a qualificação não tem endereço do(a) autor(a) — "
                "o e-proc exige endereço para cadastrar a pessoa. Complete o endereço na qualificação e prepare de novo.")
    tel_ja = False
    if a.get("telefone"):
        with contextlib.suppress(Exception):
            contatos = await frame.evaluate("() => (document.getElementById('tblContatos')||{}).innerText || ''")
            tel_ja = re.sub(r"\D", "", a["telefone"])[-8:] in re.sub(r"\D", "", contatos)
    if a.get("telefone") and not tel_ja:  # retomada: telefone já incluído não se repete
        await sel("#selTipoCont", "Telefone")
        await fr.locator("#txtContato").click()
        await fr.locator("#txtContato").type(_formatar_tel(a["telefone"]), delay=20)
        await fr.locator("#btnIncCont").click()
        await page.wait_for_timeout(1500)

    page._eproc_ultimo_dialogo = ""
    await fr.locator("button:has-text('Salvar'), input[value='Salvar']").first.click()
    if pagina_inteira:
        # Conferir o PARÂMETRO acao — a própria página de cadastro tem
        # "acao_origem=processo_cadastrar_3_autor" na URL e enganava o teste por
        # substring (o painel dava o cadastro por salvo sem estar; 05/12/2026).
        from urllib.parse import parse_qs, urlsplit
        for _ in range(40):
            await page.wait_for_timeout(500)
            acao = (parse_qs(urlsplit(page.url or "").query).get("acao") or [""])[0]
            if acao == "processo_cadastrar_3_autor":
                break
        else:
            aviso = getattr(page, "_eproc_ultimo_dialogo", "")
            return ("O cadastro de pessoa física não foi salvo pelo e-proc"
                    + (f' (aviso: "{aviso}")' if aviso else "")
                    + " — a página de cadastro continua aberta; confira na janela do e-proc.")
        _log_passo(passos, f"{a.get('nome') or 'Pessoa'} cadastrado(a) no e-proc (CPF não constava da base).")
        return ""
    for _ in range(30):
        await page.wait_for_timeout(500)
        if not await page.locator("#ifrSubFrm").is_visible():
            break
    else:
        return "O cadastro de pessoa física não foi salvo (modal continua aberto) — confira na janela do e-proc."
    _log_passo(passos, f"{a.get('nome') or 'Pessoa'} cadastrado(a) no e-proc (CPF não constava da base).")
    return ""


def _formatar_tel(d: str) -> str:
    d = re.sub(r"\D", "", d or "")
    if len(d) == 11:
        return f"({d[:2]}) {d[2:7]}-{d[7:]}"
    if len(d) == 10:
        return f"({d[:2]}) {d[2:6]}-{d[6:]}"
    return d


async def _etapa3_partes(page, d: dict, passos: list) -> str:
    if not await page.locator("#txtNumeroBeneficio").count():
        return ("A página de Partes não é a de benefício por incapacidade (sem campo NB) — "
                "este botão só cobre o fluxo de BI por enquanto.")
    a = d["autor"]
    dialogos: list[str] = []
    ouvinte = lambda dlg: dialogos.append(dlg.message)  # noqa: E731 — só registra; quem dispensa é o hook único
    page.on("dialog", ouvinte)
    try:
        await _digitar(page, "#txtAutorCpf", a["cpf"])
        await (await _botao_consultar(page, 0)).click()
        await page.wait_for_timeout(4000)
        if await page.locator("#ifrSubFrm").is_visible():
            erro = await _cadastrar_pessoa(page, a, passos)
            if erro:
                return erro
            await (await _botao_consultar(page, 0)).click()
            await page.wait_for_timeout(3000)
    finally:
        with contextlib.suppress(Exception):
            page.remove_listener("dialog", ouvinte)
    nome = await page.locator("#txtAutorNome").input_value()
    if not nome.strip():
        return "O e-proc não reconheceu o CPF do(a) autor(a)" + (f" (aviso: {'; '.join(dialogos)})" if dialogos else "") + "."
    _log_passo(passos, f"Autor(a) reconhecido(a): {nome}.")

    await _digitar(page, "#txtAutorCep", a["cep"])
    await (await _botao_consultar(page, 1)).click()
    await page.wait_for_timeout(2500)

    if a.get("telefone"):
        await _digitar(page, "#txtAutorTelefone", a["telefone"])
    if a.get("email"):
        await page.locator("#txtAutorEmail").fill(a["email"])
    for cid in ("chkAutorTelefoneWhatsapp", "chkContatoAlternativo", "chkAdvogadoTelefoneWhatsapp"):
        with contextlib.suppress(Exception):
            await page.locator(f"#{cid}").set_checked(False)
    # Radios DEPOIS do Consultar (ele reseta justiça gratuita/representante).
    for rid in ("rdoJusticaGratuitaSim", "rdoPossuiRepresentanteNao", "rdoAutorInternacaoHospNao",
                "rdoAutorPresoNao", "rdoRetencaoHonorarioContratualNao"):
        if not await _marcar_radio(page, rid):
            return f"Não foi possível marcar a opção {rid} na página de Partes."

    await _digitar(page, "#txtNumeroBeneficio", d["nb"])

    escolha = await page.evaluate(r"""(alvos) => {
        const norm = s => (s||'').normalize('NFD').replace(/[̀-ͯ]/g,'').trim().toUpperCase();
        const el = document.getElementById('selEspecialidade');
        const cands = [...el.options].filter(o => o.value && alvos.some(a => norm(o.text).startsWith(norm(a))));
        if (!cands.length) return null;
        const data = o => { const m = /(\d{2})\/(\d{2})\/(\d{4})/.exec(o.text); return m ? new Date(+m[3], +m[2]-1, +m[1]).getTime() : Infinity; };
        cands.sort((x, y) => data(x) - data(y));
        const o = cands[0];
        el.value = o.value;
        if (window.jQuery && jQuery(el).selectpicker) jQuery(el).selectpicker('refresh');
        el.dispatchEvent(new Event('change', {bubbles: true}));
        return o.text;
    }""", d.get("especialidades") or [])
    if not escolha:
        return "Especialidade da perícia não encontrada entre as opções do e-proc: " + ", ".join(d.get("especialidades") or ["(nenhuma informada)"]) + "."

    await page.evaluate("""() => {
        const el = document.getElementById('selProcuracaoPoderes'); if (!el) return;
        [...el.options].forEach(o => o.selected = true);
        if (window.jQuery && jQuery(el).selectpicker) jQuery(el).selectpicker('refresh');
        el.dispatchEvent(new Event('change', {bubbles: true}));
    }""")

    conf = await page.evaluate("""() => {
        const g = id => document.getElementById(id);
        return {jg: g('rdoJusticaGratuitaSim').checked, nb: g('txtNumeroBeneficio').value,
                loc: g('txtAutorLocalidade').value, tel: g('txtAutorTelefone').value,
                pod: [...g('selProcuracaoPoderes').selectedOptions].length};
    }""")
    if not conf["jg"] or re.sub(r"\D", "", conf["nb"]) != d["nb"]:
        return "Conferência da página de Partes falhou (justiça gratuita/NB não ficaram como esperado)."
    if len(re.sub(r"\D", "", conf["tel"] or "")) < 10:
        return ("O e-proc exige o telefone do(a) autor(a) e ele está vazio — preencha o telefone no modal "
                "e use \"Retomar de onde parou\" (os documentos já enviados ficam).")
    _log_passo(passos, f'Partes: CEP → {conf["loc"]} · tel {conf["tel"]} · NB {conf["nb"]} · {escolha} · '
                       f'{conf["pod"]} poder(es) da procuração · justiça gratuita Sim.')

    await page.locator("button:visible", has_text="Próxima").last.click()
    if not await _esperar_titulo(page, "Informações Adicionais"):
        return f'Não avançou para "Informações Adicionais" (página atual: {await _titulo(page)}).'
    return ""


async def _completar_partes_bi(page, d: dict, passos: list) -> str:
    """Retomada nas Partes do BI com o autor já reconhecido: confere CPF/NB/
    justiça gratuita/especialidade já preenchidos, completa telefone/e-mail
    que faltarem e avança — sem refazer o Consultar (que reseta a página)."""
    a = d["autor"]
    estado = await page.evaluate("""() => {
        const g = id => document.getElementById(id);
        const esp = g('selEspecialidade');
        return {cpf: g('txtAutorCpf').value, nb: g('txtNumeroBeneficio').value, tel: g('txtAutorTelefone').value,
                email: (g('txtAutorEmail') || {}).value || '', jg: g('rdoJusticaGratuitaSim').checked,
                esp: esp && esp.value ? esp.options[esp.selectedIndex].text : ''};
    }""")
    if re.sub(r"\D", "", estado["cpf"]) != re.sub(r"\D", "", a.get("cpf") or ""):
        return "A aba do e-proc é de outro autor (CPF diferente) — prepare de novo."
    if re.sub(r"\D", "", estado["nb"]) != re.sub(r"\D", "", d.get("nb") or "") or not estado["jg"] or not estado["esp"]:
        return "As Partes não estão completas (NB, justiça gratuita ou especialidade) — prepare de novo."
    if len(re.sub(r"\D", "", estado["tel"])) < 10:
        if len(re.sub(r"\D", "", a.get("telefone") or "")) < 10:
            return "O e-proc exige o telefone do(a) autor(a) — preencha no modal e retome."
        await _digitar(page, "#txtAutorTelefone", a["telefone"])
    if not estado["email"] and a.get("email"):
        await page.locator("#txtAutorEmail").fill(a["email"])
    for cid in ("chkAutorTelefoneWhatsapp", "chkContatoAlternativo", "chkAdvogadoTelefoneWhatsapp"):
        with contextlib.suppress(Exception):
            await page.locator(f"#{cid}").set_checked(False)
    tel = await page.locator("#txtAutorTelefone").input_value()
    if len(re.sub(r"\D", "", tel)) < 10:
        return "O telefone do(a) autor(a) não ficou preenchido no e-proc — confira na janela."
    _log_passo(passos, f"Partes completadas: tel {tel} · NB {estado['nb']} · {estado['esp']}.")
    await page.locator("button:visible", has_text="Próxima").last.click()
    if not await _esperar_titulo(page, "Informações Adicionais"):
        return f'Não avançou para "Informações Adicionais" (página atual: {await _titulo(page)}).'
    return ""


def _cpf_formatado(cpf: str) -> str:
    d = re.sub(r"\D", "", cpf or "")
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}" if len(d) == 11 else d


async def _id_campo_por_rotulo(page, rotulo: str) -> str:
    """id do campo VISÍVEL cujo <label> tem o texto `rotulo` (ex. "CPF:") —
    os formulários de partes do e-proc não têm ids estáveis documentados."""
    return await page.evaluate("""(alvo) => {
        const l = [...document.querySelectorAll('label')].find(l => l.offsetParent && l.innerText.trim() === alvo);
        const el = l && (l.htmlFor ? document.getElementById(l.htmlFor) : l.querySelector('input,select'));
        return el && el.id ? el.id : '';
    }""", rotulo)


async def _consultar_parte(page, tipo_pessoa: str, documento: str) -> str:
    """Formulário de consulta de partes (autores/réus): tipo de pessoa →
    `#txtCpfCnpj` → `#btnConsultarNome` ("Consultar" do formulário — o texto
    "Consultar os dados preenchidos" é só o title, não o nome acessível;
    erro visto em 28/10/2026). Devolve "cadastro" (e-proc abriu o cadastro de
    pessoa), "achou" ou "" (nada)."""
    doc_fmt = _doc_formatado(documento)
    await page.locator("#selTipoPessoa").select_option(tipo_pessoa)
    await page.wait_for_timeout(1000)
    campo = "#txtCpfCnpj" if await page.locator("#txtCpfCnpj").count() else \
        "#" + (await _id_campo_por_rotulo(page, "CPF:") or "txtCpfCnpj")
    await _digitar(page, campo, re.sub(r"\D", "", documento))
    await page.locator("#btnConsultarNome:visible").first.click()
    incluir = page.locator("tr", has_text=doc_fmt).locator("button", has_text="Incluir")
    for _ in range(40):
        await page.wait_for_timeout(500)
        if "pessoa_cadastrar" in (page.url or ""):
            return "cadastro"
        if await incluir.count():
            return "achou"
    return ""


async def _incluir_resultado(page, documento: str, nome: str, principal: bool) -> str:
    """Inclui a linha do resultado da busca (`#btnIncluir_N`/`#selPrincipalN`).
    Com mais de um cadastro para o mesmo CPF/CNPJ (o Pequeno Cotolengo tem 2),
    prefere o de razão social igual à do documento; senão o 1º. Devolve o nome
    incluído."""
    doc_fmt = _doc_formatado(documento)
    linhas = page.locator("tr", has_text=doc_fmt).filter(has=page.locator("button", has_text="Incluir"))
    n = await linhas.count()
    alvo = re.sub(r"[^a-z0-9 ]", " ", _n(nome or ""))
    alvo = re.sub(r"\s+", " ", alvo).strip()
    idx = 0
    for i in range(n):
        txt = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", _n(await linhas.nth(i).inner_text()))).strip()
        if alvo and alvo in txt:
            idx = i
            break
    linha = linhas.nth(idx)
    nome_tela = (await linha.locator("td").nth(2).inner_text()).strip()
    with contextlib.suppress(Exception):
        await linha.locator("select").first.select_option("S" if principal else "N")
    await linha.locator("button", has_text="Incluir").first.click()
    return nome_tela


async def _definir_representacao(page, documento: str, tipo: str, atua_como_parte: bool | None = None) -> str:
    """"Definir" (coluna Tipo Representação) da linha da parte → janela
    "Informações da Representação" (iframe `representacao_peticao/
    autores_subform`, lista `#opcoesSelect` com grupos Representados/
    Representantes) → escolhe `tipo` → "Atua também como parte?" (só
    representante) → Salvar. Confere o texto gravado na linha."""
    doc_fmt = _doc_formatado(documento)
    linha = page.locator("tr", has_text=doc_fmt).filter(has=page.locator("select:has(option[value='6'])"))
    # Clique pelo DOM: a linha MAIS INTERNA com o CPF/CNPJ e a gratuidade, e o
    # controle cujo texto é "Definir" (ou o lápis "alterar", se já definido).
    # O locator `tr >> button:has-text("Definir")` não resolveu no 1º teste ao
    # vivo (29/10/2026) — se falhar de novo, o erro traz o HTML da linha.
    diag = await page.evaluate("""(doc) => {
        const linhas = [...document.querySelectorAll('tr')].filter(tr =>
            tr.innerText.includes(doc) && [...tr.querySelectorAll('select option')].some(o => o.value === '6')
            && ![...tr.querySelectorAll('tr')].some(t => t.innerText.includes(doc)));
        const tr = linhas[0];
        if (!tr) return {ok: false, motivo: 'linha não encontrada'};
        const ctrls = [...tr.querySelectorAll('button, a, input[type=button], img, i, span[onclick]')];
        const alvo = ctrls.find(e => (e.innerText || e.value || '').trim() === 'Definir')
                  || ctrls.find(e => /definir|altera|edit/i.test((e.title || '') + (e.getAttribute('onclick') || '') + (e.className || '')));
        if (!alvo) return {ok: false, motivo: 'controle "Definir" não encontrado',
                           controles: ctrls.map(e => e.tagName + ':' + (e.innerText || e.value || e.title || '').trim()),
                           html: tr.outerHTML.slice(0, 1500)};
        alvo.scrollIntoView({block: 'center'});
        setTimeout(() => alvo.click(), 50);
        return {ok: true};
    }""", doc_fmt)
    if not diag.get("ok"):
        _log.warning("Definir representação — %s", diag)
        return (f'Não consegui abrir "Definir" (Tipo Representação) da linha {doc_fmt}: {diag.get("motivo")}'
                + (f' — controles na linha: {", ".join(diag.get("controles") or [])}' if diag.get("controles") else "") + ".")
    frame = None
    for _ in range(30):
        await page.wait_for_timeout(500)
        for f in page.frames:
            with contextlib.suppress(Exception):
                if await f.locator("#opcoesSelect").count():
                    frame = f
                    break
        if frame:
            break
    if frame is None:
        return "A janela \"Informações da Representação\" não abriu."
    if not await _selecionar_por_rotulo(frame, "#opcoesSelect", tipo):
        opcoes = await frame.evaluate("() => [...document.getElementById('opcoesSelect').options].map(o => o.text)")
        return f'Tipo de representação "{tipo}" não disponível (opções: {", ".join(opcoes)}).'
    await page.wait_for_timeout(800)
    if atua_como_parte is not None:
        radio = frame.locator(f"input[name='selAtuaComoParte'][value='{'S' if atua_como_parte else 'N'}']")
        for _ in range(10):
            if await radio.count() and await radio.first.is_visible():
                break
            await page.wait_for_timeout(300)
        if not await radio.count():
            return 'Opção "Atua também como parte?" não apareceu.'
        await radio.first.check(force=True)
    await frame.locator("button:has-text('Salvar')").first.click()
    for _ in range(30):
        await page.wait_for_timeout(500)
        txt = await linha.first.inner_text() if await linha.count() else ""
        if _n(tipo)[:20] in _n(txt):
            return ""
    return f'A representação "{tipo}" não ficou gravada na linha {doc_fmt}.'


async def _representacao(page, a: dict, rep: dict, passos: list) -> str:
    """Autor representado + representante (curador) — ver
    `_etapa3_autores_generico`. O vínculo representante→representado é
    automático quando há um único representado na tabela."""
    doc = rep.get("documento") or ""
    if not re.sub(r"\D", "", doc):
        return "Há representante (curatela) mas o CPF/CNPJ dele está vazio — preencha no modal."
    erro = await _definir_representacao(page, a["cpf"], rep.get("tipo_autor") or "Civilmente Incapaz - Art. 110, 8.213/91")
    if erro:
        return "Autor(a): " + erro
    tipo_pessoa = rep.get("tipo_pessoa") or ("PJ" if len(re.sub(r"\D", "", doc)) == 14 else "PF")
    achou = await _consultar_parte(page, tipo_pessoa, doc)
    if achou == "cadastro" and tipo_pessoa == "PF" and rep.get("cadastro"):
        # CPF não cadastrado: mesma página de cadastro do autor, com os dados
        # da qualificação conferida (pedido do Defensor, 30/10/2026).
        await page.wait_for_load_state("domcontentloaded")
        erro = await _cadastrar_pessoa(page, rep["cadastro"], passos, pagina_inteira=True)
        if erro:
            return "Representante: " + erro
        incluir = page.locator("tr", has_text=_doc_formatado(doc)).locator("button", has_text="Incluir")
        for _ in range(30):
            if await incluir.count():
                achou = "achou"
                break
            await page.wait_for_timeout(500)
    if achou != "achou":
        return (f"O representante {rep.get('nome') or ''} ({_doc_formatado(doc)}) não está cadastrado no e-proc — "
                "cadastre-o na janela do e-proc (botão Novo) e prepare de novo.")
    principal = rep.get("principal") in (True, "true", "S", "Sim")
    nome_tela = await _incluir_resultado(page, doc, rep.get("nome") or "", principal=principal)
    linha = page.locator("tr", has_text=_doc_formatado(doc)).filter(has=page.locator("select:has(option[value='6'])"))
    for _ in range(30):
        await page.wait_for_timeout(500)
        if await linha.count():
            break
    else:
        return "O representante não apareceu na tabela de partes do ajuizamento."
    erro = await _definir_representacao(page, doc, rep.get("tipo_representante") or "Curador",
                                        atua_como_parte=bool(rep.get("atua_como_parte")))
    if erro:
        return "Representante: " + erro
    _log_passo(passos, f'Representação: autor(a) "{rep.get("tipo_autor")}" · {nome_tela} ({_doc_formatado(doc)}) '
                       f'"{rep.get("tipo_representante")}", principal: {"Sim" if principal else "Não"}, atua como parte: '
                       f'{"Sim" if rep.get("atua_como_parte") else "Não"}.')
    return ""


def _doc_formatado(documento: str) -> str:
    d = re.sub(r"\D", "", documento or "")
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return _cpf_formatado(d)


async def _etapa3_autores_generico(page, d: dict, passos: list) -> str:
    """Fluxo genérico, etapa "Partes (autores)": PF → CPF → Consultar →
    (cadastro de pessoa, se o CPF não existir) → Incluir como principal →
    Justiça Gratuita "Requerida". Sem representante, Representação e Inf.
    Extra/Benefício ficam em branco (regra do Defensor, 23/10/2026). Com
    representante (curatela — 28/10/2026): autor "Civilmente Incapaz - Art.
    110, 8.213/91"; curador incluído como outra parte (não principal), tipo
    "Curador", "Atua também como parte?" = Não."""
    a = d["autor"]
    cpf_fmt = _cpf_formatado(a["cpf"])
    jg = page.locator("tr", has_text=cpf_fmt).locator("select:has(option[value='6'])")
    # Retomada (05/12/2026): o(a) autor(a) já pode estar na tabela de partes —
    # não consulta nem inclui de novo.
    ja_incluido = bool(await jg.count())
    if ja_incluido:
        _log_passo(passos, f"Parte autora {a.get('nome') or cpf_fmt} já estava incluída — seguindo.")
    else:
        achou = await _consultar_parte(page, "PF", a["cpf"])
        if achou == "cadastro":
            await page.wait_for_load_state("domcontentloaded")
            erro = await _cadastrar_pessoa(page, a, passos, pagina_inteira=True)
            if erro:
                return erro
            incluir = page.locator("tr", has_text=cpf_fmt).locator("button", has_text="Incluir")
            for _ in range(10):
                if await incluir.count():
                    achou = "achou"
                    break
                await page.wait_for_timeout(500)
            else:
                # Ao voltar do cadastro o e-proc NÃO refaz a busca (caso real do
                # PAJ 2026/029-03485, 05/12/2026: cadastro salvo e "CPF não
                # localizado") — consulta de novo, agora o CPF existe na base.
                achou = await _consultar_parte(page, "PF", a["cpf"])
        if achou != "achou":
            return f"O e-proc não localizou o CPF {cpf_fmt} do(a) autor(a) para incluir."
        await _incluir_resultado(page, a["cpf"], a.get("nome") or "", principal=True)

    for _ in range(30):
        await page.wait_for_timeout(500)
        if await jg.count():
            break
    else:
        return "O(a) autor(a) não apareceu na tabela de partes do ajuizamento."

    # Representação ANTES da gratuidade: incluir o representante recarrega a página.
    rep = d.get("representante") or {}
    if rep.get("presente"):
        erro = await _representacao(page, a, rep, passos)
        if erro:
            return erro

    await jg.first.select_option("6")
    if await jg.first.input_value() != "6":
        return 'Não foi possível marcar Justiça Gratuita "Requerida".'
    _log_passo(passos, f"Parte autora: {a.get('nome') or cpf_fmt} ({cpf_fmt}), principal · justiça gratuita Requerida.")

    await page.locator("#btnProxima:visible").first.click()
    if not await _esperar_titulo(page, "Réus"):
        return f'Não avançou para "Partes (Réus)" (página atual: {await _titulo(page)}).'
    return ""


async def _capturar_entidades(page, passos: list) -> None:
    """"Listar todas as entidades" (botão ao lado de #txtEntidade) → grava a
    lista para o card do réu do modal (services.peticao_inicial_service.
    entidades_eproc). Falha aqui nunca derruba a preparação."""
    try:
        botao = page.locator("#btnListarTodosEntidade:visible, button[title='Listar todas as entidades']:visible")
        if not await botao.count():
            return
        await botao.first.click()
        nomes: list[str] = []
        for _ in range(16):
            await page.wait_for_timeout(500)
            nomes = await page.evaluate("""() => {
                const caixas = [...document.querySelectorAll('[id*="ntidade"]')].filter(e => e.offsetParent && e.tagName !== 'INPUT' && e.tagName !== 'BUTTON');
                const lis = caixas.flatMap(c => [...c.querySelectorAll('li')]);
                return [...new Set(lis.map(li => li.innerText.trim()).filter(Boolean))];
            }""")
            if len(nomes) > 1:
                break
        await page.keyboard.press("Escape")
        await page.locator("#txtEntidade").fill("")
        if len(nomes) > 1:
            from services import peticao_inicial_service as pis
            pis.gravar_entidades_eproc(nomes)
            _log_passo(passos, f"Lista de entidades do e-proc atualizada ({len(nomes)}).")
    except Exception:  # noqa: BLE001
        _log.warning("captura da lista de entidades do e-proc falhou", exc_info=True)


async def _etapa4_reus_generico(page, d: dict, passos: list) -> str:
    """Fluxo genérico, etapa "Partes (Réus)": Entidade → INSS (autocomplete
    #txtEntidade) → principal → Incluir. A tela pode abrir com PF e um alert
    "Escolha uma entidade." (dispensado pelo hook)."""
    reu = d.get("reu") or "INSTITUTO NACIONAL DO SEGURO SOCIAL - INSS"
    # Retomada (05/12/2026): réu já incluído na tabela → só avança.
    if await page.locator("tr", has_text=reu).filter(has=page.locator("select, button, a")).count():
        _log_passo(passos, f"Parte ré {reu} já estava incluída — seguindo.")
        await page.locator("#btnProxima:visible").first.click()
        if not await _esperar_titulo(page, "Informações"):
            return f'Não avançou para "Informações Adicionais" (página atual: {await _titulo(page)}).'
        return ""
    await page.locator("#selTipoPessoa").select_option("ENT")
    await page.wait_for_timeout(1000)
    await _capturar_entidades(page, passos)
    campo = page.locator("#txtEntidade")
    await campo.click()
    await campo.fill("")
    await campo.type(re.sub(r"\s*-\s*\w+$", "", reu)[:28], delay=30)
    item = page.locator("li:visible", has_text=reu)
    for _ in range(20):
        await page.wait_for_timeout(500)
        if await item.count():
            break
    else:
        return f'Entidade "{reu}" não apareceu na busca do e-proc.'
    await item.first.click()
    await page.wait_for_timeout(500)
    if _n(await campo.input_value()) != _n(reu):
        return f'A entidade "{reu}" não ficou selecionada.'
    await page.evaluate("""() => {
        const b = document.getElementById('btnIncluirEnt');
        let c = b && b.parentElement;
        for (let i = 0; c && i < 4; i++, c = c.parentElement) {
            const s = [...c.querySelectorAll('select')].find(s => s.id !== 'selTipoPessoa' && [...s.options].some(o => o.value === 'S'));
            if (s) { s.value = 'S'; s.dispatchEvent(new Event('change', {bubbles: true})); return; }
        }
    }""")
    await page.locator("#btnIncluirEnt").click()
    linha = page.locator("tr", has_text=reu)
    for _ in range(30):
        await page.wait_for_timeout(500)
        if await linha.count():
            break
    else:
        return f'"{reu}" não apareceu na tabela de partes rés.'
    _log_passo(passos, f"Parte ré: {reu}, principal.")

    await page.locator("#btnProxima:visible").first.click()
    if not await _esperar_titulo(page, "Informações Adicionais"):
        return f'Não avançou para "Informações Adicionais" (página atual: {await _titulo(page)}).'
    return ""


async def _etapa3_partes_conforme_fluxo(page, d: dict, passos: list) -> str:
    """O assunto escolhido decide o formulário: BI (campo NB) ou genérico
    (`acao=processo_cadastrar_3_autor`). Confere com o fluxo do plano."""
    if await page.locator("#txtNumeroBeneficio").count():
        if not re.sub(r"\D", "", d.get("nb") or "") or not d.get("especialidades"):
            return ("O e-proc abriu o formulário de benefício por incapacidade (NB + especialidade), "
                    "mas o plano não tem NB/especialidade — escolha o fluxo \"Benefício por incapacidade\" no modal.")
        return await _etapa3_partes(page, d, passos)
    if "processo_cadastrar_3_autor" in (page.url or ""):
        erro = await _etapa3_autores_generico(page, d, passos)
        return erro or await _etapa4_reus_generico(page, d, passos)
    return f"Etapa de partes não reconhecida ({await _titulo(page)})."


_CHECKBOXES_ETAPA4 = ["chkDoencaGrave", "chkCautAntecTutela", "chkIntervMinisterioPublico", "chkDeficiente",
                      "chkCrianca", "chkPessoaComTEA", "chkPessoaLei14289", "chkJuizoDigital",
                      "chkDesinteresseTA", "chkAtendeReqLei8213_91", "chkDemandaComplexa"]


async def _etapa4_informacoes(page, d: dict, passos: list) -> str:
    """Última etapa (4 de 4 no BI, 5 de 5 no genérico — mesma
    `acao=processo_cadastrar_4`). No genérico não há o art. 129-A; prioridade
    de idoso vem marcada e travada pelo próprio e-proc."""
    # Marcações escolhidas no modal (seção Processo › Informações adicionais,
    # 30/10/2026); plano antigo sem elas: regra de sempre (tutela + 129-A).
    info = d.get("info_adicionais") or {}
    # Lê as opções que a tela tem HOJE (o e-proc pode criar novas) e as
    # registra para o modal (services.peticao_inicial_service).
    vistas = []
    with contextlib.suppress(Exception):
        vistas = await page.evaluate("""() => [...document.querySelectorAll('input[type=checkbox][id^="chk"]')]
            .filter(c => c.offsetParent)
            .map(c => ({id: c.id, rotulo: ((document.querySelector('label[for="' + c.id + '"]') || c.closest('label') || c.parentElement || {}).innerText || '').trim()}))""")
        from services import peticao_inicial_service as pis
        novos = pis.gravar_info_adicionais_vistas(vistas, d.get("fluxo") or "")
        if novos:
            _log_passo(passos, "⚠ Opção(ões) nova(s) em Informações Adicionais no e-proc, deixada(s) desmarcada(s): "
                               + ", ".join(novos) + " — já aparece(m) no modal para as próximas preparações.")
    marcadas = []
    for cid in list(dict.fromkeys(_CHECKBOXES_ETAPA4 + [v["id"] for v in vistas if v.get("id") != "chkIdosoVisual"])):
        loc = page.locator(f"#{cid}")
        if not await loc.count() or not await loc.is_enabled():
            continue
        if info:
            marcar = bool(info.get(cid))
        else:
            marcar = (cid == "chkAtendeReqLei8213_91") or (cid == "chkCautAntecTutela" and bool(d.get("tutela")))
        await loc.set_checked(marcar)
        if marcar:
            marcadas.append(cid.replace("chk", ""))
    _log_passo(passos, "Informações adicionais marcadas: " + (", ".join(marcadas) or "nenhuma") + ".")
    return ""


def _abas_etapa4(ctx) -> list:
    return [p for p in ctx.pages if _ACAO_ETAPA4 in (p.url or "")]


async def preparar(plano: dict) -> dict:
    """`plano` = {"documentos": [{"caminho_abs", "tipo"}...], "dados": {...}}
    (ver services.peticao_inicial_service.montar_plano + ajustes do modal).
    Para na etapa "Informações Adicionais", sem Finalizar."""
    passos: list = []
    async with ec._browser_lock:
        browser, pagina_ref = await ec._connect()
        ctx = pagina_ref.context
        # no máximo 1 preparação aberta (evita reencontrar a aba errada no ajuizar)
        for p in _abas_etapa4(ctx):
            with contextlib.suppress(Exception):
                await p.close()
        page = await ctx.new_page()
        try:
            # Painel do Procurador pelo link assinado (o menu completo, com
            # "Petição Inicial", não está na tela de erro de `controlador.php`
            # puro); sessão caída = entra sozinho (credenciais do MCP do e-proc).
            await ec._ir_para_inicio(page, 1000)
            if not ec._status_dict(page.url)["logado"] and await ec._garantir_login(page):
                await ec._ir_para_inicio(page, 1000)
            if not ec._status_dict(page.url)["logado"]:
                return {"ok": False, "passos": passos,
                        "erro": "Sessão do e-proc não está logada — clique no selo do e-proc (topo) para entrar e tente de novo."}
            if not await page.evaluate(_JS_CLICAR_MENU, "Petição Inicial"):
                return {"ok": False, "passos": passos, "erro": 'Menu "Petição Inicial" não encontrado no e-proc.'}
            if not await _esperar_titulo(page, "Informações do processo"):
                return {"ok": False, "passos": passos, "erro": f"Tela inicial do peticionamento não abriu ({await _titulo(page)})."}
            _log_passo(passos, "Tela \"Petição Inicial\" aberta.")

            erro = await _garantir_apoio_ia(page, passos)
            if erro:
                return {"ok": False, "passos": passos, "erro": erro, "etapa": await _titulo(page)}

            # Sempre apaga os pendentes e envia tudo de novo — segurança preferida
            # pelo Defensor à conferência dos já enviados (29/10/2026).
            res = await _limpar_documentos_pendentes(page, passos)
            if not res["ok"]:
                return {"ok": False, "passos": passos, "erro": res["erro"]}

            d = plano["dados"]
            for etapa in (lambda: _upload_e_tipos(page, plano["documentos"], passos),
                          lambda: _etapa1_enderecamento(page, d, passos),
                          lambda: _etapa2_assunto(page, d, passos),
                          lambda: _etapa3_partes_conforme_fluxo(page, d, passos),
                          lambda: _etapa4_informacoes(page, d, passos)):
                erro = await etapa()
                if erro:
                    return {"ok": False, "passos": passos, "erro": erro, "etapa": await _titulo(page),
                            "retomavel": bool(await _etapa_retomavel(page))}

            with contextlib.suppress(Exception):
                await page.bring_to_front()
                await ec._maximizar_janela(page)
            _log_passo(passos, "Petição preparada para conferência — parada antes de \"Finalizar\".")
            return {"ok": True, "passos": passos, "etapa": await _titulo(page)}
        except Exception as e:  # noqa: BLE001
            _log.exception("preparar petição inicial")
            return {"ok": False, "passos": passos, "erro": f"{type(e).__name__}: {e}"[:400],
                    "etapa": await _titulo(page), "retomavel": bool(await _etapa_retomavel(page))}
        finally:
            with contextlib.suppress(Exception):
                await browser.close()


# ---- Retomar de onde parou (05/12/2026) -------------------------------------
# A aba da preparação continua aberta no e-proc quando uma etapa falha. Das
# PARTES em diante (fluxo genérico) dá para continuar nela, sem reenviar
# documentos nem refazer endereçamento/assunto: cada etapa confere o que já
# está feito (autor/réu já incluídos) antes de agir.

async def _etapa_retomavel(page) -> str:
    """"cadastro_autor" | "autores" | "reus" | "informacoes" | "" (não dá).
    Decide pelo PARÂMETRO acao da URL (não por substring: a página de cadastro
    de pessoa carrega "acao_origem=processo_cadastrar_3_autor")."""
    try:
        from urllib.parse import parse_qs, urlsplit
        q = parse_qs(urlsplit(page.url or "").query)
        acao = (q.get("acao") or [""])[0]
        origem = (q.get("acao_origem") or [""])[0]
        if acao.startswith(_ACAO_ETAPA4):
            return "informacoes"
        if acao == "pessoa_cadastrar" and origem == "processo_cadastrar_3_autor":
            return "cadastro_autor"
        if await page.locator("#txtNumeroBeneficio").count():
            # fluxo de BI: refazer a etapa inteira não é idempotente; mas, com o
            # autor JÁ reconhecido (parou só por falta de telefone etc.), dá
            # para completar os contatos e seguir (10/12/2026).
            if (await page.locator("#txtAutorNome").input_value()).strip():
                return "partes_bi"
            return ""
        if acao == "processo_cadastrar_3_autor":
            return "autores"
        if "Réus" in (await _titulo(page)) or acao.startswith("processo_cadastrar_3_reu"):
            return "reus"
    except Exception:  # noqa: BLE001
        pass
    return ""


async def retomar(plano: dict) -> dict:
    """Continua a preparação na aba que parou (mesmo `plano` do preparar; os
    documentos não são usados). Para antes de "Finalizar", como o preparar."""
    passos: list = []
    async with ec._browser_lock:
        browser, pagina_ref = await ec._connect()
        page = None
        try:
            abas = [p for p in pagina_ref.context.pages if "processo_cadastrar" in (p.url or "")]
            if not abas:
                return {"ok": False, "passos": passos,
                        "erro": "Não encontrei no e-proc a aba da petição que estava sendo preparada — prepare de novo."}
            page = abas[-1]
            etapa = await _etapa_retomavel(page)
            if not etapa:
                return {"ok": False, "passos": passos, "etapa": await _titulo(page),
                        "erro": f"A preparação parou numa etapa que não dá para retomar ({await _titulo(page)}) — prepare de novo."}
            _log_passo(passos, f"Retomando a preparação em: {await _titulo(page)}.")
            d = plano["dados"]
            seq = []
            if etapa == "cadastro_autor":
                # parou no cadastro de pessoa (ex.: endereço não entrou): conclui o
                # cadastro e segue com autores (inclusão) → réus → informações
                seq.append(lambda: _cadastrar_pessoa(page, d["autor"], passos, pagina_inteira=True))
                seq.append(lambda: _etapa3_partes_conforme_fluxo(page, d, passos))
            elif etapa == "autores":
                seq.append(lambda: _etapa3_partes_conforme_fluxo(page, d, passos))
            elif etapa == "partes_bi":
                seq.append(lambda: _completar_partes_bi(page, d, passos))
            elif etapa == "reus":
                seq.append(lambda: _etapa4_reus_generico(page, d, passos))
            seq.append(lambda: _etapa4_informacoes(page, d, passos))
            for passo in seq:
                erro = await passo()
                if erro:
                    return {"ok": False, "passos": passos, "erro": erro, "etapa": await _titulo(page),
                            "retomavel": bool(await _etapa_retomavel(page))}
            with contextlib.suppress(Exception):
                await page.bring_to_front()
                await ec._maximizar_janela(page)
            _log_passo(passos, "Petição preparada para conferência — parada antes de \"Finalizar\".")
            return {"ok": True, "passos": passos, "etapa": await _titulo(page)}
        except Exception as e:  # noqa: BLE001
            _log.exception("retomar petição inicial")
            return {"ok": False, "passos": passos, "erro": f"{type(e).__name__}: {e}"[:400],
                    "etapa": await _titulo(page) if page else "",
                    "retomavel": bool(page and await _etapa_retomavel(page))}
        finally:
            with contextlib.suppress(Exception):
                await browser.close()


_JS_DADOS_FINALIZADO = """() => {
    const t = id => ((document.getElementById(id)||{}).innerText||'').trim();
    const txt = document.body.innerText;
    const pega = (rot) => { const m = new RegExp(rot + '\\\\s*\\\\n\\\\s*([^\\\\n]+)').exec(txt); return m ? m[1].trim() : ''; };
    return {numero: t('lblDesNumProcesso'), chave: t('lblDesChaveConsulta'),
            classe: pega('Classe'), magistrado: pega('Magistrado'), texto: txt};
}"""


def _sem_acento(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "")
    return re.sub(r"\s+", " ", "".join(c for c in s if not unicodedata.combining(c))).upper().strip()


async def _ja_distribuido(ctx, autor_esperado: str) -> dict | None:
    """O usuário clicou "Finalizar/Confirmar" à mão no e-proc (07/12/2026): a
    aba preparada já virou "Processo distribuído". Lê nº/chave dessa tela, desde
    que o autor seja o deste PAJ — assim o painel segue a rotina sem distribuir
    de novo."""
    alvo = _sem_acento(autor_esperado)
    if not alvo:
        return None
    achados = []
    for p in ctx.pages:
        if "processo_finalizado" not in (p.url or ""):
            continue
        with contextlib.suppress(Exception):
            d = await p.evaluate(_JS_DADOS_FINALIZADO)
            if d.get("numero") and alvo in _sem_acento(d.pop("texto", "")):
                achados.append(d)
    return achados[-1] if len(achados) == 1 else None


async def ajuizar(autor_esperado: str = "") -> dict:
    """Finalizar + "Confirmar ajuizamento" na aba preparada — DISTRIBUI o
    processo (irreversível). Devolve nº/chave/classe/magistrado."""
    async with ec._browser_lock:
        browser, pagina_ref = await ec._connect()
        try:
            abas = _abas_etapa4(pagina_ref.context)
            if not abas:
                ja = await _ja_distribuido(pagina_ref.context, autor_esperado)
                if ja:
                    return {"ok": True, "ja_distribuido": True, **ja}
                return {"ok": False, "erro": "Aba da petição preparada não encontrada — prepare de novo."}
            if len(abas) > 1:
                return {"ok": False, "erro": f"{len(abas)} abas de petição inicial abertas — feche as extras e prepare de novo."}
            page = abas[0]
            await page.bring_to_front()
            await page.locator("#btnSalvar:visible").first.click()

            frame_conf = None
            for _ in range(40):
                await page.wait_for_timeout(500)
                for f in page.frames:
                    with contextlib.suppress(Exception):
                        if await f.locator("#sbmConfirmar").count():
                            frame_conf = f
                            break
                if frame_conf:
                    break
            if not frame_conf:
                return {"ok": False, "erro": "O modal de conferência não abriu após \"Finalizar\" — confira a janela do e-proc."}

            async with ec._com_dialogo_aceito(page):
                await frame_conf.locator("#sbmConfirmar").click()
                for _ in range(120):
                    await page.wait_for_timeout(500)
                    if "processo_finalizado" in (page.url or ""):
                        break
            if "processo_finalizado" not in (page.url or ""):
                return {"ok": False, "erro": "Não chegou à tela \"Processo distribuído\" — NÃO repita sem conferir no e-proc se o processo foi distribuído.",
                        "url": page.url}
            await page.wait_for_timeout(800)
            dados = await page.evaluate("""() => {
                const t = id => ((document.getElementById(id)||{}).innerText||'').trim();
                const txt = document.body.innerText;
                const pega = (rot) => { const m = new RegExp(rot + '\\\\s*\\\\n\\\\s*([^\\\\n]+)').exec(txt); return m ? m[1].trim() : ''; };
                return {numero: t('lblDesNumProcesso'), chave: t('lblDesChaveConsulta'),
                        classe: pega('Classe'), magistrado: pega('Magistrado')};
            }""")
            if not dados.get("numero"):
                return {"ok": False, "erro": "Processo distribuído, mas não consegui ler o número na tela — copie do e-proc.", **dados}
            return {"ok": True, **dados}
        except Exception as e:  # noqa: BLE001
            _log.exception("ajuizar petição inicial")
            return {"ok": False, "erro": f"{type(e).__name__}: {e}"[:400] + " — confira no e-proc se o processo foi distribuído antes de repetir."}
        finally:
            with contextlib.suppress(Exception):
                await browser.close()


def resolver_documentos(paj_norm: str, arquivos: list[dict]) -> list[dict]:
    """[{caminho: "Ajuizamento/x.pdf", tipo}] → com caminho absoluto, restrito
    à pasta do PAJ."""
    from services.peticao_inicial_service import nome_aceito_eproc
    base = (Path(config.PAJS_DIR) / paj_norm).resolve()
    docs = []
    for a in arquivos:
        p = (base / a["caminho"]).resolve()
        if base not in p.parents:
            raise ValueError(f"Caminho fora do PAJ: {a['caminho']}")
        # rede de segurança: nome que o e-proc recusa (ex.: parênteses) é
        # renomeado aqui também — o modal pode ter sido aberto antes da correção
        novo = p.with_name(nome_aceito_eproc(p.name))
        if novo != p:
            if p.exists() and not novo.exists():
                p.rename(novo)
            if novo.exists():
                _log_passo([], f"Arquivo renomeado para o e-proc: {p.name} → {novo.name}")
                p = novo
        docs.append({"caminho_abs": str(p), "tipo": a["tipo"]})
    return docs


async def preparacao_interrompida() -> dict:
    """Há uma preparação parada numa etapa retomável? Só OLHA as abas do
    navegador do e-proc se ele já estiver aberto (não abre nem navega) — usado
    pelo modal ao abrir, para oferecer "Retomar de onde parou" (05/12/2026)."""
    import urllib.request
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{ec._CDP_PORT}/json/version", timeout=1).read()
    except Exception:  # noqa: BLE001
        return {"retomavel": False}
    async with ec._browser_lock:
        pw = await ec._pw_start()
        browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{ec._CDP_PORT}")
        try:
            abas = [p for ctx in browser.contexts for p in ctx.pages if "processo_cadastrar" in (p.url or "")]
            if not abas:
                return {"retomavel": False}
            page = abas[-1]
            etapa = await _etapa_retomavel(page)
            return {"retomavel": bool(etapa), "etapa": etapa, "titulo": await _titulo(page)}
        finally:
            with contextlib.suppress(Exception):
                await browser.close()
