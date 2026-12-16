// "Dar mera ciência" em segundo plano, acompanhada em QUALQUER tela do painel
// (pedido do usuário 16/12/2026): o modal de confirmação fecha ao confirmar e o
// trabalho segue no servidor (`_JOBS` em routes/intimacoes.py, à prova de
// navegação). Este componente, montado em base.html, consulta
// `/api/mera-ciencia/estado`:
//   - em andamento → card flutuante discreto (canto inferior esquerdo);
//   - sucesso → nada;
//   - falha → aviso em primeiro plano, até o usuário fechar (o servidor guarda
//     a falha, então ela aparece na tela em que o usuário estiver, mesmo depois
//     de trocar de página).
// Um job visto em andamento que some sem desfecho registrado (painel reiniciado
// no meio) também vira aviso — guardado em localStorage, vale para todas as abas.
function meraCienciaGlobal() {
    const K_VISTOS = 'mc-global-vistos';
    const K_LOCAIS = 'mc-global-falhas-locais';
    const ler = (k, padrao) => { try { return JSON.parse(localStorage.getItem(k)) || padrao; } catch (e) { return padrao; } };
    const gravar = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* ignore */ } };
    return {
        ativos: [],
        falhas: [],
        _timer: null,
        init() {
            window.addEventListener('mera-ciencia-iniciada', () => {
                setTimeout(() => this.consultar(), 800);
            });
            window.addEventListener('storage', (e) => {
                if (e.key === K_LOCAIS) this._montarFalhas(this._falhasServidor || []);
            });
            this.consultar();
        },
        fmtProcesso(n) {
            const d = String(n || '').replace(/\D/g, '');
            if (d.length !== 20) return n || '';
            return d.slice(0, 7) + '-' + d.slice(7, 9) + '.' + d.slice(9, 13) + '.' + d.slice(13, 14) + '.' + d.slice(14, 16) + '.' + d.slice(16);
        },
        _montarFalhas(doServidor) {
            this._falhasServidor = doServidor;
            this.falhas = [...doServidor, ...ler(K_LOCAIS, [])];
        },
        async consultar() {
            clearTimeout(this._timer);
            let r = null;
            try { r = await (await fetch('/api/mera-ciencia/estado')).json(); } catch (e) { /* painel fora do ar */ }
            if (r && r.ok) {
                const ativos = r.ativos || [];
                const ativosSet = new Set(ativos.map((a) => a.chave));
                const concluidos = new Set(r.concluidos || []);
                const vistos = ler(K_VISTOS, {});
                const locais = ler(K_LOCAIS, []);
                for (const [chave, info] of Object.entries(vistos)) {
                    if (ativosSet.has(chave)) continue;
                    if (!concluidos.has(chave)) {
                        locais.push({
                            id: 'local-' + Date.now() + '-' + Math.random().toString(36).slice(2),
                            processo: info.processo, paj: info.paj, local: true,
                            msg: 'A execução foi interrompida antes de terminar (o painel foi reiniciado ou ficou fora do ar).',
                        });
                    }
                    delete vistos[chave];
                }
                for (const a of ativos) vistos[a.chave] = { processo: a.processo, paj: a.paj };
                gravar(K_VISTOS, vistos);
                gravar(K_LOCAIS, locais);
                this.ativos = ativos;
                this._montarFalhas(r.falhas || []);
            }
            this._timer = setTimeout(() => this.consultar(), this.ativos.length ? 3000 : 20000);
        },
        async fecharFalha() {
            const f = this.falhas[0];
            if (!f) return;
            if (f.local) {
                gravar(K_LOCAIS, ler(K_LOCAIS, []).filter((x) => x.id !== f.id));
                this._montarFalhas((this._falhasServidor || []));
            } else {
                this._montarFalhas((this._falhasServidor || []).filter((x) => x.id !== f.id));
                try { await fetch('/api/mera-ciencia/falhas/' + encodeURIComponent(f.id) + '/ciente', { method: 'POST' }); } catch (e) { /* ignore */ }
            }
        },
    };
}
