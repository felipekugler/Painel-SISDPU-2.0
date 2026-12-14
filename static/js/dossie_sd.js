// Componente Alpine "Dossiê Seguro-Desemprego Web" — menu Consultas da página
// do PAJ (ver services/dossie_sd_service.py). One-click por subitem (Completo /
// Vínculos / Seguro-Desemprego); só faz polling de status até concluir, igual
// a consulta_rpv.js. Toast final curto, sem detalhes dos dados extraídos
// (pedido do usuário, 2026-10-02). Em sucesso, pergunta se junta o(s) PDF(s)
// ao SISDPU (modal em paj_detail.html); a pergunta reaparece após F5 enquanto
// não for respondida (`juntada` null no back).
function dossieSdApp(pajNorm) {
    return {
        ...juntadaDossie('/api/dossie-sd', 'Dossiê'),  // juntada ao SISDPU — dossie_juntada.js
        pajNorm: pajNorm,
        status: 'idle',
        rotulo: '',
        erro: '',
        log: [],
        mostrarSubmenu: false,
        perguntaJuntada: false,
        _pollTimer: null,
        // Escolha de quem é o dossiê (14/12/2026): assistido, outros assistidos,
        // representante legal, pessoas da qualificação ou CPF de terceiro.
        escolha: { aberta: false, tipo: '', rotulo: '', pessoas: [], sel: 0, cpf: '', nome: '', carregando: false },
        nomeConsultado: '',

        async init() {
            await this.fetchStatus();
            if (this.status === 'running') this.startPolling();
            else if (this.juntada === 'running') this._acompanharJuntada();
            else if (this.status === 'done' && this.juntada === null && this.arquivos.length) this.perguntaJuntada = true;
        },

        async fetchStatus() {
            try {
                const data = await (await fetch('/api/dossie-sd/status/' + this.pajNorm)).json();
                this.status = data.status || 'idle';
                this.rotulo = data.rotulo || '';
                this.nomeConsultado = data.nome_consultado || '';
                this.erro = data.erro || '';
                this.log = data.log || [];
                this.arquivos = data.arquivos || [];
                this.juntada = data.juntada === undefined ? null : data.juntada;
                this.erroJuntada = data.erro_juntada || '';
            } catch (e) {
                this.status = 'error';
            }
        },

        ultimaMensagem() {
            const ultimo = this.log[this.log.length - 1];
            return ultimo ? ultimo.msg : '';
        },

        async abrirEscolha(tipo, rotulo) {
            if (this.status === 'running' || this.juntada === 'running') return;
            this.escolha = { aberta: true, tipo, rotulo, pessoas: [], sel: 0, cpf: '', nome: '', carregando: true };
            let resp = null;
            try { resp = await fetch('/api/dossie-sd/pessoas/' + this.pajNorm); } catch (e) {}
            if (!resp || !resp.ok) {
                // painel ainda com o código antigo: ele ignoraria a pessoa escolhida
                // e geraria o dossiê do assistido — não arrisca
                this.escolha.aberta = false;
                showToast('Não consegui ler as pessoas do PAJ' + (resp && resp.status === 404 ? ' — reinicie o painel para usar a escolha de pessoa.' : '.'), 'error');
                return;
            }
            try { this.escolha.pessoas = (await resp.json()).pessoas || []; } catch (e) {}
            this.escolha.carregando = false;
            if (!this.escolha.pessoas.length) this.escolha.sel = 'outro';
        },

        cpfTerceiroOk() {
            const d = (this.escolha.cpf || '').replace(/\D/g, '');
            if (d.length !== 11 || /^(\d)\1+$/.test(d)) return false;
            for (const n of [9, 10]) {
                let soma = 0;
                for (let i = 0; i < n; i++) soma += +d[i] * (n + 1 - i);
                if ((soma * 10 % 11) % 10 !== +d[n]) return false;
            }
            return true;
        },

        mascaraCpf(v) {
            const d = (v || '').replace(/\D/g, '').slice(0, 11);
            return d.replace(/^(\d{3})(\d)/, '$1.$2').replace(/^(\d{3})\.(\d{3})(\d)/, '$1.$2.$3')
                    .replace(/\.(\d{3})(\d{1,2})$/, '.$1-$2');
        },

        async confirmarEscolha() {
            const e = this.escolha;
            let alvo;
            if (e.sel === 'outro') {
                if (!this.cpfTerceiroOk()) { showToast('CPF inválido — confira os dígitos.', 'error'); return; }
                alvo = { cpf: e.cpf, nome: (e.nome || '').trim().toUpperCase() };
            } else {
                const p = e.pessoas[e.sel];
                alvo = { cpf: p.cpf, nome: p.nome };
            }
            e.aberta = false;
            await this.iniciar(e.tipo, alvo);
        },

        async iniciar(tipo, alvo) {
            if (this.status === 'running' || this.juntada === 'running') return;
            let data;
            try {
                const resp = await fetch('/api/dossie-sd/iniciar/' + this.pajNorm + '/' + tipo, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(alvo || {}) });
                data = await resp.json().catch(() => ({}));
            } catch (e) {
                showToast('Falha de rede: ' + e, 'error');
                return;
            }
            if (!data.ok) {
                showToast('Erro: ' + (data.erro || 'falha ao iniciar o dossiê'), 'error');
                return;
            }
            this.status = 'running';
            this.nomeConsultado = (alvo && alvo.nome) || '';
            this.juntada = null;
            this.log = [];
            this.startPolling();
        },

        startPolling() {
            if (this._pollTimer) return;
            this._pollTimer = setInterval(async () => {
                await this.fetchStatus();
                if (this.status === 'done' || this.status === 'error') {
                    clearInterval(this._pollTimer);
                    this._pollTimer = null;
                    if (this.status === 'done') {
                        showToast((this.rotulo || 'Dossiê') + (this.nomeConsultado ? ' de ' + this.nomeConsultado : '') + ' gerado com sucesso', 'success');
                        if (this.arquivos.length) this.perguntaJuntada = true;
                    } else {
                        showToast('Erro ao gerar ' + (this.rotulo || 'o dossiê') + ': ' + (this.erro || 'ver log do servidor'), 'error');
                    }
                }
            }, 3000);
        },
    };
}
