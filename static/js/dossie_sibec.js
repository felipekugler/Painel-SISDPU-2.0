// Componente Alpine "Dossiê SIBEC" — menu Consultas da página do PAJ (ver
// services/dossie_sibec_service.py, 14/12/2026). Antes de gerar, pergunta de
// quem é a consulta (assistido, representante legal, pessoas da qualificação
// ou CPF de terceiro — mesma lista do Dossiê Seguro-Desemprego); depois faz
// polling do status e, em sucesso, pergunta se junta ao SISDPU.
function dossieSibecApp(pajNorm) {
    return {
        ...juntadaDossie('/api/dossie-sibec', 'Dossiê SIBEC'),  // juntada ao SISDPU — dossie_juntada.js
        pajNorm: pajNorm,
        status: 'idle',
        rotulo: '',
        erro: '',
        log: [],
        aguardandoLogin: false,
        nomeConsultado: '',
        perguntaJuntada: false,
        _pollTimer: null,
        escolha: { aberta: false, pessoas: [], sel: 0, cpf: '', nome: '', carregando: false },

        async init() {
            await this.fetchStatus();
            if (this.status === 'running') this.startPolling();
            else if (this.juntada === 'running') this._acompanharJuntada();
            else if (this.status === 'done' && this.juntada === null && this.arquivos.length) this.perguntaJuntada = true;
        },

        async fetchStatus() {
            try {
                const data = await (await fetch('/api/dossie-sibec/status/' + this.pajNorm)).json();
                this.status = data.status || 'idle';
                this.rotulo = data.rotulo || '';
                this.erro = data.erro || '';
                this.log = data.log || [];
                this.arquivos = data.arquivos || [];
                this.aguardandoLogin = !!data.aguardando_login && this.status === 'running';
                this.nomeConsultado = data.nome_consultado || '';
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

        async abrirEscolha() {
            if (this.status === 'running' || this.juntada === 'running') return;
            this.escolha = { aberta: true, pessoas: [], sel: 0, cpf: '', nome: '', carregando: true };
            let resp = null;
            try { resp = await fetch('/api/dossie-sd/pessoas/' + this.pajNorm); } catch (e) {}
            if (!resp || !resp.ok) {
                this.escolha.aberta = false;
                showToast('Não consegui ler as pessoas do PAJ' + (resp && resp.status === 404 ? ' — reinicie o painel.' : '.'), 'error');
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
            if (!(await garantirM365())) return;  // conector do código do Login CAIXA
            await this.iniciar(alvo);
        },

        async iniciar(alvo) {
            if (this.status === 'running' || this.juntada === 'running') return;
            let data;
            try {
                const resp = await fetch('/api/dossie-sibec/iniciar/' + this.pajNorm, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(alvo || {}) });
                data = await resp.json().catch(() => ({}));
            } catch (e) {
                showToast('Falha de rede: ' + e, 'error');
                return;
            }
            if (!data.ok) {
                showToast('Erro: ' + (data.erro || 'falha ao iniciar o Dossiê SIBEC'), 'error');
                return;
            }
            this.status = 'running';
            this.aguardandoLogin = true;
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
                        showToast('Dossiê SIBEC' + (this.nomeConsultado ? ' de ' + this.nomeConsultado : '') + ' gerado com sucesso', 'success');
                        if (this.arquivos.length) this.perguntaJuntada = true;
                    } else {
                        showToast('Erro ao gerar o Dossiê SIBEC: ' + (this.erro || 'ver log do servidor'), 'error');
                    }
                }
            }, 3000);
        },
    };
}
