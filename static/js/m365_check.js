// Verificação do conector Microsoft 365 antes dos dossiês que usam o Login
// CAIXA (CadÚnico V7 e SIBEC) — 14/12/2026. O código de validação do login é
// lido do e-mail por esse conector; sem autorização, o painel avisa ANTES de
// começar, num modal com o passo a passo para reautenticar
// (templates/partials/m365_modal.html, ver services/m365_status_service.py).
// garantirM365() → true: pode seguir; false: o Defensor cancelou.
document.addEventListener('alpine:init', () => {
    Alpine.store('m365', {
        aberto: false, verificando: false, status: '', _resolver: null,
        responder(valor) {
            this.aberto = false;
            const r = this._resolver; this._resolver = null;
            if (r) r(valor);
        },
        async verificarDeNovo() {
            this.verificando = true;
            try {
                const j = await (await fetch('/api/m365/status')).json();
                this.status = j.status || '';
                if (j.ok) { showToast('Microsoft 365 autenticado — seguindo com o dossiê.', 'success'); this.responder(true); }
                else showToast('O conector Microsoft 365 continua sem autorização.', 'error');
            } catch (e) { showToast('Não consegui verificar: ' + e, 'error'); }
            this.verificando = false;
        },
    });
});

async function garantirM365() {
    let j = null;
    // a verificação leva alguns segundos (abre o Claude CLI): avisa se demorar
    const aviso = setTimeout(() => showToast('Verificando o conector Microsoft 365 do Login CAIXA…', 'info'), 800);
    try { j = await (await fetch('/api/m365/status')).json(); } catch (e) { return true; }  // em dúvida, não trava
    finally { clearTimeout(aviso); }
    if (!j || j.ok) return true;
    const st = Alpine.store('m365');
    st.status = j.status || '';
    st.aberto = true;
    return new Promise((res) => { st._resolver = res; });
}
