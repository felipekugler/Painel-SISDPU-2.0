// Componente Alpine "Dossiê CadÚnico" — menu Consultas da página do PAJ (ver
// services/dossie_cadunico_service.py). Submenu Completo / Só Folha Resumo /
// Só Histórico da Família, one-click cada; polling de status até
// concluir, igual a dossie_sd.js. O login é automático pelo cofre; se alguma
// etapa ficar manual, o spinner mostra o aviso para o Defensor completar na
// janela. Toggle "Deixar a sessão aberta": não sai nem fecha a janela ao fim. Em sucesso, pergunta se junta o(s)
// PDF(s) ao SISDPU (modal em paj_detail.html).
function dossieCadunicoApp(pajNorm) {
    return {
        ...juntadaDossie('/api/dossie-cadunico', 'Dossiê CadÚnico V7'),  // juntada ao SISDPU — dossie_juntada.js
        pajNorm: pajNorm,
        status: 'idle',
        rotulo: '',
        erro: '',
        log: [],
        aguardandoLogin: false,
        movDescricao: '',
        mostrarSubmenu: false,
        manterSessao: false,  // toggle "Deixar a sessão aberta" (padrão: desligado → Sair + fecha a janela)
        perguntaJuntada: false,
        _pollTimer: null,

        async init() {
            await this.fetchStatus();
            if (this.status === 'running') this.startPolling();
            else if (this.juntada === 'running') this._acompanharJuntada();
            else if (this.status === 'done' && this.juntada === null && this.arquivos.length) this.perguntaJuntada = true;
        },

        async fetchStatus() {
            try {
                const data = await (await fetch('/api/dossie-cadunico/status/' + this.pajNorm)).json();
                this.status = data.status || 'idle';
                this.rotulo = data.rotulo || '';
                this.movDescricao = data.mov_descricao || '';
                this.erro = data.erro || '';
                this.log = data.log || [];
                this.arquivos = data.arquivos || [];
                this.juntada = data.juntada === undefined ? null : data.juntada;
                this.erroJuntada = data.erro_juntada || '';
                this.aguardandoLogin = !!data.aguardando_login
                    && this.log.some(l => l.level === 'aviso' && /login/i.test(l.msg));
            } catch (e) {
                this.status = 'error';
            }
        },

        ultimaMensagem() {
            const ultimo = this.log[this.log.length - 1];
            return ultimo ? ultimo.msg : '';
        },

        async iniciar(tipo) {
            if (this.status === 'running' || this.juntada === 'running') return;
            if (!(await garantirM365())) return;  // conector do código do Login CAIXA (14/12/2026)
            let data;
            try {
                const resp = await fetch('/api/dossie-cadunico/iniciar/' + this.pajNorm + '/' + tipo
                    + (this.manterSessao ? '?manter_sessao=1' : ''), { method: 'POST' });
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
                        showToast((this.rotulo || 'Dossiê') + ' gerado com sucesso', 'success');
                        if (this.arquivos.length) this.perguntaJuntada = true;
                    } else {
                        showToast('Erro ao gerar ' + (this.rotulo || 'o dossiê') + ': ' + (this.erro || 'ver log do servidor'), 'error');
                    }
                }
            }, 3000);
        },
    };
}
