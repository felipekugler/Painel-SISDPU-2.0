// Botão "Preparar Petição Inicial no eproc" (página do PAJ) — fluxo de
// BENEFÍCIO POR INCAPACIDADE ensinado ao vivo pelo Defensor em 2026-10-08 (ver
// Estrutura de Construção/APRENDIZADO_PETICAO_INICIAL_EPROC.md).
//
// Fases do modal:
//   plano      → arquivos da pasta Ajuizamento com o TIPO do e-proc sugerido +
//                dados extraídos da inicial/PAJ, tudo editável;
//   preparando → automação percorre o assistente do e-proc e PARA antes de
//                "Finalizar" (nada distribuído);
//   preparado  → aviso "Petição preparada para conferência" + botão
//                "Prosseguir com ajuizamento";
//   pos        → ajuizamento real (nº + chave) → gerenciamento do processo
//                (procurador padrão) → movimentação "Petição inicial" no
//                SISDPU (docx anexo, tramita p/ a caixa escolhida em "Após o ajuizamento") pelo próprio console
//                "Ações no SISDPU" da página (executar(true) — recarrega a
//                página ao final; o resumo volta pelo sessionStorage).
const DESC_TRAM_COM_CHAVE = 'Processo ajuizado. Cadastrar chave. Comunicar assistido';
const DESC_TRAM_SEM_CHAVE = 'Processo ajuizado. Comunicar assistido';
// Caixa para onde o PAJ tramita depois da movimentação "Petição inicial" —
// escolhida na seção "Após o ajuizamento" e lembrada entre PAJs (11/12/2026;
// antes era fixa em AJUIZADOS). Sem escolha salva, o padrão é PREV_DIVCOM.
const CHAVE_TRAMITAR_PARA = 'painel_peticao_inicial_tramitar_para';
const TRAMITAR_PADRAO = /PREV_DIVCOM/i;

function peticaoInicialApp(pajNorm, pajLabel, modoPagina = false) {
    const CHAVE_FIM = 'painel_peticao_inicial_fim_' + pajNorm;
    // Página própria → página do PAJ: a petição já preparada no e-proc segue
    // para o ajuizamento lá (o console "Ações no SISDPU" do pós-ajuizamento
    // mora na página do PAJ). 27/11/2026.
    const CHAVE_PREPARADO = 'painel_peticao_inicial_preparado_' + pajNorm;
    return {
        modoPagina, visor: null, podeRetomar: false, retomavelTitulo: '', visorExpandido: false, _tSalvar: null,
        // Edição dos PDFs (página própria, 27/11/2026) — services/ajuizamento_pdf_service
        ultimaOp: null, limiteBytes: 9 * 1024 * 1024, opRodando: false, visorPausado: false,
        ordemPendente: false, _tOrganizar: null,
        arrasto: null, alvoDrop: null,  // arrastar e soltar (07/12/2026)
        ed: { tipo: null },
        aberto: false, fase: 'plano', carregando: false, erro: '',
        arquivos: [], renomeados: [], dados: null, tiposTodos: [], estadosCivis: [], especialidadesConhecidas: [],
        representados: [], representantes: [], entidades: [], entidadesEm: '', infoAdicionaisOpcoes: [],
        assuntos: { principais: [], complementares: [], principais_em: '', complementares_em: '' }, buscaCompl: '',
        localidades: [], caixasTramitacao: [], tramitarPara: '', jaAjuizada: null, novoAjuizamento: false, passos: [], etapaFinal: '', resultado: null, posLog: [], posErro: '',
        // Revisão UNIFICADA pós-ajuizamento (16/10/2026): todas as fichas do
        // SIS-DPU 2.0 num só modal, uma confirmação para tudo.
        revisao: { carregando: false, cadastro: [], jaVinculado: false, mov: [], erros: [] }, _decidir: null,

        init() {
            if (this._iniciado) return;
            this._iniciado = true;
            if (this.modoPagina) {
                this.abrir();
                window.addEventListener('keydown', (ev) => {
                    if (!this.visor || this.ed.tipo || ev.altKey || ev.ctrlKey || ev.metaKey) return;
                    if (/^(INPUT|SELECT|TEXTAREA)$/.test((ev.target && ev.target.tagName) || '') || (ev.target && ev.target.isContentEditable)) return;
                    if (ev.key === 'ArrowLeft') { ev.preventDefault(); this.navegar(-1); }
                    if (ev.key === 'ArrowRight') { ev.preventDefault(); this.navegar(1); }
                });
                return;
            }
            try {
                const prep = sessionStorage.getItem(CHAVE_PREPARADO);
                if (prep) {
                    sessionStorage.removeItem(CHAVE_PREPARADO);
                    const s = JSON.parse(prep);
                    Object.assign(this, { arquivos: s.arquivos || [], dados: s.dados, passos: s.passos || [],
                                          etapaFinal: s.etapaFinal || '', novoAjuizamento: !!s.novoAjuizamento,
                                          jaAjuizada: s.jaAjuizada || null });
                    this.fase = 'preparado'; this.aberto = true;
                    return;
                }
            } catch (e) {}
            try {
                const salvo = sessionStorage.getItem(CHAVE_FIM);
                if (salvo) {
                    sessionStorage.removeItem(CHAVE_FIM);
                    const s = JSON.parse(salvo);
                    // nº + chave já estão no card — não repete no log (registros antigos traziam)
                    this.resultado = s.resultado;
                    this.passos = s.passos || [];
                    this.posLog = (s.posLog || []).filter((l) => !/^Processo distribu[íi]do:/.test(l.msg || ''));
                    this.posLog.push({ ok: true, msg: 'Movimentação "Petição inicial" executada no SISDPU (ver Histórico/Movimentações).' });
                    this.fase = 'fim'; this.aberto = true;
                }
            } catch (e) {}
        },

        async abrir() {
            this.aberto = true; this.fase = 'plano'; this.erro = ''; this.carregando = true;
            this.passos = []; this.resultado = null; this.posLog = []; this.posErro = '';
            this.jaAjuizada = null; this.novoAjuizamento = false;
            try {
                const resp = await fetch('/api/peticao-inicial/plano/' + encodeURIComponent(pajNorm));
                const j = await resp.json();
                if (!j.ok) { this.erro = j.erro || 'Falha ao montar o plano.'; return; }
                this.arquivos = j.arquivos.map((a) => ({ ...a, incluir: a.incluir !== false, marcado: false }));
                this.ultimaOp = j.ultima_operacao || null;
                if (j.limite_bytes) this.limiteBytes = j.limite_bytes;
                this.renomeados = j.renomeados || [];
                this.dados = j.dados;
                this.tiposTodos = j.tipos_todos || [];
                this.estadosCivis = j.estados_civis || [];
                this.especialidadesConhecidas = j.especialidades_conhecidas || [];
                this.representados = j.representados || [];
                this.infoAdicionaisOpcoes = j.info_adicionais_opcoes || [];
                this.assuntos = j.assuntos || this.assuntos;
                if (this.dados && !Array.isArray(this.dados.assuntos_complementares)) this.dados.assuntos_complementares = [];
                this.entidades = (j.entidades && j.entidades.entidades) || [];
                this.entidadesEm = (j.entidades && j.entidades.capturado_em) || '';
                if (this.dados && this.dados.reu && !this.entidades.includes(this.dados.reu)) this.entidades.unshift(this.dados.reu);
                this.representantes = j.representantes || [];
                this.localidades = j.localidades || [];
                this.jaAjuizada = j.ja_ajuizada || null;
                this._carregarCaixasTramitacao();
                // preparação interrompida numa etapa retomável? (05/12/2026)
                fetch('/api/peticao-inicial/retomavel').then((r) => r.json()).then((x) => {
                    if (x && x.retomavel) { this.podeRetomar = true; this.retomavelTitulo = x.titulo || ''; }
                }).catch(() => {});
            } catch (e) {
                this.erro = 'Erro de rede: ' + e;
            } finally {
                this.carregando = false;
            }
        },
        async _carregarCaixasTramitacao() {
            try {
                const p = await (await fetch('/api/acoes-sisdpu/preferencias')).json();
                this.caixasTramitacao = p.caixas_todas || [];
            } catch (e) {}
            let salvo = '';
            try { salvo = localStorage.getItem(CHAVE_TRAMITAR_PARA) || ''; } catch (e) {}
            this.tramitarPara = this.caixasTramitacao.includes(salvo) ? salvo
                : (this.caixasTramitacao.find((c) => TRAMITAR_PADRAO.test(c)) || salvo || '');
        },
        escolherTramitacao(caixa) {
            this.tramitarPara = caixa;
            try { localStorage.setItem(CHAVE_TRAMITAR_PARA, caixa); } catch (e) {}
        },
        fechar() {
            if (this.fase === 'preparando' || this.fase === 'conectando' || this.fase === 'pos' || this.fase === 'revisao') return;
            if (this.modoPagina) { window.location.href = '/paj/' + encodeURIComponent(pajNorm); return; }
            this.aberto = false;
        },

        // Visualizador lateral + conferência (página própria, 27/11/2026)
        arqVisor() { return this.arquivos.find((a) => a.caminho === this.visor) || null; },
        idxVisor() { return this.arquivos.findIndex((a) => a.caminho === this.visor); },
        ver(a) { if (a) { this.visor = a.caminho; this._rolarLinha(); } },
        navegar(d) {
            const i = this.idxVisor() + d;
            if (i >= 0 && i < this.arquivos.length) { this.visor = this.arquivos[i].caminho; this._rolarLinha(); }
        },
        // Linha do documento aberto sempre perto do CENTRO vertical da tela (=
        // meio do visualizador, que é fixo): a página rola junto com Anterior/
        // Próximo — nos últimos documentos a tabela não some mais (27/11/2026).
        _rolarLinha() {
            this.$nextTick(() => {
                if (this.visorExpandido) return;  // tabela oculta
                const tr = [...document.querySelectorAll('tr[data-caminho]')].find((t) => t.dataset.caminho === this.visor);
                if (!tr) return;
                const r = tr.getBoundingClientRect();
                const alvo = window.scrollY + r.top + r.height / 2 - window.innerHeight / 2;
                window.scrollTo({ top: Math.max(0, alvo) });  // imediato: o 'smooth' se perde com Anterior/Próximo seguidos
            });
        },
        // Na página própria, tirar/incluir usam as tabelas Anexos x A verificar
        // (renomeia com o marcador VERIFICAR); no modal antigo, a conferência.
        excluirArq(a) { if (this.modoPagina) return this.moverParaVerificar(a); a.incluir = false; this.salvarConferencia(); },
        recuperarArq(a) { if (this.modoPagina) return this.abrirIncluir(a); a.incluir = true; this.salvarConferencia(); },
        // Grava o que saiu do envio e os tipos escolhidos (nada é apagado da pasta).
        salvarConferencia() {
            clearTimeout(this._tSalvar);
            this._tSalvar = setTimeout(async () => {
                const tipos = {};
                this.arquivos.forEach((a) => { if (a.tipo) tipos[a.nome] = a.tipo; });
                try {
                    const r = await fetch('/api/peticao-inicial/conferencia/' + encodeURIComponent(pajNorm), {
                        method: 'POST', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ excluidos: this.arquivos.filter((a) => !a.incluir).map((a) => a.nome), tipos }),
                    });
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                } catch (e) {
                    if (typeof showToast === 'function') showToast('Não consegui gravar a conferência dos documentos: ' + e, 'error');
                }
            }, 400);
        },
        linkArquivo(a) { return '/files/' + pajNorm + '/' + a.caminho + (a.mtime ? '?v=' + a.mtime : ''); },

        // ---------------- Edição dos PDFs da pasta Ajuizamento ----------------
        marcadosLista() { return this.arquivos.filter((a) => a.marcado); },
        limparMarcados() { this.arquivos.forEach((a) => { a.marcado = false; }); },
        acimaLimite(a) { return a.tamanho > this.limiteBytes; },
        _prefixo(nome) {
            const stem = nome.replace(/\.pdf$/i, '');
            const m = stem.match(/^\s*(\d+(?:\.\d+)*)\s*-\s*(.*)$/);
            return m ? { p: m[1], r: m[2].trim() } : { p: '', r: stem.trim() };
        },
        _aplicarEstado(j, preferir) {
            this.arquivos = (j.arquivos || []).map((a) => ({ ...a, incluir: a.incluir !== false, marcado: false }));
            this.ultimaOp = j.ultima_operacao || null;
            if (j.limite_bytes) this.limiteBytes = j.limite_bytes;
            if (preferir && this.arquivos.some((a) => a.nome === preferir)) this.visor = 'Ajuizamento/' + preferir;
            else if (!this.arqVisor()) this.visor = null;
        },
        async _op(operacao, corpo, msgOk) {
            if (this.opRodando) return null;
            this.opRodando = true;
            // O visualizador segura o PDF aberto e o Windows não deixa renomear/
            // mover arquivo em uso: solta o documento antes da operação.
            this.visorPausado = true;
            await new Promise((res) => setTimeout(res, 700));
            try {
                const r = await fetch('/api/peticao-inicial/pdf/' + encodeURIComponent(pajNorm) + '/' + operacao, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(corpo || {}),
                });
                const j = await r.json();
                if (!j.ok) { showToast(j.erro || 'A operação falhou.', 'error'); return null; }
                const criados = (j.resultado && j.resultado.criados) || [];
                this._aplicarEstado(j, criados[0]);
                if (msgOk) showToast(typeof msgOk === 'function' ? msgOk(j.resultado) : msgOk, 'success');
                return j;
            } catch (e) {
                showToast('Erro de rede: ' + e, 'error');
                return null;
            } finally {
                this.opRodando = false;
                this.visorPausado = false;
            }
        },
        fecharEd() { if (!this.opRodando) this.ed = { tipo: null }; },
        kb(n) { return n >= 1048576 ? (n / 1048576).toFixed(1).replace('.', ',') + ' MB' : Math.round(n / 1024) + ' KB'; },

        // Juntar
        abrirJuntar() {
            const sel = this.marcadosLista();
            if (sel.length < 2) return;
            this.ed = { tipo: 'juntar', itens: sel.map((a) => ({ nome: a.nome, tipo: a.tipo, tamanho: a.tamanho })),
                        nome: sel[0].nome, tipoEproc: sel[0].tipo || '' };
        },
        moverItemJuntar(i, d) {
            const l = this.ed.itens, k = i + d;
            if (k < 0 || k >= l.length) return;
            [l[i], l[k]] = [l[k], l[i]];
        },
        tiposJuntar() {
            const vistos = [...new Set(this.ed.itens.map((x) => x.tipo).filter(Boolean))];
            return [...vistos, ...this.tiposTodos.filter((t) => !vistos.includes(t))];
        },
        async confirmarJuntar() {
            const e = this.ed;
            const j = await this._op('juntar', { nomes: e.itens.map((x) => x.nome), nome: e.nome, tipo: e.tipoEproc },
                (r) => 'Arquivos juntados em ' + r.criados[0] + (r.acima_limite ? ' — passou de 9 MB: use Comprimir.' : '.'));
            if (j) this.ed = { tipo: null };
        },

        // Páginas: dividir / extrair / girar-excluir (um modal com miniaturas)
        async abrirPaginas(a, modo) {
            if (!a) return;
            let info;
            try {
                info = await (await fetch('/api/peticao-inicial/pdf/' + encodeURIComponent(pajNorm) + '/info?nome=' + encodeURIComponent(a.nome))).json();
            } catch (e) { info = { ok: false, erro: String(e) }; }
            if (!info.ok) { showToast(info.erro || 'Não consegui abrir o PDF.', 'error'); return; }
            const pr = this._prefixo(a.nome);
            this.ed = { tipo: 'paginas', modo: modo || 'dividir', nome: a.nome, tipoOrig: a.tipo || '', v: a.mtime || 0,
                        n: info.paginas, pref: pr.p, resto: pr.r, cortes: [], nomesPartes: {}, tiposPartes: {},
                        sel: [], novoNome: (pr.p ? pr.p + '.1 - ' : '') + pr.r + ' - extrato', novoTipo: '',
                        // "Copiar páginas" (11/12/2026): documento novo, original intacto. Sem o
                        // "VERIFICAR - " do original: a cópia nasce como anexo do ajuizamento.
                        copiaNome: (pr.p ? pr.p + '.1 - ' : '') + pr.r.replace(/^VERIFICAR\s*-\s*/i, '') + ' - páginas',
                        copiaTipo: a.tipo || '',
                        rot: {}, del: [], ampliada: null };
        },
        miniUrl(i, larg) {
            return '/api/peticao-inicial/pdf/' + encodeURIComponent(pajNorm) + '/miniatura?nome=' + encodeURIComponent(this.ed.nome)
                + '&pagina=' + i + '&largura=' + (larg || 160) + '&v=' + this.ed.v;
        },
        // texto "p. 3, 5–7" das páginas marcadas (1-based, em ordem)
        paginasMarcadasTxt() {
            const l = [...this.ed.sel].sort((x, y) => x - y), out = [];
            for (let k = 0; k < l.length; k++) {
                let f = k;
                while (f + 1 < l.length && l[f + 1] === l[f] + 1) f++;
                out.push(f > k ? (l[k] + 1) + '–' + (l[f] + 1) : String(l[k] + 1));
                k = f;
            }
            return out.join(', ');
        },
        // Página ampliada: 'altura' (inteira) | 'largura' | 'zoom' (ed.zoom = % da largura da janela)
        estiloAmpliada() {
            const e = this.ed, modo = e.zoomModo || 'altura';
            let css = 'margin: auto; max-width: none; flex: none;';
            if (modo === 'altura') css += ' height: 100%; width: auto;';
            else if (modo === 'largura') css += ' width: 100%; height: auto;';
            else css += ' width: ' + (e.zoom || 100) + '%; height: auto;';
            if (e.modo === 'girar' && e.rot[e.ampliada]) css += ' transform: rotate(' + e.rot[e.ampliada] + 'deg);';
            return css;
        },
        zoomRotulo() {
            const m = this.ed.zoomModo || 'altura';
            return m === 'altura' ? 'inteira' : m === 'largura' ? '100%' : (this.ed.zoom || 100) + '%';
        },
        zoomAmpliada(passo) {
            const e = this.ed;
            let atual = e.zoomModo === 'zoom' ? (e.zoom || 100) : 100;
            if ((e.zoomModo || 'altura') === 'altura') {
                // parte do tamanho que a página inteira ocupa, em % da largura da janela
                const area = this.$refs.areaAmpliada, img = area && area.querySelector('img');
                if (area && img && area.clientWidth) atual = Math.round(img.getBoundingClientRect().width / (area.clientWidth - 24) * 100);
            }
            e.zoom = Math.max(20, Math.min(400, Math.round((atual + passo) / 5) * 5));
            e.zoomModo = 'zoom';
        },
        paginasLista() { return Array.from({ length: this.ed.n || 0 }, (_, i) => i); },
        toggleCorte(i) {
            const c = this.ed.cortes, k = c.indexOf(i);
            if (k >= 0) c.splice(k, 1); else c.push(i);
            c.sort((x, y) => x - y);
        },
        partesDividir() {
            const e = this.ed, limites = [...e.cortes, e.n - 1], out = [];
            let ini = 0;
            limites.forEach((fim, k) => {
                const i = k + 1;
                out.push({ i, ini, fim,
                           nome: e.nomesPartes[i] ?? ((e.pref ? e.pref + '.' + i + ' - ' : '') + e.resto + ' - parte ' + i),
                           tipo: e.tiposPartes[i] ?? e.tipoOrig });
                ini = fim + 1;
            });
            return out;
        },
        // Uma cor por parte no Dividir (selos e bordas) — 11/12/2026
        corParte(n) {
            const cores = [
                { fundo: '#dbeafe', texto: '#1e3a8a', borda: '#3b82f6' },  // azul
                { fundo: '#dcfce7', texto: '#14532d', borda: '#22c55e' },  // verde
                { fundo: '#fef3c7', texto: '#78350f', borda: '#f59e0b' },  // âmbar
                { fundo: '#fce7f3', texto: '#831843', borda: '#ec4899' },  // rosa
                { fundo: '#ede9fe', texto: '#4c1d95', borda: '#8b5cf6' },  // roxo
                { fundo: '#ccfbf1', texto: '#134e4a', borda: '#14b8a6' },  // verde-água
                { fundo: '#ffedd5', texto: '#7c2d12', borda: '#f97316' },  // laranja
                { fundo: '#fee2e2', texto: '#7f1d1d', borda: '#ef4444' },  // vermelho
            ];
            return cores[(Math.max(1, n) - 1) % cores.length];
        },
        parteDaPagina(i) { return this.partesDividir().findIndex((p) => i >= p.ini && i <= p.fim) + 1; },
        toggleSel(i) {
            const l = ['extrair', 'copiar'].includes(this.ed.modo) ? this.ed.sel : this.ed.del, k = l.indexOf(i);
            if (k >= 0) l.splice(k, 1); else l.push(i);
        },
        girar(i, g) { this.ed.rot[i] = (((this.ed.rot[i] || 0) + g) % 360 + 360) % 360; },
        podeConfirmarPaginas() {
            const e = this.ed;
            if (e.modo === 'dividir') return e.cortes.length > 0;
            if (e.modo === 'extrair') return e.sel.length > 0 && e.sel.length < e.n && !!(e.novoNome || '').trim();
            if (e.modo === 'copiar') return e.sel.length > 0 && !!(e.copiaNome || '').trim();
            return e.del.length > 0 || Object.values(e.rot).some((g) => g % 360);
        },
        async confirmarPaginas() {
            const e = this.ed;
            let j;
            if (e.modo === 'dividir') {
                const partes = this.partesDividir().map((p) => ({
                    paginas: Array.from({ length: p.fim - p.ini + 1 }, (_, k) => p.ini + k), nome: p.nome, tipo: p.tipo }));
                j = await this._op('repartir', { nome: e.nome, partes, operacao: 'dividir' },
                    (r) => 'Arquivo dividido em ' + r.criados.length + ' partes.');
            } else if (e.modo === 'extrair') {
                const sel = [...e.sel].sort((x, y) => x - y);
                const resto = this.paginasLista().filter((i) => !sel.includes(i));
                j = await this._op('repartir', { nome: e.nome, operacao: 'extrair', partes: [
                    { paginas: resto, nome: e.nome, tipo: e.tipoOrig },
                    { paginas: sel, nome: e.novoNome, tipo: e.novoTipo }] },
                    (r) => sel.length + ' página(s) extraída(s) para ' + r.criados[1] + '.');
            } else if (e.modo === 'copiar') {
                const sel = [...e.sel].sort((x, y) => x - y);
                j = await this._op('copiar', { nome: e.nome, paginas: sel, novo_nome: e.copiaNome, tipo: e.copiaTipo },
                    (r) => 'Documento novo ' + r.criados[0] + ' criado com ' + sel.length + ' página(s); ' + e.nome + ' não foi alterado.'
                           + (r.acima_limite ? ' Passou de 9 MB: use Comprimir.' : ''));
            } else {
                j = await this._op('paginas', { nome: e.nome, rotacoes: e.rot, excluir: e.del }, 'Páginas atualizadas.');
            }
            if (j) this.ed = { tipo: null };
        },

        // Comprimir
        abrirComprimir(lista) {
            const itens = (lista && lista.length ? lista : this.marcadosLista()).map((a) => ({ nome: a.nome, tamanho: a.tamanho }));
            if (!itens.length) return;
            this.ed = { tipo: 'comprimir', itens, dividir: true };
        },
        async confirmarComprimir() {
            const e = this.ed;
            const j = await this._op('comprimir', { nomes: e.itens.map((x) => x.nome), dividir: e.dividir }, (r) =>
                r.resultados.map((x) => !x.comprimido ? 'sem ganho de tamanho'
                    : this.kb(x.antes) + ' → ' + this.kb(x.depois) + (x.dividido ? ' (dividido em ' + x.criados.length + ' partes)' : '')).join(' · '));
            if (j) this.ed = { tipo: null };
        },

        // Anexos x Documentos a verificar (07/12/2026) — o marcador VERIFICAR no
        // nome separa os dois; "organizar" (backend) renumera os anexos 00, 01…
        // e põe "VERIFICAR - " nos demais, numa operação só (com Desfazer).
        anexosLista() { return this.arquivos.filter((a) => !a.verificar); },
        verificarLista() { return this.arquivos.filter((a) => a.verificar); },
        podeSubir(a) {
            const l = this.anexosLista(), i = l.indexOf(a);
            return i > 0 && !(l[i - 1] && l[i - 1].peticao_inicial);
        },
        moverAnexo(a, d) {
            const l = this.anexosLista(), i = l.indexOf(a), k = i + d;
            if (a.peticao_inicial || i < 0 || k < 0 || k >= l.length || l[k].peticao_inicial) return;
            l.splice(k, 0, l.splice(i, 1)[0]);
            this.arquivos = [...l, ...this.verificarLista()];
            this._rolarLinha();
            this._agendarOrganizar();
        },
        // Arrastar e soltar (07/12/2026): a linha inteira se arrasta (menos a
        // petição inicial, fixa em 00). Soltar num anexo põe antes/depois dele
        // (metade de cima/de baixo da linha); arrastar um documento a verificar
        // para os anexos o inclui ali; soltar um anexo na tabela "a verificar"
        // tira-o do ajuizamento. Grava sozinho, como as setas.
        // Em grupo: arrastar uma linha MARCADA leva junto todas as marcadas
        // (das duas tabelas), na ordem em que aparecem, e elas ficam juntas.
        // `arrasto` = lista dos caminhos sendo arrastados.
        _grupoDe(a) {
            if (!a.marcado) return [a];
            const g = this.arquivos.filter((x) => x.marcado && !x.peticao_inicial);
            return g.includes(a) ? g : [a];
        },
        _arrastados() {
            return (this.arrasto || []).map((c) => this.arquivos.find((x) => x.caminho === c)).filter(Boolean);
        },
        iniciarArrasto(ev, a) {
            if (!this.modoPagina || a.peticao_inicial || this.opRodando) { ev.preventDefault(); return; }
            const grupo = this._grupoDe(a);
            this.arrasto = grupo.map((x) => x.caminho);
            ev.dataTransfer.effectAllowed = 'move';
            ev.dataTransfer.setData('text/plain', grupo.map((x) => x.nome).join('\n'));
            if (grupo.length > 1) {
                // "imagem" do arraste: um rótulo com a quantidade
                const el = document.createElement('div');
                el.textContent = grupo.length + ' documentos';
                el.style.cssText = 'position:fixed;top:-100px;left:0;padding:6px 12px;border-radius:8px;'
                    + 'background:var(--accent);color:#fff;font:600 13px sans-serif;';
                document.body.appendChild(el);
                ev.dataTransfer.setDragImage(el, 10, 14);
                setTimeout(() => el.remove(), 0);
            } else {
                const tr = ev.target.closest && ev.target.closest('tr');
                if (tr) ev.dataTransfer.setDragImage(tr, 24, tr.offsetHeight / 2);
            }
        },
        sobreAnexo(ev, a) {
            if (!this.arrasto) return;
            ev.preventDefault();
            ev.dataTransfer.dropEffect = 'move';
            if (this.arrasto.includes(a.caminho)) { if (this.alvoDrop) this.alvoDrop = null; return; }
            const r = ev.currentTarget.getBoundingClientRect();
            const depois = a.peticao_inicial || ev.clientY > r.top + r.height / 2;
            const al = this.alvoDrop;
            if (!al || al.caminho !== a.caminho || al.depois !== depois) this.alvoDrop = { caminho: a.caminho, depois };
        },
        soltarNoAnexo(ev) {
            ev.preventDefault();
            const alvo = this.alvoDrop, grupo = this._arrastados();
            this.fimArrasto();
            if (!alvo || !alvo.caminho || !grupo.length || grupo.some((x) => x.caminho === alvo.caminho)) return;
            const antes = this.anexosLista().map((x) => x.caminho).join('|');
            const l = this.anexosLista().filter((x) => !grupo.includes(x));
            let k = l.findIndex((x) => x.caminho === alvo.caminho);
            if (k < 0) return;
            if (alvo.depois) k++;
            if (k === 0 && l[0] && l[0].peticao_inicial) k = 1;  // petição inicial fica em 00
            const incluidos = grupo.filter((x) => x.verificar).length;
            grupo.forEach((x) => { x.verificar = false; x.incluir = true; });
            l.splice(k, 0, ...grupo);
            if (!incluidos && l.map((x) => x.caminho).join('|') === antes) return;  // não mudou
            this.arquivos = [...l, ...this.verificarLista().filter((x) => !grupo.includes(x))];
            if (incluidos) {
                this.organizarAgora(incluidos > 1 ? incluidos + ' documentos incluídos nos anexos do ajuizamento.'
                                                  : 'Documento incluído nos anexos do ajuizamento.');
            } else {
                this._agendarOrganizar();
            }
        },
        sobreVerificar(ev) {
            if (!this._arrastados().some((x) => !x.verificar)) return;  // só anexos podem ser soltos aqui
            ev.preventDefault();
            ev.dataTransfer.dropEffect = 'move';
            if (!(this.alvoDrop && this.alvoDrop.verificar)) this.alvoDrop = { verificar: true };
        },
        soltarEmVerificar(ev) {
            ev.preventDefault();
            const mover = this._arrastados().filter((x) => !x.verificar && !x.peticao_inicial);
            this.fimArrasto();
            if (!mover.length) return;
            mover.forEach((x) => { x.verificar = true; x.incluir = false; });
            this.organizarAgora(mover.length > 1 ? mover.length + ' documentos movidos para "Documentos a verificar".'
                                                 : 'Documento movido para "Documentos a verificar".');
        },
        fimArrasto() { this.arrasto = null; this.alvoDrop = null; },
        estiloLinha(a) {
            const s = [];
            const sombras = [];
            if (this.visor === a.caminho) {
                s.push('background: color-mix(in srgb, var(--accent) 22%, transparent); font-weight: 600');
                sombras.push('inset 4px 0 0 var(--accent)');
            }
            const al = this.alvoDrop;
            if (al && al.caminho === a.caminho) sombras.push(al.depois ? 'inset 0 -3px 0 var(--accent)' : 'inset 0 3px 0 var(--accent)');
            if (sombras.length) s.push('box-shadow: ' + sombras.join(', '));
            if (this.arrasto && this.arrasto.includes(a.caminho)) s.push('opacity: .4');
            return s.join('; ');
        },
        // ordem gravada SOZINHA ~1 s depois do último clique nas setas
        _agendarOrganizar() {
            this.ordemPendente = true;
            clearTimeout(this._tOrganizar);
            this._tOrganizar = setTimeout(() => this.organizarAgora(), 1000);
        },
        async organizarAgora(msgOk) {
            clearTimeout(this._tOrganizar);
            if (this.opRodando) { this._tOrganizar = setTimeout(() => this.organizarAgora(msgOk), 600); return null; }
            const visorNome = (this.arqVisor() || {}).nome;
            const j = await this._op('organizar', {
                anexos: this.anexosLista().map((a) => a.nome),
                verificar: this.verificarLista().map((a) => a.nome),
            }, msgOk || null);
            this.ordemPendente = false;
            if (j) {
                const novo = visorNome && (j.resultado.renomes || {})[visorNome];
                if (novo) this.visor = 'Ajuizamento/' + novo;
            } else {
                await this.recarregarArquivos();  // falhou: volta ao que está na pasta
            }
            return j;
        },
        async recarregarArquivos() {
            try {
                const j = await (await fetch('/api/peticao-inicial/arquivos/' + encodeURIComponent(pajNorm))).json();
                if (j.ok) this._aplicarEstado(j);
            } catch (e) {}
        },
        // Tirar do ajuizamento → vai para "Documentos a verificar"
        async moverParaVerificar(a) {
            if (a.peticao_inicial) { showToast('A petição inicial não pode sair dos anexos.', 'warning'); return; }
            a.verificar = true; a.incluir = false;
            await this.organizarAgora('Documento movido para "Documentos a verificar".');
        },
        // Incluir um documento a verificar → pergunta a posição
        abrirIncluir(a) {
            const anexos = this.anexosLista();
            this.ed = { tipo: 'incluir', nome: a.nome, posicao: anexos.length,
                        opcoes: anexos.map((x, i) => ({ valor: i + 1, rotulo: 'Depois de: ' + x.nome })) };
        },
        async confirmarIncluir() {
            const e = this.ed, a = this.arquivos.find((x) => x.nome === e.nome);
            if (!a) { this.ed = { tipo: null }; return; }
            const anexos = this.anexosLista();
            let pos = Math.max(0, Math.min(Number(e.posicao), anexos.length));
            if (pos === 0 && anexos[0] && anexos[0].peticao_inicial) pos = 1;  // petição inicial fica em 00
            a.verificar = false; a.incluir = true;
            anexos.splice(pos, 0, a);
            this.arquivos = [...anexos, ...this.verificarLista().filter((x) => x !== a)];
            this.ed = { tipo: null };
            await this.organizarAgora('Documento incluído nos anexos do ajuizamento.');
        },

        // Desfazer
        abrirDesfazer() { if (this.ultimaOp) this.ed = { tipo: 'desfazer' }; },
        async confirmarDesfazer() {
            const j = await this._op('desfazer', {}, (r) => 'Desfeito: ' + r.desfeito);
            if (j) this.ed = { tipo: null };
        },
        opcoesTipo(atual) {
            const l = this.tiposTodos.slice();
            if (atual && !l.includes(atual)) l.unshift(atual);
            return l;
        },
        trocarRito() {
            const jef = this.dados.rito === 'JUIZADO ESPECIAL FEDERAL';
            this.dados.classe = jef ? 'PROCEDIMENTO DO JUIZADO ESPECIAL CÍVEL' : 'PROCEDIMENTO COMUM';
            this.dados.renuncia_60sm = jef;
        },
        toggleEspecialidade(e) {
            const i = this.dados.especialidades.indexOf(e);
            if (i >= 0) this.dados.especialidades.splice(i, 1); else this.dados.especialidades.push(e);
        },
        selecionados() { return this.arquivos.filter((a) => a.incluir); },

        // Assuntos (tabela capturada do e-proc — ver services/peticao_inicial_service)
        _semAcento(s) { return (s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase(); },
        rotuloAssunto(i) { return i.codigo + ' – ' + i.nome + (i.caminho ? ' (' + i.caminho + ')' : ''); },
        trocarAssuntoPrincipal() {
            const i = this.assuntos.principais.find((x) => x.codigo === this.dados.assunto_codigo);
            if (i) this.dados.assunto = i.nome;
        },
        complFiltrados() {
            const q = this._semAcento(this.buscaCompl.trim());
            if (q.length < 3) return [];
            const ja = new Set((this.dados.assuntos_complementares || []).map((c) => c.codigo));
            return this.assuntos.complementares
                .filter((i) => !ja.has(i.codigo) && (i.codigo.startsWith(q) || this._semAcento(i.nome + ' ' + i.caminho).includes(q)))
                .slice(0, 25);
        },
        addCompl(i) { this.dados.assuntos_complementares.push({ codigo: i.codigo, nome: i.nome, caminho: i.caminho }); this.buscaCompl = ''; },
        remCompl(k) { this.dados.assuntos_complementares.splice(k, 1); },

        async preparar() {
            if (typeof window.garantirCofre === 'function' && !(await window.garantirCofre())) return;
            this.erro = ''; this.passos = []; this.podeRetomar = false;
            // Sessão do e-proc no navegador ATIVA antes de começar (reconexão
            // automática se caiu); sem ela, não prossegue (16/10/2026).
            this.fase = 'conectando';
            if (!(await window.garantirEproc())) {
                this.fase = 'plano';
                this.erro = 'Não foi possível conectar ao e-proc pelo navegador (a reconexão automática falhou). '
                    + 'Entre pelo selo do e-proc, no topo do painel (login na janela do e-proc), e clique em preparar de novo.';
                showToast('e-proc não conectado — a petição não foi preparada.', 'error');
                return;
            }
            this.fase = 'preparando';
            try {
                const resp = await fetch('/api/peticao-inicial/preparar/' + encodeURIComponent(pajNorm), {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        arquivos: this.selecionados().map((a) => ({ caminho: a.caminho, tipo: a.tipo })),
                        dados: this.dados, novo_ajuizamento: this.novoAjuizamento,                    }),
                });
                const j = await resp.json();
                this.passos = j.passos || [];
                this.etapaFinal = j.etapa || '';
                if (!j.ok) { this.erro = j.erro || 'Falha ao preparar a petição.'; this.podeRetomar = !!j.retomavel; this.fase = 'plano'; return; }
                this.fase = 'preparado';
            } catch (e) {
                this.erro = 'Erro de rede: ' + e; this.fase = 'plano';
            }
        },

        // Retomar de onde parou (05/12/2026): continua na MESMA aba do e-proc,
        // das Partes em diante — sem reenviar documentos nem refazer
        // endereçamento/assunto. Só aparece quando o backend diz que dá.
        async retomar() {
            if (typeof window.garantirCofre === 'function' && !(await window.garantirCofre())) return;
            const anteriores = this.passos || [];
            this.erro = '';
            this.fase = 'conectando';
            if (!(await window.garantirEproc())) {
                this.fase = 'plano';
                this.erro = 'Não foi possível conectar ao e-proc pelo navegador — entre pelo selo do e-proc e tente retomar de novo.';
                return;
            }
            this.fase = 'preparando';
            try {
                const resp = await fetch('/api/peticao-inicial/retomar/' + encodeURIComponent(pajNorm), {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ dados: this.dados }),
                });
                const j = await resp.json();
                this.passos = [...anteriores, ...(j.passos || [])];
                this.etapaFinal = j.etapa || '';
                if (!j.ok) { this.erro = j.erro || 'Falha ao retomar a preparação.'; this.podeRetomar = !!j.retomavel; this.fase = 'plano'; return; }
                this.podeRetomar = false;
                this.fase = 'preparado';
            } catch (e) {
                this.erro = 'Erro de rede: ' + e; this.fase = 'plano';
            }
        },

        async prosseguir() {
            if (this.modoPagina) {
                try {
                    sessionStorage.setItem(CHAVE_PREPARADO, JSON.stringify({
                        arquivos: this.arquivos, dados: this.dados, passos: this.passos, etapaFinal: this.etapaFinal,
                        novoAjuizamento: this.novoAjuizamento, jaAjuizada: this.jaAjuizada }));
                } catch (e) {}
                window.location.href = '/paj/' + encodeURIComponent(pajNorm);
                return;
            }
            if (!confirm('Distribuir o processo agora no e-proc?\n\n"Finalizar" + "Confirmar ajuizamento" — irreversível.\n'
                + 'Depois: gerenciamento do processo e, no SISDPU, UM resumo para conferir e confirmar de uma vez '
                + 'o cadastro do processo, a movimentação "Petição inicial" e a tramitação para ' + (this.tramitarPara || 'a caixa escolhida') + '.')) return;
            this.fase = 'pos'; this.posLog = []; this.posErro = '';
            // 1) ajuizamento
            let r;
            try {
                r = await (await fetch('/api/peticao-inicial/ajuizar/' + encodeURIComponent(pajNorm), {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ paj_label: pajLabel, novo_ajuizamento: this.novoAjuizamento }),
                })).json();
            } catch (e) { r = { ok: false, erro: 'Erro de rede: ' + e + ' — confira no e-proc se o processo foi distribuído.' }; }
            if (!r.ok) { this.posErro = r.erro || 'Falha no ajuizamento.'; this.fase = 'preparado'; return; }
            this.resultado = r;  // nº + chave já aparecem no card "Processo distribuído" (sem repetir no log)

            // 2) gerenciamento (procurador padrão de Configurações › e-proc)
            try {
                const prefs = await (await fetch('/api/acoes-eproc/preferencias')).json();
                const padrao = prefs.procurador_padrao;
                if (!padrao || !padrao.valor) {
                    this.posLog.push({ ok: false, msg: 'Gerenciamento NÃO executado: sem procurador padrão em Configurações › e-proc.' });
                } else {
                    this.posLog.push({ ok: null, msg: 'Gerenciando o processo para ' + padrao.rotulo + '…' });
                    const g = await (await fetch('/api/acoes-eproc/gerenciar', {
                        method: 'POST', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ processo: r.numero, tipo: 'S', procurador_valor: padrao.valor, paj_norm: pajNorm }),
                    })).json();
                    this.posLog.pop();
                    const nPartes = (g.partes_marcadas || []).length;
                    this.posLog.push({ ok: !!(g.ok && g.provavel_sucesso),
                                       msg: !g.ok ? 'Gerenciamento falhou: ' + (g.erro || 'erro desconhecido') + ' — refaça pelo minimenu do processo.'
                                          : g.provavel_sucesso ? 'Gerenciamento executado para ' + nPartes + ' parte(s) → ' + padrao.rotulo
                                          : 'Gerenciamento sem confirmação automática — confira a aba do e-proc.' });
                }
            } catch (e) {
                this.posLog.push({ ok: false, msg: 'Gerenciamento falhou (rede): ' + e });
            }

            // 3) movimentação preparada no console "Ações no SISDPU" (rascunho)
            const prep = await this._prepararConsole(r);

            // 4) SIS-DPU 2.0: revisão UNIFICADA — fichas do cadastro do processo,
            //    da movimentação e da tramitação num só modal; uma confirmação
            //    vale para todas (a sincronização com o tribunal é autorizada
            //    junto com o cadastro). Depois grava tudo sem outras janelas.
            if (window.PAINEL_FONTE_SISDPU_MCP) {
                const ok = await this._revisarTudo(r, prep);
                if (!ok) return;
                await this._cadastrarProcessoJudicial(r);
            }
            if (prep) await this._executarConsole(prep);
            else this.fase = 'fim';  // movimentação não preparada — o log já explica
        },

        // Dry-run de tudo o que será gravado no SIS-DPU 2.0 e espera a decisão do
        // Defensor no próprio modal. true = confirmou (aprovações registradas).
        async _revisarTudo(r, prep) {
            this.revisao = { carregando: true, cadastro: [], jaVinculado: false, mov: [], erros: [] };
            this.fase = 'revisao';
            const post = async (url, corpo) => (await fetch(url, {
                method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(corpo),
            })).json();
            try {
                const cad = await post('/api/sisdpu2/processo-judicial/ficha',
                                       { paj_label: pajLabel, numero: r.numero, instancia: 1 });
                this.revisao.cadastro = cad.fichas || [];
                this.revisao.jaVinculado = !!cad.ja_vinculado;
                this.revisao.erros.push(...(cad.erros || []));
            } catch (e) { this.revisao.erros.push('Cadastro do processo: ' + e); }
            if (prep) {
                try {
                    const mov = await post('/api/sisdpu2/escrita/fichas-resumo', prep.c.corpoExecucaoMcp());
                    this.revisao.mov = mov.fichas || [];
                    this.revisao.erros.push(...(mov.erros || []));
                } catch (e) { this.revisao.erros.push('Movimentação: ' + e); }
            }
            this.revisao.carregando = false;
            const confirmou = await new Promise((resolve) => { this._decidir = resolve; });
            this._decidir = null;
            if (!confirmou) {
                this.posLog.push({ ok: false, msg: 'Gravações no SIS-DPU 2.0 canceladas — nada foi gravado no SISDPU. '
                                                   + 'A movimentação ficou como rascunho no "Ações no SISDPU".' });
                this.fase = 'fim';
                return false;
            }
            const todas = [...this.revisao.cadastro, ...this.revisao.mov];
            if (todas.length) {
                try { await post('/api/sisdpu2/aprovacoes-antecipadas', { fichas: todas }); } catch (e) {}
            }
            this.fase = 'pos';
            return true;
        },
        decidirRevisao(sim) { if (this._decidir) this._decidir(!!sim); },
        // Card do cadastro do processo, enxuto (pedido do Defensor, 16/10/2026):
        // só "Número informado" e "Instância" da ficha do SIS-DPU 2.0.
        cadastroCampos(f) {
            const out = [];
            (f && f.ficha || '').split('\n').forEach((linha) => {
                const m = linha.match(/^\s*(N[úu]mero informado|Inst[âa]ncia)\s*:\s*(.+)$/i);
                if (m) out.push([m[1], m[2].trim()]);
            });
            return out;
        },
        fichaDoTipo(tipo) { return (this.revisao.mov || []).find((f) => f.tipo === tipo) || null; },
        fichaHtml(f) {
            return window.fichaMcp ? window.fichaMcp.htmlFicha(f.ficha, f.paj, f.contexto, { essencial: true }) : '';
        },

        async _cadastrarProcessoJudicial(r) {
            this.posLog.push({ ok: null, msg: 'Cadastrando o processo ' + r.numero + ' no PAJ e sincronizando com o tribunal (SIS-DPU 2.0)… '
                                               + 'O SIS 2 aceita 1 gravação a cada 6 s (e, se oscilar, repito após 5 s e 15 s) — pode levar até 1 min.' });
            let c;
            try {
                c = await (await fetch('/api/sisdpu2/processo-judicial/cadastrar', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ paj_label: pajLabel, numero: r.numero, instancia: 1, chave: r.chave || '' }),
                })).json();
            } catch (e) { c = { ok: false, detalhe: 'Erro de rede: ' + e }; }
            this.posLog.pop();
            // Sincronização que falhou (mesmo após as novas tentativas) não
            // impede a chave (15/12/2026): aparece como aviso próprio.
            const semSync = c.ok && c.sincronizado === false;
            this.posLog.push({ ok: c.ok && !semSync,
                msg: !c.ok ? 'Processo judicial no PAJ: ' + (c.detalhe || 'falhou') + ' — dá para cadastrar pela tela do SISDPU.'
                     : semSync ? 'Processo judicial ' + (c.cadastrado ? 'cadastrado' : 'já vinculado') + ' no PAJ, mas NÃO sincronizado. ' + (c.detalhe || '')
                     : 'Processo judicial ' + (c.cadastrado ? 'cadastrado e ' : '') + 'sincronizado no PAJ'
                       + (c.juizo ? ' — ' + c.juizo : '') + '. ' + (c.detalhe || '') });
            // Chave de consulta no campo próprio do PAJ (20/10/2026). A tramitação
            // já aprovada na revisão não muda (o texto tem de ser idêntico ao
            // conferido): sem a chave gravada, o aviso diz para cadastrá-la.
            if (c.ok) this.posLog.push({ ok: !!c.chave_gravada,
                msg: (c.chave_detalhe || 'Chave de consulta não gravada.')
                     + (c.chave_gravada ? '' : ' — cadastre a chave pela tela do SISDPU (a tramitação não pede isso ao cartório).') });
        },

        // Grava o rascunho da movimentação "Petição inicial" no console "Ações no
        // SISDPU" e o deixa pronto (editor montado) — sem executar.
        async _prepararConsole(r) {
            const d = this.dados;
            const texto = (d.descricao_sisdpu || '').replace('[PROCESSO]', r.numero).replace('[CHAVE]', r.chave);
            const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
            const html = texto.split('\n').map((l) => '<p>' + (l.trim() ? esc(l) : '<br>') + '</p>').join('');
            let fase = 'Petição inicial', grupo = '';
            try {
                const p = await (await fetch('/api/acoes-sisdpu/preferencias')).json();
                fase = (p.fases_todas || []).find((f) => f.toLowerCase() === 'petição inicial') || fase;
                const caixas = p.caixas_todas || [];
                let escolhida = this.tramitarPara;
                if (!escolhida) { try { escolhida = localStorage.getItem(CHAVE_TRAMITAR_PARA) || ''; } catch (e) {} }
                grupo = caixas.includes(escolhida) ? escolhida : (caixas.find((c) => TRAMITAR_PADRAO.test(c)) || '');
            } catch (e) {}
            if (!grupo) {
                this.posLog.push({ ok: false, msg: 'Caixa de tramitação não definida — escolha em "Após o ajuizamento" e lance pelo "Ações no SISDPU".' });
                return null;
            }
            const anexos = d.docx_peticao ? [{
                origem: 'paj', ref: d.docx_peticao, nome: d.docx_peticao.split('/').pop(), tamanho: 0, tipo: 'docx',
                descricao: 'Petição inicial', tipoArquivo: 'Petições',
            }] : [];
            if (!anexos.length) this.posLog.push({ ok: false, msg: 'Petição inicial em .docx não encontrada em "Peças IA" — movimentação vai sem anexo.' });
            try {
                const g = await (await fetch('/api/acoes-sisdpu/rascunho/' + encodeURIComponent(pajNorm), {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ paj_label: pajLabel, fase, grupo, prazo: 0, prazo_data: '', concluir: true,
                                           descricao_mov_html: html,
                                           // descrição padrão da tramitação para AJUIZADOS (Defensor, 16/10/2026).
                                           // Com o SIS-DPU 2.0 o painel grava a chave no PAJ (20/10/2026) e o
                                           // cartório não precisa mais cadastrá-la; se a gravação falhar, o log
                                           // do pós-ajuizamento avisa para cadastrar pela tela.
                                           descricao_tram: (window.PAINEL_FONTE_SISDPU_MCP && r.chave) ? DESC_TRAM_SEM_CHAVE : DESC_TRAM_COM_CHAVE,
                                           anexos, fila: [] }),
                })).json();
                if (!g.ok) throw new Error(g.erro || 'falha ao gravar');
            } catch (e) {
                this.posLog.push({ ok: false, msg: 'Não consegui preparar a movimentação no SISDPU (' + e + ') — lance pelo "Ações no SISDPU".' });
                return null;
            }
            const el = document.getElementById('acoesSisdpuPaj');
            const c = el ? Alpine.$data(el) : null;
            if (!c || typeof c.executar !== 'function') {
                this.posLog.push({ ok: false, msg: 'Movimentação gravada como rascunho no "Ações no SISDPU" — execute por lá (console não encontrado nesta página).' });
                this.fase = 'fim'; return null;
            }
            await c.carregarRascunho(true);
            if (!c.aberto) await c.abrir();
            else if (c._editorMov) c._editorMov.setHTML(c._descMovHtmlRascunho || '');
            await new Promise((res) => setTimeout(res, 600));
            return { c, fase, grupo, r };
        },

        async _executarConsole(prep) {
            const { c, fase, grupo, r } = prep;
            this.posLog.push({ ok: null, msg: 'Lançando a movimentação "' + fase + '" no SISDPU (tramita para ' + grupo + ')… '
                                               + 'Aguardando o limite de gravação do SIS 2 quando preciso (até 1 min).' });
            // passos da preparação vão junto: o registro "O que foi preenchido no e-proc" continua
            // disponível depois do recarregamento que o console do SISDPU faz ao terminar (04/12/2026)
            try { sessionStorage.setItem(CHAVE_FIM, JSON.stringify({ resultado: r, posLog: this.posLog.filter((x) => x.ok !== null), passos: this.passos })); } catch (e) {}
            this.aberto = false;  // deixa o modal de execução do SISDPU visível
            await c.executar(true);
            // executar() só DISPARA o SSE — espera a execução de fato terminar.
            while (c.exec) await new Promise((res) => setTimeout(res, 1000));
            // Sucesso → o próprio console recarrega a página em seguida (o resumo
            // volta pelo sessionStorage, ver init()). Qualquer outro desfecho
            // (aviso, conexão perdida) → reabre este modal explicando.
            if (/executado ✓|já estava/.test(c.sseStatus || '')) return;
            try { sessionStorage.removeItem(CHAVE_FIM); } catch (e) {}
            this.posLog.pop();
            this.posLog.push({ ok: false, msg: 'A movimentação no SISDPU terminou ' + (c.sseStatus || 'sem confirmação')
                                              + ' — confira o console "Ações no SISDPU" (o rascunho continua lá se não executou).' });
            this.fase = 'fim'; this.aberto = true;
        },
    };
}
