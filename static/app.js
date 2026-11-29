/**
 * Controlador principal da aplicação frontend (SPA / PWA).
 * Gerencia ciclo de vida, polling, views, lista reordenável e eventos.
 */

let _estadoApp = null;
let _versaoAtual = 0;
let _intervaloPolling = null;
let _paradaSelecionadaManual = null;
let _sortableInstance = null;
let _posicaoGpsAtual = null;
let _ajustePinoEstado = null;
let _alternandoCronometro = false;

function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function normalizarTextoBusca(str) {
  return String(str || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .trim();
}

// =========================================================================
// INICIALIZAÇÃO E CICLO DE VIDA
// =========================================================================

document.addEventListener('DOMContentLoaded', () => {
  inicializarTema();
  registrarServiceWorker();
  configurarNavegacaoHistorico();
  configurarEventosBotoes();
  carregarRegioesDisponiveis();
  iniciarPolling();
  solicitarGeolocalizacao();
});

async function carregarRegioesDisponiveis() {
  const sel = document.getElementById('select-regiao');
  if (!sel) return;
  try {
    const res = await fetch('/api/regioes');
    if (!res.ok) return;
    const regioes = await res.json();
    if (Array.isArray(regioes) && regioes.length > 0) {
      const valAtual = sel.value || 'lago-sul';
      sel.innerHTML = regioes.map(r => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.nome || r.id)}</option>`).join('');
      if (regioes.some(r => r.id === valAtual)) {
        sel.value = valAtual;
      }
    }
  } catch (e) {
    console.warn('Erro ao carregar regiões:', e);
  }
}

function registrarServiceWorker() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(err => {
      console.warn('Falha ao registrar Service Worker:', err);
    });
  }
}

function solicitarGeolocalizacao() {
  if ('geolocation' in navigator) {
    // 1. Tenta obter sinal imediato do GPS
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        _posicaoGpsAtual = {
          lat: pos.coords.latitude,
          lon: pos.coords.longitude
        };
        if (_estadoApp && _estadoApp.fase === 'EM_ROTA' && typeof centralizarNoGps === 'function') {
          centralizarNoGps(_posicaoGpsAtual);
        }
      },
      (err) => {
        console.warn('GPS inicial:', err.message);
      },
      { enableHighAccuracy: true, timeout: 8000 }
    );

    // 2. Acompanha movimentação contínua
    navigator.geolocation.watchPosition(
      (pos) => {
        _posicaoGpsAtual = {
          lat: pos.coords.latitude,
          lon: pos.coords.longitude
        };
        if (_estadoApp && _estadoApp.fase === 'EM_ROTA') {
          const prox = typeof obterProximaParadaPendente === 'function' ? obterProximaParadaPendente() : null;
          if (typeof atualizarMapa === 'function') {
            const pontoBase = _estadoApp.base || (_estadoApp.rota ? { lat: _estadoApp.rota.base_lat, lon: _estadoApp.rota.base_lon, nome: 'Base' } : null);
            atualizarMapa(_estadoApp.paradas, _estadoApp.trajeto, prox ? prox.id : null, _posicaoGpsAtual, pontoBase);
          }
        }
      },
      (err) => {
        console.warn('Geolocalização indisponível:', err.message);
      },
      { enableHighAccuracy: true, maximumAge: 5000, timeout: 10000 }
    );
  }
}

// =========================================================================
// POLLING CONDICIONAL (ECONOMIA DE BATERIA)
// =========================================================================

function iniciarPolling() {
  buscarEstadoServidor();
  _intervaloPolling = setInterval(() => {
    if (!document.hidden) {
      buscarEstadoServidor();
    }
  }, 3000);

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      buscarEstadoServidor();
    }
  });
}

async function buscarEstadoServidor() {
  try {
    const atId = _estadoApp?.rota?.at_id || '';
    const fase = _estadoApp?.fase || 'SEM_ROTA';
    const res = await fetch(`/api/estado?versao=${_versaoAtual}&at_id=${encodeURIComponent(atId)}&fase=${encodeURIComponent(fase)}`);
    if (res.status === 304) {
      return; // Nada mudou no servidor
    }
    if (!res.ok) return;

    const dados = await res.json();
    if (dados && dados.modificado) {
      aplicarNovoEstado(dados);
    }
  } catch (e) {
    console.warn('Erro na sincronização:', e);
  }
}

// Aplica o estado recebido imediatamente e oculta qualquer tela de carregamento
function aplicarNovoEstado(dados) {
  if (!dados) return;
  _estadoApp = dados;
  window._estadoApp = dados;
  _versaoAtual = dados.versao !== undefined ? dados.versao : 0;
  renderizarInterfaceCompleta();
  esconderLoading();
}

// =========================================================================
// RENDERIZAÇÃO DE VIEWS E CONTROLE DE NAVEGAÇÃO
// =========================================================================

function trocarView(idView, registrarHistorico = true) {
  document.querySelectorAll('.view').forEach(v => v.classList.remove('ativa'));
  const ativa = document.getElementById(idView);
  if (ativa) ativa.classList.add('ativa');

  if (typeof garantirTamanhoMapa === 'function') {
    if (idView === 'view-rota' && window._mapaRota) {
      garantirTamanhoMapa(window._mapaRota);
    } else if (idView === 'view-preparacao' && window._mapaPrep) {
      garantirTamanhoMapa(window._mapaPrep);
    }
  }

  if (registrarHistorico && window.history && window.history.pushState) {
    window.history.pushState({ screen: idView }, '');
  }

  atualizarBotaoVoltarHeader();
}

function renderizarInterfaceCompleta() {
  if (!_estadoApp) return;

  const fase = _estadoApp.fase;
  const emTeste = _estadoApp.rota && _estadoApp.rota.modo_teste;

  // Faixa de teste
  const banner = document.getElementById('banner-teste');
  if (banner) {
    banner.style.display = emTeste ? 'flex' : 'none';
  }

  // Header stats
  const headerStats = document.getElementById('header-stats-panel');
  if (headerStats) {
    headerStats.style.display = fase === 'EM_ROTA' ? 'block' : 'none';
    if (fase === 'EM_ROTA') {
      atualizarHeaderStats();
    }
  }

  // Card dinâmico de rota ativa na tela inicial (view-inicio)
  const cardRotaAtiva = document.getElementById('card-rota-ativa-inicio');
  const badgeProgresso = document.getElementById('badge-rota-ativa-progresso');
  if (cardRotaAtiva) {
    if (fase === 'EM_ROTA' || fase === 'PREPARACAO') {
      cardRotaAtiva.style.display = 'block';
      const concluidas = (_estadoApp.paradas || []).filter(p => p.status === 'concluida' || p.status === 'insucesso').length;
      const total = (_estadoApp.paradas || []).length;
      if (badgeProgresso) badgeProgresso.textContent = `${concluidas}/${total} paradas`;
    } else {
      cardRotaAtiva.style.display = 'none';
    }
  }

  // Atualiza texto do menu para priorização de comércios
  const txtPriorizarCom = document.getElementById('menu-txt-priorizar-comercio');
  if (txtPriorizarCom && _estadoApp.rota) {
    txtPriorizarCom.textContent = _estadoApp.rota.priorizar_comercios !== 0 ? 'SIM' : 'NÃO';
  }

  const rotaAtualId = _estadoApp.rota ? _estadoApp.rota.at_id : null;
  if (rotaAtualId !== window._idUltimaRota) {
    window._idUltimaRota = rotaAtualId;
    if (typeof resetarEstadoVisualizacaoMapa === 'function') {
      resetarEstadoVisualizacaoMapa();
    }
  }

  const viewAtivaEl = document.querySelector('.view.ativa');
  const idViewAtiva = viewAtivaEl ? viewAtivaEl.id : '';

  if (fase === 'SEM_ROTA') {
    trocarView('view-inicio', false);
  } else if (fase === 'PREPARACAO') {
    if (!window._navegouManualmenteParaInicio && idViewAtiva !== 'view-inicio') {
      trocarView('view-preparacao', false);
    }
    renderizarViewPreparacao();
  } else if (fase === 'EM_ROTA') {
    // Se o usuário está no menu inicial propositalmente, não força trocar view a cada tick de polling
    if (!window._navegouManualmenteParaInicio && idViewAtiva !== 'view-inicio') {
      trocarView('view-rota', false);
    }
    renderizarViewRota();
  } else if (fase === 'ENCERRAMENTO') {
    if (idViewAtiva !== 'view-inicio') {
      trocarView('view-encerramento', false);
    }
    renderizarViewEncerramento();
  }

  // Se o modal de detalhes da parada estiver aberto, atualiza seus pacotes em tempo real (ex: ao clicar em Desfazer)
  const modalDet = document.getElementById('modal-detalhes-parada');
  if (modalDet && modalDet.style.display === 'flex' && _paradaIdNoModalDetalhes) {
    const existeDet = (_estadoApp.paradas || []).some(it => it.id === _paradaIdNoModalDetalhes);
    if (existeDet) {
      abrirModalDetalhesParada(_paradaIdNoModalDetalhes, false);
    } else {
      modalDet.style.display = 'none';
      _paradaIdNoModalDetalhes = null;
    }
  }

  const modalCfg = document.getElementById('modal-config-parada');
  if (modalCfg && modalCfg.style.display === 'flex' && _paradaIdNoModalConfig) {
    const existeCfg = (_estadoApp.paradas || []).some(it => it.id === _paradaIdNoModalConfig);
    if (!existeCfg) {
      modalCfg.style.display = 'none';
      _paradaIdNoModalConfig = null;
    }
  }

  atualizarBotaoVoltarHeader();
}

function atualizarHeaderStats() {
  const met = _estadoApp.metricas || {};
  const prev = _estadoApp.previsao || {};

  const prog = document.getElementById('stat-progresso');
  if (prog) prog.textContent = `${met.paradas_concluidas || 0}/${met.total_paradas || 0}`;

  const eta = document.getElementById('stat-eta');
  const tend = document.getElementById('stat-tendencia');
  const ritmo = document.getElementById('stat-ritmo');
  const btnCrono = document.getElementById('btn-cronometro-toggle');

  const cronoAtivo = Boolean(prev.cronometro_ativo);
  const cronoIniciado = prev.cronometro_iniciado !== false;

  if (btnCrono) {
    if (cronoAtivo) {
      btnCrono.textContent = '⏸ Pausar';
      btnCrono.className = 'btn-crono-pill ativo';
    } else if (cronoIniciado) {
      btnCrono.textContent = '▶ Retomar';
      btnCrono.className = 'btn-crono-pill aguardando';
    } else {
      btnCrono.textContent = '▶ Iniciar';
      btnCrono.className = 'btn-crono-pill aguardando';
    }
  }

  if (prev.disponivel === false || !prev.eta_horario) {
    if (eta) {
      if (!cronoIniciado) {
        eta.textContent = '--:--';
      } else {
        const msgCurta = String(prev.mensagem || '').replace('Calculando ritmo ', 'Calc. ');
        eta.textContent = msgCurta || 'Calc...';
      }
    }
    if (tend) tend.textContent = cronoIniciado ? '⏳' : '⏸';
    if (ritmo) ritmo.textContent = '--';
  } else {
    if (eta) eta.textContent = prev.eta_horario || '--:--';
    if (tend) {
      if (!cronoAtivo) {
        tend.textContent = '⏸';
      } else {
        const t = prev.tendencia;
        tend.textContent = t === 'adiantada' ? '🟢' : (t === 'atrasada' ? '🔴' : '🟡');
      }
    }
    if (ritmo) {
      const rp = prev.ritmo_pacotes_hora || prev.ritmo_paradas_hora || 0;
      ritmo.textContent = rp;
    }
  }

  const bar = document.getElementById('progress-bar');
  if (bar && met.total_paradas > 0) {
    const pct = Math.round((met.paradas_concluidas / met.total_paradas) * 100);
    bar.style.width = `${pct}%`;
  }
}

async function alternarCronometro() {
  if (_alternandoCronometro) return;
  _alternandoCronometro = true;
  const prev = _estadoApp?.previsao || {};
  const estaAtivo = Boolean(prev.cronometro_ativo);
  const endpoint = estaAtivo ? '/api/rota/cronometro/pause' : '/api/rota/cronometro/play';
  try {
    const res = await fetch(endpoint, { method: 'POST' });
    if (res.ok) {
      const dados = await res.json();
      aplicarNovoEstado(dados);
      exibirToast(estaAtivo ? '⏸ Cronômetro pausado (tempo não será contado)' : '▶ Cronômetro ativo! Contando ritmo de entregas.');
    }
  } catch (e) {
    console.error('Erro ao alternar cronômetro:', e);
  } finally {
    _alternandoCronometro = false;
  }
}

// =========================================================================
// VIEW PREPARAÇÃO
// =========================================================================

function renderizarViewPreparacao() {
  const met = _estadoApp.metricas || {};
  const paradas = _estadoApp.paradas || [];

  const np = document.getElementById('prep-num-pacotes');
  if (np) np.textContent = met.total_pacotes || 0;

  const nst = document.getElementById('prep-num-paradas');
  if (nst) nst.textContent = met.total_paradas || 0;

  const ncom = document.getElementById('prep-num-comercios');
  const totalComercios = paradas.filter(p => p.is_comercio).length;
  if (ncom) ncom.textContent = totalComercios;

  const nkm = document.getElementById('prep-km-estimado');
  if (nkm) nkm.textContent = `${met.distancia_km || 0} km`;

  const aviso = document.getElementById('prep-aviso-outliers');
  const temOutlier = paradas.some(p => p.fora_da_area);
  if (aviso) aviso.style.display = temOutlier ? 'block' : 'none';

  // Alerta de pacotes com endereços suspeitos / coordenadas falsas da Shopee
  const avisoSusp = document.getElementById('prep-aviso-suspeitos');
  const listaSusp = document.getElementById('prep-lista-suspeitos');
  const qtdSusp = document.getElementById('prep-qtd-suspeitos');
  const suspeitas = paradas.filter(p => p.suspeito);

  if (avisoSusp && listaSusp && qtdSusp) {
    avisoSusp.style.display = suspeitas.length > 0 ? 'block' : 'none';
    qtdSusp.textContent = suspeitas.length;
    listaSusp.innerHTML = suspeitas.map(p => `
      <div style="background: var(--bg-card); padding: 8px; border-radius: 6px; border-left: 3px solid var(--color-perigo);">
        <b style="color: var(--color-perigo);">#${p.ordem}: ${escapeHtml(p.endereco)}</b><br>
        <span style="color: var(--text-main);">${escapeHtml(p.alerta_inconsistencia || 'Possível bug de coordenada da Shopee')}</span>
      </div>
    `).join('');
  }

  // Atualiza mapa de pré-visualização na tela de preparação
  if (typeof atualizarMapaPrep === 'function') {
    const pontoBase = _estadoApp.base || (_estadoApp.rota ? { lat: _estadoApp.rota.base_lat, lon: _estadoApp.rota.base_lon, nome: 'Base' } : null);
    atualizarMapaPrep(paradas, _estadoApp.trajeto, pontoBase);
  }
}


// =========================================================================
// VIEW ROTA (MAPA E LISTA)
// =========================================================================

function obterProximaParadaPendente() {
  if (!_estadoApp || !_estadoApp.paradas) return null;
  if (_paradaSelecionadaManual) {
    const atualizada = _estadoApp.paradas.find(p => p.id === _paradaSelecionadaManual.id);
    if (atualizada && (atualizada.status === 'pendente' || atualizada.status === 'parcial')) {
      _paradaSelecionadaManual = atualizada;
      return atualizada;
    }
    _paradaSelecionadaManual = null;
  }
  return _estadoApp.paradas.find(p => p.status === 'pendente' || p.status === 'parcial') || null;
}

function renderizarViewRota() {
  const paradas = _estadoApp.paradas || [];
  const proxima = obterProximaParadaPendente();

  // Renderiza no mapa
  const posRef = _posicaoGpsAtual || (_estadoApp.posicao_simulada || null);
  const pontoBase = _estadoApp.base || (_estadoApp.rota ? { lat: _estadoApp.rota.base_lat, lon: _estadoApp.rota.base_lon, nome: 'Base' } : null);
  atualizarMapa(paradas, _estadoApp.trajeto, proxima ? proxima.id : null, posRef, pontoBase);

  // Atualiza Bottom Sheet
  renderizarBottomSheet(proxima);

  // Renderiza Lista
  renderizarListaParadas(paradas);

  // Renderiza Subview Infos
  renderizarViewInfos();
}

function renderizarBottomSheet(parada) {
  const bs = document.getElementById('bottom-sheet');
  if (!bs) return;

  if (!parada) {
    bs.innerHTML = `
      <div style="text-align: center; padding: 10px;">
        <h3 style="color: var(--color-sucesso);">🎉 Todas as paradas concluídas!</h3>
        <button id="btn-ir-encerramento" class="btn-start" style="margin-top: 10px; width: 100%;">
          Finalizar Rota
        </button>
      </div>
    `;
    const btn = document.getElementById('btn-ir-encerramento');
    if (btn) btn.onclick = abrirEncerramento;
    return;
  }

  const isCom = parada.is_comercio;
  const isSusp = Boolean(parada.suspeito);
  const isParcial = parada.status === 'parcial';
  const totalPacotes = parada.total_pacotes || 1;
  const pacotesRestantes = (parada.pacotes || []).filter(pct => pct.status === 'pendente').length;
  const pctsCodes = (parada.pacotes || []).map(p => p.spx_tn).join(', ');

  const avisoSuspeitoHtml = isSusp ? `
    <div style="background: rgba(244, 67, 54, 0.16); border: 1px solid var(--color-perigo); padding: 8px 10px; border-radius: 6px; font-size: 12px; color: var(--color-perigo); line-height: 1.4;">
      <b>⚠️ ALERTA: ENDEREÇO OU CEP INCOERENTE</b><br>
      <span style="color: var(--text-main);">${escapeHtml(parada.alerta_inconsistencia || 'Possível bug de coordenada da Shopee')}</span>
    </div>
  ` : '';

  bs.innerHTML = `
    <div style="display: flex; justify-content: space-between; align-items: center;">
      <span style="font-weight: 800; font-size: 15px; color: var(--accent-shopee);">Parada #${parada.ordem}</span>
      <div style="display: flex; gap: 6px;">
        ${isParcial ? `<span style="background: var(--color-aviso); color: #000; padding: 3px 6px; border-radius: 4px; font-size: 11px; font-weight: 800;">⏳ PARCIAL (${pacotesRestantes}/${totalPacotes} faltam)</span>` : ''}
        ${isSusp ? '<span style="background: var(--color-perigo); color: #fff; padding: 3px 6px; border-radius: 4px; font-size: 11px; font-weight: 800;">⚠️ ROTA ERRADA</span>' : ''}
        <span class="${isCom ? 'badge-comercio' : 'badge-casa'}">${isCom ? '🏪 Comércio' : '🏠 Casa'}</span>
      </div>
    </div>

    ${avisoSuspeitoHtml}

    <div style="font-size: 16px; font-weight: 700; line-height: 1.3; cursor: pointer;" onclick="abrirModalDetalhesParada(${parada.id})">
      ${escapeHtml(parada.endereco)}
    </div>

    <div style="font-size: 13px; color: var(--text-muted); cursor: pointer;" onclick="abrirModalDetalhesParada(${parada.id})">
      📦 ${isParcial ? `<b>${pacotesRestantes} pendente(s)</b> de ${totalPacotes}` : `${totalPacotes} pacote(s)`}: <small style="color: var(--text-faint);">${escapeHtml(pctsCodes)}</small>
    </div>

    <div class="btn-group-actions" style="margin-top: 6px;">
      <button class="btn-nav-waze" onclick="abrirWaze(${parada.lat}, ${parada.lon})">
        🧭 Waze
      </button>
      <button class="btn-entregue" onclick="marcarParadaEntregue(${parada.id})">
        ✓ Entregue
      </button>
      <button class="btn-secondary" style="color: var(--color-perigo); border-color: var(--color-perigo); font-weight: bold; min-width: 50px; padding: 6px 10px;" title="Marcar Insucesso" onclick="marcarInsucessoParadaDireto(${parada.id})">
        ❌ Insucesso
      </button>
    </div>
  `;
}

async function marcarInsucessoParadaDireto(paradaId) {
  try {
    const res = await fetch(`/api/parada/${paradaId}/insucesso`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ motivo: 'Insucesso registrado' })
    });
    if (res.ok) {
      exibirToast('Parada marcada como insucesso');
      _paradaSelecionadaManual = null;
      buscarEstadoServidor();
    }
  } catch (e) {
    console.error('Erro ao marcar insucesso:', e);
  }
}

async function marcarInsucessoRotaErrada(paradaId) {
  await marcarInsucessoParadaDireto(paradaId);
}

async function reativarParada(paradaId) {
  try {
    const res = await fetch(`/api/parada/${paradaId}/reativar`, { method: 'POST' });
    if (res.ok) {
      exibirToast('Parada reativada para entregas pendentes!');
      buscarEstadoServidor();
    }
  } catch (e) {
    console.error('Erro ao reativar parada:', e);
  }
}

function abrirWaze(lat, lon) {
  const latNum = Number(lat);
  const lonNum = Number(lon);
  if (!Number.isFinite(latNum) || !Number.isFinite(lonNum)) return;
  const url = `https://waze.com/ul?ll=${encodeURIComponent(latNum)},${encodeURIComponent(lonNum)}&navigate=yes`;
  window.open(url, '_blank', 'noopener,noreferrer');
}

async function marcarParadaEntregue(paradaId) {
  try {
    const res = await fetch(`/api/parada/${paradaId}/concluir`, { method: 'POST' });
    if (res.ok) {
      exibirToast('Entrega registrada com sucesso!');
      _paradaSelecionadaManual = null;
      buscarEstadoServidor();
    }
  } catch (e) {
    console.error('Erro ao concluir parada:', e);
  }
}

window.selecionarParadaManual = function(parada) {
  _paradaSelecionadaManual = parada;
  renderizarBottomSheet(parada);
};

// =========================================================================
// LISTA DE PARADAS E SORTABLE (DRAG & DROP)
// =========================================================================

function renderizarListaParadas(paradas) {
  const container = document.getElementById('container-paradas-lista');
  if (!container) return;

  const termoBusca = normalizarTextoBusca(document.getElementById('input-busca-lista')?.value || '');
  const btnLimparBusca = document.getElementById('btn-limpar-busca-lista');
  if (btnLimparBusca) {
    btnLimparBusca.style.display = termoBusca ? 'flex' : 'none';
  }

  let lista = paradas;
  if (termoBusca) {
    const termoOrdem = termoBusca.startsWith('#') ? termoBusca.slice(1) : '';
    lista = paradas.filter(p => {
      const matchEnd = normalizarTextoBusca(p.endereco).includes(termoBusca);
      const matchQuadra = normalizarTextoBusca(p.quadra).includes(termoBusca);
      const matchStop = normalizarTextoBusca(p.stop_shopee).includes(termoBusca);
      const matchOrdem = termoOrdem ? String(p.ordem) === termoOrdem : false;
      const matchPcts = (p.pacotes || []).some(pct =>
        normalizarTextoBusca(pct.spx_tn).includes(termoBusca) ||
        normalizarTextoBusca(pct.endereco_original).includes(termoBusca)
      );
      return matchEnd || matchQuadra || matchStop || matchOrdem || matchPcts;
    });
  }

  const pendentes = lista.filter(p => p.status === 'pendente' || p.status === 'parcial');
  const insucessos = lista.filter(p => p.status === 'insucesso');
  const concluidas = lista.filter(p => p.status === 'concluida');

  let html = '';

  // 1. SEÇÃO DE PARADAS PENDENTES (PRÓXIMAS ENTREGAS)
  html += `
    <div style="display: flex; justify-content: space-between; align-items: center; margin: 6px 0 8px 4px;">
      <span style="font-weight: 800; font-size: 13px; color: var(--accent-shopee); text-transform: uppercase; letter-spacing: 0.5px;">
        📦 Próximas Entregas (${pendentes.length})
      </span>
      <span style="font-size: 11px; color: var(--text-muted);">${termoBusca ? 'Limpe a busca para reordenar' : 'Arraste pelo número para reordenar'}</span>
    </div>
    <div id="lista-paradas-pendentes" style="display: flex; flex-direction: column; gap: 8px;">
  `;

  if (pendentes.length === 0) {
    html += `
      <div style="background: var(--bg-card); padding: 16px; border-radius: var(--radius-sm); text-align: center; color: var(--text-muted); font-size: 13px; border: 1px dashed var(--border-subtle);">
        ${termoBusca ? '🔍 Nenhuma entrega encontrada para esta busca.' : '🎉 Nenhuma entrega pendente! Todas foram concluídas ou registradas.'}
      </div>
    `;
  } else {
    pendentes.forEach(p => {
      const tipoClasse = p.is_comercio ? 'comercio' : 'casa';
      const isSusp = Boolean(p.suspeito);
      const isParcial = p.status === 'parcial';
      const pctsPend = (p.pacotes || []).filter(pct => pct.status === 'pendente').length;
      html += `
        <div class="parada-card ${tipoClasse}" data-id="${p.id}" style="${isSusp ? 'border-right: 5px solid var(--color-perigo);' : (isParcial ? 'border-right: 5px solid var(--color-aviso);' : '')}">
          <div class="parada-ordem" title="Arraste para reordenar">${isSusp ? '⚠️' : '#' + p.ordem}</div>
          <div class="parada-info" onclick="abrirModalDetalhesParada(${p.id})">
            <div style="font-weight: 700; font-size: 14px;">
              ${escapeHtml(p.endereco)}
              ${isParcial ? `<span style="background: var(--color-aviso); color: #000; padding: 2px 5px; border-radius: 4px; font-size: 10px; font-weight: 800; margin-left: 6px;">⏳ PARCIAL (${pctsPend}/${p.total_pacotes} restam)</span>` : ''}
              ${isSusp ? '<span style="color: var(--color-perigo); font-size: 11px; margin-left: 6px;">[ROTA ERRADA]</span>' : ''}
            </div>
            <div style="font-size: 12px; color: var(--text-muted); margin-top: 2px;">
              ${escapeHtml(p.quadra || 'Lago Sul')} · 📦 ${isParcial ? `${pctsPend}/${p.total_pacotes} pendentes` : `${p.total_pacotes} pacotes`} · ${p.horario_previsto ? '🕒 ' + escapeHtml(p.horario_previsto) : ''}
            </div>
            ${isSusp ? `<div style="font-size: 11px; color: var(--color-perigo); margin-top: 2px;">${escapeHtml(p.alerta_inconsistencia || '')}</div>` : ''}
          </div>
          <div style="display: flex; gap: 4px; align-items: center;">
            <button class="btn-icon" style="width: 36px; height: 36px; font-size: 14px;" title="Ver no Mapa" onclick="event.stopPropagation(); focarNoMapa(${p.id})">
              🗺️
            </button>
            <button class="btn-icon" style="width: 36px; height: 36px; font-size: 14px;" title="Alternar Comércio/Casa" onclick="event.stopPropagation(); alternarComercio(${p.id}, ${!p.is_comercio})">
              ${p.is_comercio ? '🏪' : '🏠'}
            </button>
          </div>
        </div>
      `;
    });
  }
  html += `</div>`;

  // 2. SEÇÃO DE OCORRÊNCIAS / INSUCESSOS (AO FINAL)
  if (insucessos.length > 0) {
    html += `
      <div style="display: flex; justify-content: space-between; align-items: center; margin: 20px 0 8px 4px; border-top: 1px solid var(--border-subtle); padding-top: 14px;">
        <span style="font-weight: 800; font-size: 13px; color: var(--color-perigo); text-transform: uppercase; letter-spacing: 0.5px;">
          ❌ Ocorrências / Insucessos (${insucessos.length})
        </span>
      </div>
      <div style="display: flex; flex-direction: column; gap: 8px;">
    `;
    insucessos.forEach(p => {
      html += `
        <div class="parada-card" style="border-left: 4px solid var(--color-perigo); opacity: 0.95; background: rgba(244, 67, 54, 0.06);" onclick="abrirModalDetalhesParada(${p.id})">
          <div class="parada-ordem" style="background: var(--color-perigo); color: #fff;">✕</div>
          <div class="parada-info">
            <div style="font-weight: 700; font-size: 14px; color: var(--color-perigo);">
              ${escapeHtml(p.endereco)}
            </div>
            <div style="font-size: 12px; color: var(--text-muted); margin-top: 2px;">
              ${escapeHtml(p.motivo_insucesso || 'Insucesso registrado')} · 📦 ${p.total_pacotes} pacote(s)
            </div>
          </div>
          <div style="display: flex; gap: 6px; align-items: center;">
            <button class="btn-secondary" style="min-height: 32px; padding: 4px 10px; font-size: 12px; border-color: var(--accent-shopee); color: var(--accent-shopee);" onclick="event.stopPropagation(); reativarParada(${p.id})">
              Reativar
            </button>
          </div>
        </div>
      `;
    });
    html += `</div>`;
  }

  // 3. SEÇÃO DE ENTREGAS CONCLUÍDAS (AO FINAL, ATENUADAS)
  if (concluidas.length > 0) {
    html += `
      <div style="display: flex; justify-content: space-between; align-items: center; margin: 20px 0 8px 4px; border-top: 1px solid var(--border-subtle); padding-top: 14px;">
        <span style="font-weight: 800; font-size: 13px; color: var(--color-sucesso); text-transform: uppercase; letter-spacing: 0.5px;">
          ✅ Entregas Concluídas (${concluidas.length})
        </span>
      </div>
      <div style="display: flex; flex-direction: column; gap: 6px;">
    `;
    concluidas.forEach(p => {
      html += `
        <div class="parada-card concluida" style="opacity: 0.65;" onclick="abrirModalDetalhesParada(${p.id})">
          <div class="parada-ordem" style="background: var(--color-sucesso); color: #fff;">✓</div>
          <div class="parada-info">
            <div style="font-weight: 600; font-size: 13px; text-decoration: line-through;">
              ${escapeHtml(p.endereco)}
            </div>
            <div style="font-size: 11px; color: var(--text-muted); margin-top: 2px;">
              ${escapeHtml(p.quadra || 'Lago Sul')} · 📦 ${p.total_pacotes} pacotes · Concluída às ${p.concluida_em ? p.concluida_em.substring(11, 16) : '--:--'}
            </div>
          </div>
        </div>
      `;
    });
    html += `</div>`;
  }

  container.innerHTML = html;

  // Configura Sortable exclusivamente quando não há filtro de busca ativo (evita corromper ordem global)
  if (_sortableInstance) {
    _sortableInstance.destroy();
    _sortableInstance = null;
  }
  const containerPendentes = document.getElementById('lista-paradas-pendentes');
  if (containerPendentes && window.Sortable && !termoBusca) {
    _sortableInstance = new Sortable(containerPendentes, {
      animation: 150,
      handle: '.parada-ordem',
      onEnd: async () => {
        const novosIdsPendentes = Array.from(containerPendentes.children)
          .map(el => parseInt(el.dataset.id))
          .filter(Boolean);
        const outrosIds = paradas.filter(p => p.status !== 'pendente' && p.status !== 'parcial').map(p => p.id);
        const ordemCompleta = [...outrosIds, ...novosIdsPendentes];
        await fetch('/api/reordenar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ordem: ordemCompleta })
        });
        buscarEstadoServidor();
      }
    });
  }
}

function focarNoMapa(paradaId) {
  const p = (_estadoApp.paradas || []).find(it => it.id === paradaId);
  if (p) {
    _paradaSelecionadaManual = p;
    document.getElementById('tab-nav-mapa').click();
    centralizarNoGps({ lat: p.lat, lon: p.lon });
  }
}

async function alternarComercio(paradaId, novoValor) {
  await fetch(`/api/parada/${paradaId}/comercio`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ is_comercio: novoValor })
  });
  buscarEstadoServidor();
}

// =========================================================================
// ENCERRAMENTO DA ROTA
// =========================================================================

function renderizarViewEncerramento() {
  const met = _estadoApp.metricas || {};
  const ent = document.getElementById('enc-pacotes-entregues');
  if (ent) ent.textContent = met.pacotes_entregues || 0;

  const ins = document.getElementById('enc-pacotes-insucessos');
  const qtdInsucesso = met.pacotes_insucesso !== undefined
    ? met.pacotes_insucesso
    : Math.max(0, (met.total_pacotes || 0) - (met.pacotes_entregues || 0) - (met.pacotes_pendentes || 0));
  if (ins) ins.textContent = qtdInsucesso;

  const aviso = document.getElementById('enc-aviso-pendentes');
  if (aviso) aviso.style.display = (met.pacotes_pendentes || 0) > 0 ? 'block' : 'none';
}

async function abrirEncerramento() {
  mostrarLoading('🏁 Finalizando Rota', 'Preparando resumo de encerramento...');
  try {
    const res = await fetch('/api/rota/encerramento', { method: 'POST' });
    if (res.ok) {
      const dados = await res.json();
      aplicarNovoEstado(dados);
    } else {
      esconderLoading();
    }
  } catch (e) {
    esconderLoading();
  }
}

// =========================================================================
// CONFIGURAÇÃO DOS BOTÕES E EVENTOS
// =========================================================================

// =========================================================================
// GERENCIADOR DE LOADING E FEEDBACK VISUAL
// =========================================================================

let _loadingTimer = null;

function mostrarLoading(titulo = 'Processando...', mensagem = 'Aguarde alguns instantes', comProgresso = true) {
  const overlay = document.getElementById('loading-overlay');
  const elTitulo = document.getElementById('loading-titulo');
  const elMsg = document.getElementById('loading-mensagem');
  const wrap = document.getElementById('loading-progress-wrap');
  const bar = document.getElementById('loading-progress-bar');
  const txtEtapa = document.getElementById('loading-etapa-texto');
  const txtPct = document.getElementById('loading-pct-texto');

  if (elTitulo) elTitulo.textContent = titulo;
  if (elMsg) elMsg.textContent = mensagem;
  if (overlay) overlay.style.display = 'flex';

  if (_loadingTimer) {
    clearInterval(_loadingTimer);
    _loadingTimer = null;
  }

  if (wrap && bar && txtEtapa && txtPct && comProgresso) {
    wrap.style.display = 'block';
    let pct = 12;
    const etapas = [
      { p: 15, e: '1/4 · Lendo planilha e agrupando paradas...' },
      { p: 42, e: '2/4 · Calculando distâncias nas ruas (malha viária)...' },
      { p: 75, e: '3/4 · Otimizando sequência por quadras e retorno à base...' },
      { p: 92, e: '4/4 · Traçando polilinha do mapa e finalizando...' }
    ];
    let idx = 0;
    bar.style.width = `${etapas[0].p}%`;
    txtEtapa.textContent = etapas[0].e;
    txtPct.textContent = `${etapas[0].p}%`;

    _loadingTimer = setInterval(() => {
      idx = Math.min(idx + 1, etapas.length - 1);
      pct = Math.min(96, etapas[idx].p + Math.floor(Math.random() * 4));
      bar.style.width = `${pct}%`;
      txtEtapa.textContent = etapas[idx].e;
      txtPct.textContent = `${pct}%`;
    }, 320);
  } else if (wrap) {
    wrap.style.display = 'none';
  }
}

function esconderLoading() {
  if (_loadingTimer) {
    clearInterval(_loadingTimer);
    _loadingTimer = null;
  }
  const bar = document.getElementById('loading-progress-bar');
  const txtPct = document.getElementById('loading-pct-texto');
  if (bar) bar.style.width = '100%';
  if (txtPct) txtPct.textContent = '100%';
  const overlay = document.getElementById('loading-overlay');
  if (overlay) overlay.style.display = 'none';
}

// =========================================================================
// NAVEGAÇÃO, BOTÃO VOLTAR E INTEGRAÇÃO ANDROID (HISTORY API)
// =========================================================================

let _ultimoToqueVoltar = 0;

function configurarNavegacaoHistorico() {
  if (window.history && window.history.replaceState) {
    window.history.replaceState({ screen: 'base' }, '');
  }

  document.getElementById('btn-header-voltar')?.addEventListener('click', () => {
    tratarVoltarUsuario(false);
  });

  window.addEventListener('popstate', (e) => {
    tratarVoltarUsuario(true);
  });
}

function atualizarBotaoVoltarHeader() {
  const btn = document.getElementById('btn-header-voltar');
  if (!btn) return;

  const viewAtiva = document.querySelector('.view.ativa')?.id;
  const subListaVisivel = document.getElementById('subview-lista')?.style.display === 'flex';
  const subInfosVisivel = document.getElementById('subview-infos')?.style.display === 'flex';

  if (
    viewAtiva === 'view-planilha' ||
    viewAtiva === 'view-preparacao' ||
    viewAtiva === 'view-encerramento' ||
    (viewAtiva === 'view-rota' && (subListaVisivel || subInfosVisivel))
  ) {
    btn.style.display = 'flex';
  } else {
    btn.style.display = 'none';
  }
}

function tratarVoltarUsuario(veioDoPopstate = false) {
  // 0. Modo de ajuste manual de pino ativo -> cancela o ajuste
  if (_ajustePinoEstado) {
    cancelarAjustePino();
    return;
  }

  // 1. Modal de Opções da Parada aberto -> fecha antes do modal de detalhes
  const modalCfg = document.getElementById('modal-config-parada');
  if (modalCfg && modalCfg.style.display === 'flex') {
    modalCfg.style.display = 'none';
    _paradaIdNoModalConfig = null;
    atualizarBotaoVoltarHeader();
    return;
  }

  // 2. Modal de Detalhes da Parada aberto -> fecha o modal
  const modalDet = document.getElementById('modal-detalhes-parada');
  if (modalDet && modalDet.style.display === 'flex') {
    modalDet.style.display = 'none';
    _paradaIdNoModalDetalhes = null;
    atualizarBotaoVoltarHeader();
    return;
  }

  // 2. Modal de Relatórios aberto -> fecha o modal
  const modalRel = document.getElementById('modal-relatorios');
  if (modalRel && modalRel.style.display === 'flex') {
    modalRel.style.display = 'none';
    atualizarBotaoVoltarHeader();
    return;
  }

  // 3. Modal de Menu aberto -> fecha o menu
  const modalMenu = document.getElementById('modal-menu');
  if (modalMenu && modalMenu.style.display === 'flex') {
    modalMenu.style.display = 'none';
    atualizarBotaoVoltarHeader();
    return;
  }

  // 4. Subview Lista ou Infos na Rota -> volta para o Mapa
  const subLista = document.getElementById('subview-lista');
  const subInfos = document.getElementById('subview-infos');
  if (subLista && subLista.style.display === 'flex') {
    ativarAba('mapa', false);
    return;
  }
  if (subInfos && subInfos.style.display === 'flex') {
    ativarAba('mapa', false);
    return;
  }

  // 5. Tela de Escolha de Planilha -> volta para Tela Inicial
  const viewPlanilha = document.getElementById('view-planilha');
  if (viewPlanilha && viewPlanilha.classList.contains('ativa')) {
    trocarView('view-inicio', false);
    return;
  }

  // 6. Tela de Encerramento -> volta para a Rota
  const viewEnc = document.getElementById('view-encerramento');
  if (viewEnc && viewEnc.classList.contains('ativa')) {
    trocarView('view-rota', false);
    return;
  }

  // 7. Tela de Preparação -> confirma cancelamento
  const viewPrep = document.getElementById('view-preparacao');
  if (viewPrep && viewPrep.classList.contains('ativa')) {
    if (confirm('Deseja cancelar a preparação desta rota e voltar à tela inicial?')) {
      mostrarLoading('Cancelando...', 'Retornando à tela inicial...');
      fetch('/api/rota/cancelar', { method: 'POST' })
        .then(res => res.json())
        .then(dados => aplicarNovoEstado(dados))
        .catch(() => esconderLoading());
    } else {
      if (veioDoPopstate && window.history && window.history.pushState) {
        window.history.pushState({ screen: 'view-preparacao' }, '');
      }
    }
    return;
  }

  // 8. Tela Inicial ou Mapa: Proteção contra saída acidental do app
  const agora = Date.now();
  if (agora - _ultimoToqueVoltar < 2000) {
    if (veioDoPopstate) {
      // Pressionou voltar 2x em menos de 2s -> permite fechar
      return;
    }
  }
  _ultimoToqueVoltar = agora;
  exibirToast('Pressione voltar novamente para sair do app');
  if (veioDoPopstate && window.history && window.history.pushState) {
    window.history.pushState({ screen: 'base' }, '');
  }
}

// Alternância das 3 Abas: Mapa vs Lista vs Infos
function ativarAba(aba, registrarHistorico = true) {
  if (aba !== 'mapa' && _ajustePinoEstado) {
    cancelarAjustePino();
  }
  document.getElementById('tab-nav-mapa')?.classList.toggle('ativo', aba === 'mapa');
  document.getElementById('tab-nav-lista')?.classList.toggle('ativo', aba === 'lista');
  document.getElementById('tab-nav-infos')?.classList.toggle('ativo', aba === 'infos');

  const subMapa = document.getElementById('subview-mapa');
  const subLista = document.getElementById('subview-lista');
  const subInfos = document.getElementById('subview-infos');

  if (subMapa) subMapa.style.display = aba === 'mapa' ? 'block' : 'none';
  if (subLista) subLista.style.display = aba === 'lista' ? 'flex' : 'none';
  if (subInfos) subInfos.style.display = aba === 'infos' ? 'flex' : 'none';

  if (aba === 'mapa') {
    if (typeof _mapaRota !== 'undefined' && _mapaRota) _mapaRota.invalidateSize();
  }
  if (aba === 'infos') {
    renderizarViewInfos();
  }

  if (registrarHistorico && aba !== 'mapa' && window.history && window.history.pushState) {
    window.history.pushState({ screen: 'rota_' + aba }, '');
  }

  atualizarBotaoVoltarHeader();
}

// Helper para reotimizar rota com feedback imediato
async function reotimizarRota(apenasPendentes = true) {
  mostrarLoading('🔄 Reotimizando', 'Recalculando menor trajeto viário...');
  try {
    const corpo = { apenas_pendentes: apenasPendentes };
    const posRef = _posicaoGpsAtual || (_estadoApp?.posicao_simulada || null);
    if (posRef && posRef.lat && posRef.lon) {
      corpo.origem = posRef;
    }
    const res = await fetch('/api/otimizar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(corpo)
    });
    if (res.ok) {
      const dados = await res.json();
      _paradaSelecionadaManual = null;
      aplicarNovoEstado(dados);
    } else {
      esconderLoading();
      alert('Erro ao reotimizar rota.');
    }
  } catch (err) {
    esconderLoading();
    alert('Erro de conexão ao reotimizar: ' + err);
  }
}

// Recalcula as paradas pendentes a partir da posição GPS atual (manual)
async function reotimizarDaPosicaoAtual() {
  mostrarLoading('🔄 Recalculando Rota', 'Obtendo posição do GPS e reorganizando paradas pendentes...');

  let coords = _posicaoGpsAtual || (_estadoApp?.posicao_simulada || null);

  // Busca GPS recente se disponível e não estiver em modo de teste
  if (!(_estadoApp && _estadoApp.rota && _estadoApp.rota.modo_teste) && navigator.geolocation) {
    try {
      const pos = await new Promise((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(resolve, reject, {
          enableHighAccuracy: true,
          timeout: 4000,
          maximumAge: 5000
        });
      });
      if (pos && pos.coords) {
        coords = { lat: pos.coords.latitude, lon: pos.coords.longitude };
        _posicaoGpsAtual = coords;
      }
    } catch (e) {
      console.warn('GPS não obtido a tempo ou permissão negada, usando última posição:', e);
    }
  }

  try {
    const corpo = { apenas_pendentes: true };
    if (coords && coords.lat && coords.lon) {
      corpo.origem = coords;
    }
    const res = await fetch('/api/otimizar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(corpo)
    });
    if (res.ok) {
      const dados = await res.json();
      _paradaSelecionadaManual = null;
      aplicarNovoEstado(dados);
      const novaProx = obterProximaParadaPendente();
      if (typeof atualizarMapa === 'function' && _estadoApp) {
        const pontoBase = _estadoApp.base || (_estadoApp.rota ? { lat: _estadoApp.rota.base_lat, lon: _estadoApp.rota.base_lon, nome: 'Base' } : null);
        atualizarMapa(_estadoApp.paradas, _estadoApp.trajeto, novaProx ? novaProx.id : null, coords || _posicaoGpsAtual, pontoBase, true);
      }
      if (novaProx) {
        const tagOrig = (coords && coords.lat) ? 'do GPS' : 'da última entrega';
        exibirToast(`✅ Rota recalculada ${tagOrig}! Próxima: #${novaProx.ordem} (${novaProx.quadra || novaProx.endereco.substring(0, 22)})`);
      } else {
        exibirToast('✅ Rota recalculada da sua localização atual!');
      }
    } else {
      esconderLoading();
      alert('Erro ao recalcular rota do GPS.');
    }
  } catch (err) {
    esconderLoading();
    alert('Erro de conexão ao recalcular rota: ' + err);
  }
}

// =========================================================================
// CONFIGURAÇÃO DOS BOTÕES E EVENTOS
// =========================================================================

function configurarEventosBotoes() {
  // Cronômetro Play / Pause (Header e Aba Infos)
  document.getElementById('btn-cronometro-toggle')?.addEventListener('click', alternarCronometro);
  document.getElementById('btn-cronometro-infos')?.addEventListener('click', alternarCronometro);

  // Barra de pesquisa em tempo real na aba Lista
  document.getElementById('input-busca-lista')?.addEventListener('input', () => {
    if (_estadoApp && _estadoApp.paradas) {
      renderizarListaParadas(_estadoApp.paradas);
    }
  });
  document.getElementById('btn-limpar-busca-lista')?.addEventListener('click', () => {
    const inp = document.getElementById('input-busca-lista');
    if (inp) {
      inp.value = '';
      inp.focus();
    }
    if (_estadoApp && _estadoApp.paradas) {
      renderizarListaParadas(_estadoApp.paradas);
    }
  });

  // Ajuste manual de pino no mapa
  document.getElementById('btn-cancelar-ajuste-pino')?.addEventListener('click', cancelarAjustePino);
  document.getElementById('btn-confirmar-ajuste-pino')?.addEventListener('click', confirmarAjustePino);

  // Botões de recálculo manual a partir do GPS atual
  document.getElementById('btn-recalcular-gps-mapa')?.addEventListener('click', () => {
    reotimizarDaPosicaoAtual();
  });
  document.getElementById('btn-recalcular-gps-lista')?.addEventListener('click', () => {
    reotimizarDaPosicaoAtual();
  });

  // Botão Retomar Rota Ativa na tela inicial
  document.getElementById('btn-retomar-rota-inicio')?.addEventListener('click', () => {
    window._navegouManualmenteParaInicio = false;
    if (_estadoApp && _estadoApp.fase === 'PREPARACAO') {
      trocarView('view-preparacao');
    } else {
      trocarView('view-rota');
    }
  });

  // Botão Começar Rota
  document.getElementById('btn-comecar')?.addEventListener('click', async () => {
    mostrarLoading('Buscando Planilhas', 'Verificando pasta de romaneios...');
    await carregarListaPlanilhas();
    esconderLoading();
    trocarView('view-planilha');
  });

  // Botão Voltar da Planilha
  document.getElementById('btn-voltar-inicio')?.addEventListener('click', () => {
    trocarView('view-inicio');
  });

  // Botão Modo de Teste com Loading Imediato
  document.getElementById('btn-modo-teste')?.addEventListener('click', async () => {
    mostrarLoading('🧪 Modo de Teste', 'Importando romaneio de teste e calculando rotas...');
    try {
      const res = await fetch('/api/teste/iniciar', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ fator: 10.0 })
      });
      if (res.ok) {
        const dados = await res.json();
        window._navegouManualmenteParaInicio = false;
        trocarView('view-rota');
        aplicarNovoEstado(dados);
      } else {
        esconderLoading();
        alert('Erro ao iniciar modo de teste.');
      }
    } catch (err) {
      esconderLoading();
      alert('Erro de conexão: ' + err);
    }
  });

  // Botão Sair do Modo de Teste
  document.getElementById('btn-sair-teste')?.addEventListener('click', async () => {
    mostrarLoading('Saindo do Teste...', 'Restaurando banco de dados...');
    try {
      const res = await fetch('/api/teste/sair', { method: 'POST' });
      if (res.ok) {
        const dados = await res.json();
        window._navegouManualmenteParaInicio = true;
        trocarView('view-inicio');
        aplicarNovoEstado(dados);
      } else {
        esconderLoading();
      }
    } catch (e) {
      esconderLoading();
    }
  });

  // Botão Dar Largada
  document.getElementById('btn-dar-largada')?.addEventListener('click', async () => {
    mostrarLoading('🏁 Iniciando Rota', 'Configurando trajeto e GPS...');
    try {
      const res = await fetch('/api/rota/largada', { method: 'POST' });
      if (res.ok) {
        const dados = await res.json();
        window._navegouManualmenteParaInicio = false;
        trocarView('view-rota');
        aplicarNovoEstado(dados);
      } else {
        esconderLoading();
      }
    } catch (e) {
      esconderLoading();
    }
  });

  // Toggle Priorizar Comércios na Preparação
  document.getElementById('chk-priorizar-comercios-prep')?.addEventListener('change', async (e) => {
    const checked = e.target.checked;
    mostrarLoading('🔄 Recalculando', `Ajustando priorização de comércios (${checked ? 'Ativado' : 'Desativado'})...`);
    try {
      const res = await fetch('/api/rota/priorizar-comercios', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ priorizar_comercios: checked, reotimizar: true })
      });
      if (res.ok) {
        const dados = await res.json();
        aplicarNovoEstado(dados);
      } else {
        esconderLoading();
      }
    } catch (err) {
      esconderLoading();
    }
  });

  // Botão Cancelar Preparação
  document.getElementById('btn-cancelar-preparacao')?.addEventListener('click', async () => {
    if (confirm('Deseja cancelar esta rota?')) {
      mostrarLoading('Cancelando...', 'Retornando à tela inicial...');
      try {
        const res = await fetch('/api/rota/cancelar', { method: 'POST' });
        if (res.ok) {
          const dados = await res.json();
          aplicarNovoEstado(dados);
        } else {
          esconderLoading();
        }
      } catch (e) {
        esconderLoading();
      }
    }
  });

  // Botão Recalcular Ordem na Preparação
  document.getElementById('btn-reotimizar-prep')?.addEventListener('click', () => {
    reotimizarRota(false);
  });

  // Alternância das 3 Abas
  document.getElementById('tab-nav-mapa')?.addEventListener('click', () => ativarAba('mapa'));
  document.getElementById('tab-nav-lista')?.addEventListener('click', () => ativarAba('lista'));
  document.getElementById('tab-nav-infos')?.addEventListener('click', () => ativarAba('infos'));

  // Toggle Modo Claro / Escuro
  document.getElementById('btn-theme-toggle')?.addEventListener('click', alternarTema);
  document.getElementById('menu-btn-tema')?.addEventListener('click', () => {
    document.getElementById('modal-menu').style.display = 'none';
    alternarTema();
  });

  // Opção no Menu: Ir para Menu Inicial
  document.getElementById('menu-btn-inicio')?.addEventListener('click', () => {
    document.getElementById('modal-menu').style.display = 'none';
    window._navegouManualmenteParaInicio = true;
    trocarView('view-inicio');
  });

  // Opção no Menu: Alternar Priorização de Comércios
  document.getElementById('menu-btn-toggle-comercio')?.addEventListener('click', async () => {
    document.getElementById('modal-menu').style.display = 'none';
    const valorAtual = _estadoApp?.rota?.priorizar_comercios !== 0;
    const novoValor = !valorAtual;
    mostrarLoading('🔄 Atualizando Rota', `Ajustando priorização de comércios (${novoValor ? 'Ativado' : 'Desativado'})...`);
    try {
      const res = await fetch('/api/rota/priorizar-comercios', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ priorizar_comercios: novoValor, reotimizar: true })
      });
      if (res.ok) {
        const dados = await res.json();
        aplicarNovoEstado(dados);
      } else {
        esconderLoading();
      }
    } catch (e) {
      esconderLoading();
    }
  });

  // Modal de Relatórios
  document.getElementById('btn-ver-relatorios')?.addEventListener('click', abrirModalRelatorios);
  document.getElementById('menu-btn-relatorios')?.addEventListener('click', () => {
    document.getElementById('modal-menu').style.display = 'none';
    abrirModalRelatorios();
  });
  document.getElementById('btn-fechar-relatorios')?.addEventListener('click', () => {
    document.getElementById('modal-relatorios').style.display = 'none';
    atualizarBotaoVoltarHeader();
  });

  // Modal Detalhes Parada Fechar e Opções
  document.getElementById('btn-fechar-detalhes')?.addEventListener('click', () => {
    document.getElementById('modal-detalhes-parada').style.display = 'none';
    _paradaIdNoModalDetalhes = null;
    atualizarBotaoVoltarHeader();
  });
  document.getElementById('btn-config-parada')?.addEventListener('click', () => {
    if (_paradaIdNoModalDetalhes) {
      abrirModalConfigParada(_paradaIdNoModalDetalhes);
    }
  });
  document.getElementById('btn-fechar-config-parada')?.addEventListener('click', () => {
    document.getElementById('modal-config-parada').style.display = 'none';
    _paradaIdNoModalConfig = null;
    atualizarBotaoVoltarHeader();
  });

  // Fechar modais tocando no backdrop (fora do conteúdo)
  ['modal-detalhes-parada', 'modal-config-parada', 'modal-menu', 'modal-relatorios'].forEach(id => {
    const modal = document.getElementById(id);
    if (!modal) return;
    modal.addEventListener('click', (e) => {
      if (e.target === modal) {
        modal.style.display = 'none';
        if (id === 'modal-detalhes-parada') {
          _paradaIdNoModalDetalhes = null;
        } else if (id === 'modal-config-parada') {
          _paradaIdNoModalConfig = null;
        }
        atualizarBotaoVoltarHeader();
      }
    });
  });

  // Eventos do Modal de Opções da Parada (#modal-config-parada)
  document.getElementById('cfg-parada-comercio')?.addEventListener('change', async (e) => {
    if (!_paradaIdNoModalConfig) return;
    const checked = e.target.checked;
    try {
      const res = await fetch(`/api/parada/${_paradaIdNoModalConfig}/comercio`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ is_comercio: checked })
      });
      if (res.ok) {
        const dados = await res.json();
        aplicarNovoEstado(dados);
        exibirToast(checked ? '🏪 Marcada como Comércio!' : '🏠 Marcada como Residência!');
      } else {
        e.target.checked = !checked;
        const errData = await res.json().catch(() => null);
        exibirToast(errData?.erro || 'Erro ao atualizar tipo da parada.');
      }
    } catch (err) {
      e.target.checked = !checked;
      exibirToast('Erro de conexão ao atualizar parada.');
    }
  });

  document.getElementById('cfg-btn-fim-quadra')?.addEventListener('click', () => {
    jogarParadaParaFinal(_paradaIdNoModalConfig, 'quadra');
  });
  document.getElementById('cfg-btn-fim-rota')?.addEventListener('click', () => {
    jogarParadaParaFinal(_paradaIdNoModalConfig, 'rota');
  });

  document.getElementById('cfg-select-destino-parada')?.addEventListener('change', (e) => {
    const inp = document.getElementById('cfg-input-destino-ordem');
    if (inp) inp.value = e.target.value || '';
  });
  document.getElementById('cfg-input-destino-ordem')?.addEventListener('input', (e) => {
    const sel = document.getElementById('cfg-select-destino-parada');
    if (!sel) return;
    const val = String(e.target.value || '').trim();
    const existe = Array.from(sel.options).some(opt => opt.value === val);
    sel.value = existe ? val : '';
  });

  document.getElementById('cfg-btn-mover-pacote')?.addEventListener('click', async () => {
    const spxTn = document.getElementById('cfg-select-pacote-mover')?.value;
    const ordemStr = String(document.getElementById('cfg-input-destino-ordem')?.value || '').trim();
    const ordem = Number(ordemStr);
    if (!spxTn) {
      exibirToast('Selecione um pacote para mover.');
      return;
    }
    if (!ordemStr || !Number.isInteger(ordem) || ordem < 1) {
      exibirToast('Informe o nº da parada de destino (#).');
      return;
    }
    await moverPacoteParaParada(spxTn, { destino_parada_ordem: ordem });
  });

  document.getElementById('cfg-btn-separar-nova')?.addEventListener('click', async () => {
    const spxTn = document.getElementById('cfg-select-pacote-mover')?.value;
    if (!spxTn) {
      exibirToast('Selecione um pacote para separar.');
      return;
    }
    await moverPacoteParaParada(spxTn, { criar_nova_parada: true });
  });

  // Ações da Aba Infos
  document.getElementById('btn-reotimizar-infos')?.addEventListener('click', () => {
    reotimizarRota(true);
  });
  document.getElementById('btn-finalizar-infos')?.addEventListener('click', () => {
    abrirEncerramento();
  });

  // Botão Centralizar GPS
  document.getElementById('btn-gps-center')?.addEventListener('click', () => {
    const pos = _posicaoGpsAtual || (_estadoApp?.posicao_simulada || null);
    if (pos) centralizarNoGps(pos);
  });

  // Botão Desfazer Toast
  document.getElementById('btn-toast-desfazer')?.addEventListener('click', async () => {
    esconderToast();
    const res = await fetch('/api/desfazer', { method: 'POST' });
    if (res.ok) {
      const dados = await res.json();
      aplicarNovoEstado(dados);
    } else {
      buscarEstadoServidor();
    }
  });

  // Botão Finalizar e Arquivar
  document.getElementById('btn-confirmar-finalizar')?.addEventListener('click', async () => {
    mostrarLoading('📊 Finalizando Rota', 'Gerando relatórios e consolidando métricas...');
    try {
      const res = await fetch('/api/rota/finalizar', { method: 'POST' });
      if (res.ok) {
        const dados = await res.json();
        aplicarNovoEstado(dados);
        alert('Rota concluída com sucesso! Relatório gerado.');
      } else {
        esconderLoading();
      }
    } catch (e) {
      esconderLoading();
    }
  });

  // Botão Voltar da Finalização
  document.getElementById('btn-voltar-da-finalizacao')?.addEventListener('click', async () => {
    mostrarLoading('Voltando à Rota...', 'Carregando mapa...');
    try {
      const res = await fetch('/api/rota/voltar', { method: 'POST' });
      if (res.ok) {
        const dados = await res.json();
        aplicarNovoEstado(dados);
      } else {
        esconderLoading();
      }
    } catch (e) {
      esconderLoading();
    }
  });

  // Upload manual de planilha
  document.getElementById('input-upload-planilha')?.addEventListener('change', async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    mostrarLoading('📁 Enviando Planilha', 'Processando arquivo e calculando rotas...');
    try {
      const form = new FormData();
      form.append('arquivo', file);
      const regiaoSel = document.getElementById('select-regiao')?.value || 'lago-sul';
      form.append('regiao', regiaoSel);
      if (_posicaoGpsAtual) {
        form.append('origem_lat', _posicaoGpsAtual.lat);
        form.append('origem_lon', _posicaoGpsAtual.lon);
      }
      const res = await fetch('/api/importar', { method: 'POST', body: form });
      if (res.ok) {
        const dados = await res.json();
        window._navegouManualmenteParaInicio = false;
        trocarView('view-preparacao');
        aplicarNovoEstado(dados);
      } else {
        esconderLoading();
        const errData = await res.json().catch(() => null);
        alert(errData?.erro || 'Erro ao importar planilha.');
      }
    } catch (err) {
      esconderLoading();
      alert('Erro ao enviar planilha: ' + err);
    } finally {
      e.target.value = '';
    }
  });

  // Menu Modal
  document.getElementById('btn-menu')?.addEventListener('click', () => {
    document.getElementById('modal-menu').style.display = 'flex';
    if (window.history && window.history.pushState) {
      window.history.pushState({ modal: 'menu' }, '');
    }
  });
  document.getElementById('btn-fechar-menu')?.addEventListener('click', () => {
    document.getElementById('modal-menu').style.display = 'none';
    atualizarBotaoVoltarHeader();
  });
  document.getElementById('menu-btn-reotimizar')?.addEventListener('click', () => {
    document.getElementById('modal-menu').style.display = 'none';
    reotimizarRota(true);
  });
  document.getElementById('menu-btn-finalizar')?.addEventListener('click', () => {
    document.getElementById('modal-menu').style.display = 'none';
    abrirEncerramento();
  });
}

async function carregarListaPlanilhas() {
  const lista = document.getElementById('lista-planilhas');
  if (!lista) return;

  lista.innerHTML = '<div style="color: var(--text-muted); text-align: center;">Buscando planilhas...</div>';

  try {
    const res = await fetch('/api/romaneio');
    const planilhas = await res.json();

    if (!planilhas || planilhas.length === 0) {
      lista.innerHTML = '<div style="color: var(--text-muted); text-align: center;">Nenhuma planilha encontrada. Envie uma abaixo.</div>';
      return;
    }

    let html = '';
    planilhas.forEach((p, idx) => {
      html += `
        <div class="planilha-item" data-idx="${idx}">
          <div>
            <div style="font-weight: 700; font-size: 15px;">${escapeHtml(p.nome_arquivo)}</div>
            <div style="font-size: 12px; color: var(--text-muted); margin-top: 4px;">
              Data: ${escapeHtml(p.data_rota || 'Não identificada')} · 📦 ${escapeHtml(Number.isFinite(Number(p.total_pacotes)) ? Number(p.total_pacotes) : 0)} pacotes
            </div>
          </div>
          <button class="btn-start" style="padding: 8px 16px; min-height: 40px; font-size: 14px;">
            Usar
          </button>
        </div>
      `;
    });
    lista.innerHTML = html;
    lista.querySelectorAll('.planilha-item').forEach(el => {
      el.addEventListener('click', () => {
        const item = planilhas[parseInt(el.dataset.idx, 10)];
        if (item && item.caminho) {
          selecionarPlanilha(item.caminho);
        }
      });
    });
  } catch (e) {
    lista.innerHTML = '<div style="color: var(--color-perigo); text-align: center;">Erro ao carregar planilhas.</div>';
  }
}

window.selecionarPlanilha = async function(caminho) {
  mostrarLoading('📦 Otimizando Rota', 'Processando paradas e calculando menor distância viária...');
  try {
    const regiaoSel = document.getElementById('select-regiao')?.value || 'lago-sul';
    const corpo = { caminho: caminho, regiao: regiaoSel };
    if (_posicaoGpsAtual) {
      corpo.origem = _posicaoGpsAtual;
    }
    const res = await fetch('/api/romaneio/importar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(corpo)
    });
    if (res.ok) {
      const dados = await res.json();
      window._navegouManualmenteParaInicio = false;
      trocarView('view-preparacao');
      aplicarNovoEstado(dados);
    } else {
      esconderLoading();
      const errData = await res.json().catch(() => null);
      alert(errData?.erro || 'Erro ao importar planilha.');
    }
  } catch (e) {
    esconderLoading();
    alert('Erro ao importar planilha: ' + e);
  }
};

let _toastTimeout = null;
function exibirToast(msg) {
  const t = document.getElementById('toast');
  const m = document.getElementById('toast-mensagem');
  if (t && m) {
    m.textContent = msg;
    t.style.display = 'flex';
    clearTimeout(_toastTimeout);
    _toastTimeout = setTimeout(esconderToast, 6000);
  }
}

function esconderToast() {
  const t = document.getElementById('toast');
  if (t) t.style.display = 'none';
}

// =========================================================================
// GERENCIAMENTO DE TEMA CLARO / ESCURO
// =========================================================================

function inicializarTema() {
  const temaSalvo = localStorage.getItem('rotas_shopee_theme') || 'dark';
  aplicarTema(temaSalvo);
}

function aplicarTema(tema) {
  const btn = document.getElementById('btn-theme-toggle');
  if (tema === 'light') {
    document.documentElement.setAttribute('data-theme', 'light');
    if (btn) btn.textContent = '☀️';
    localStorage.setItem('rotas_shopee_theme', 'light');
  } else {
    document.documentElement.removeAttribute('data-theme');
    if (btn) btn.textContent = '🌙';
    localStorage.setItem('rotas_shopee_theme', 'dark');
  }
}

function alternarTema() {
  const atual = document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
  aplicarTema(atual === 'light' ? 'dark' : 'light');
}

// =========================================================================
// RENDERIZAÇÃO DA ABA INFOS (COMPARATIVO SHOPEE VS OTIMIZADA)
// =========================================================================

function renderizarViewInfos() {
  if (!_estadoApp) return;

  const met = _estadoApp.metricas || {};
  const prev = _estadoApp.previsao || {};
  const paradas = _estadoApp.paradas || [];
  const rota = _estadoApp.rota || {};

  // 1. Comparativo de Distâncias
  const distShopee = met.distancia_shopee_km !== undefined ? met.distancia_shopee_km : null;
  const distOpt = met.distancia_km !== undefined ? met.distancia_km : null;

  const elDistShopee = document.getElementById('info-dist-shopee');
  if (elDistShopee) elDistShopee.textContent = distShopee !== null ? `${distShopee} km` : '-- km';

  const elDistOpt = document.getElementById('info-dist-otimizada');
  if (elDistOpt) elDistOpt.textContent = distOpt !== null ? `${distOpt} km` : '-- km';

  // 2. Destaque de Economia (verde e card apenas se a rota otimizada for menor)
  const itemOpt = document.querySelector('.comparativo-item.otimizada');
  const badgeEco = document.getElementById('info-badge-economia');
  const txtEco = document.getElementById('info-texto-economia');

  const diffKm = met.economia_km;
  const diffPct = met.economia_pct;

  if (diffKm !== undefined && diffKm > 0) {
    if (itemOpt) itemOpt.classList.add('economizou');
    if (badgeEco && txtEco) {
      badgeEco.style.display = 'flex';
      badgeEco.className = 'badge-economia';
      txtEco.innerHTML = `🎉 <b>Economia de ${diffKm} km (${diffPct}%)</b>`;
    }
  } else {
    // Se rota otimizada for maior ou igual: texto branco/neutro e sem card embaixo
    if (itemOpt) itemOpt.classList.remove('economizou');
    if (badgeEco) {
      badgeEco.style.display = 'none';
    }
  }

  // 3. Progresso e Ritmo
  const elProgParadas = document.getElementById('info-progresso-paradas');
  if (elProgParadas) elProgParadas.textContent = `${met.paradas_concluidas || 0}/${met.total_paradas || 0}`;

  const elProgPacotes = document.getElementById('info-progresso-pacotes');
  if (elProgPacotes) elProgPacotes.textContent = `${met.pacotes_entregues || 0}/${met.total_pacotes || 0}`;

  const elRitmo = document.getElementById('info-ritmo-hora');
  const elEta = document.getElementById('info-previsao-eta');

  if (prev.disponivel === false || !prev.eta_horario) {
    if (elRitmo) elRitmo.textContent = '--';
    if (elEta) elEta.textContent = prev.mensagem || 'Calculando ritmo (0/4)';
  } else {
    if (elRitmo) elRitmo.textContent = `${prev.ritmo_pacotes_hora || prev.ritmo_paradas_hora || 0}/h`;
    if (elEta) elEta.textContent = prev.eta_horario || '--:--';
  }

  // 4. Detalhes da Carga
  const totalCom = paradas.filter(p => p.is_comercio).length;
  const totalCasas = paradas.length - totalCom;

  const elTotalCom = document.getElementById('info-total-comercios');
  if (elTotalCom) elTotalCom.textContent = totalCom;

  const elTotalCasas = document.getElementById('info-total-casas');
  if (elTotalCasas) elTotalCasas.textContent = totalCasas;

  const elInicio = document.getElementById('info-inicio-em');
  if (elInicio) {
    const inicioIso = rota.cronometro_inicio_em || rota.inicio_em || rota.importado_em || '';
    elInicio.textContent = inicioIso ? inicioIso.substring(11, 16) : '--:--';
  }

  const elTempoAtivo = document.getElementById('info-tempo-ativo');
  const btnCronoInfos = document.getElementById('btn-cronometro-infos');
  const cronoAtivo = Boolean(prev.cronometro_ativo);
  const cronoIniciado = prev.cronometro_iniciado !== false;
  if (elTempoAtivo) {
    if (!cronoIniciado) {
      elTempoAtivo.textContent = 'Aguardando ▶ Iniciar';
    } else {
      const ativoM = prev.tempo_decorrido_min || 0;
      const pausaM = prev.tempo_pausa_min || 0;
      const statusTxt = cronoAtivo ? 'em execução' : 'pausado';
      elTempoAtivo.textContent = `${ativoM} min (${statusTxt}${pausaM > 0 ? ', ' + pausaM + ' min pausa' : ''})`;
    }
  }
  if (btnCronoInfos) {
    if (cronoAtivo) {
      btnCronoInfos.textContent = '⏸ Pausar Cronômetro de Entregas';
    } else if (cronoIniciado) {
      btnCronoInfos.textContent = '▶ Retomar Cronômetro de Entregas';
    } else {
      btnCronoInfos.textContent = '▶ Iniciar Cronômetro de Entregas';
    }
  }

  const elAtId = document.getElementById('info-at-id');
  if (elAtId) elAtId.textContent = rota.at_id || '--';

  const elRegiao = document.getElementById('infos-tag-regiao');
  if (elRegiao) elRegiao.textContent = (rota.regiao || 'lago-sul').toUpperCase();
}

// =========================================================================
// MODAL DE DETALHES DA PARADA (CLIQUE NA LISTA)
// =========================================================================

let _paradaIdNoModalDetalhes = null;
let _paradaIdNoModalConfig = null;

function abrirModalDetalhesParada(paradaId, empilharHistorico = true) {
  if (!_estadoApp || !_estadoApp.paradas) return;
  const p = _estadoApp.paradas.find(it => it.id === paradaId);
  if (!p) return;
  _paradaIdNoModalDetalhes = paradaId;

  const modal = document.getElementById('modal-detalhes-parada');
  if (!modal) return;
  const jaEstavaAberto = modal.style.display === 'flex';

  const ord = document.getElementById('det-modal-ordem');
  if (ord) ord.textContent = `Parada #${p.ordem}`;

  const stopShopeeParada = (p.stop_shopee && p.stop_shopee !== '-' && p.stop_shopee !== 'None') ? p.stop_shopee : '-';
  const seq = document.getElementById('det-modal-shopee-seq');
  if (seq) seq.textContent = `Parada Shopee: ${stopShopeeParada}`;

  const tipoTag = document.getElementById('det-modal-tipo-tag');
  if (tipoTag) {
    tipoTag.className = p.is_comercio ? 'badge-comercio' : 'badge-casa';
    tipoTag.textContent = p.is_comercio ? '🏪 Comércio' : '🏠 Residência';
  }

  const end = document.getElementById('det-modal-endereco');
  if (end) end.textContent = p.endereco;

  const bcep = document.getElementById('det-modal-bairro-cep');
  const primeiroCep = p.pacotes && p.pacotes[0] ? p.pacotes[0].cep : '';
  if (bcep) bcep.textContent = `${p.quadra || 'Lago Sul'} ${primeiroCep ? '· CEP: ' + primeiroCep : ''} · Previsão: ${p.horario_previsto || '--:--'}`;

  const alertaBox = document.getElementById('det-modal-alerta-susp');
  const alertaTxt = document.getElementById('det-modal-alerta-texto');
  if (alertaBox && alertaTxt) {
    if (p.suspeito) {
      alertaBox.style.display = 'block';
      alertaTxt.textContent = p.alerta_inconsistencia || 'Coordenada informada difere do endereço real.';
    } else {
      alertaBox.style.display = 'none';
    }
  }

  const qtdPcts = document.getElementById('det-modal-qtd-pacotes');
  if (qtdPcts) qtdPcts.textContent = (p.pacotes || []).length;

  const containerPcts = document.getElementById('det-modal-lista-pacotes');
  if (containerPcts) {
    let pctsHtml = '';
    (p.pacotes || []).forEach(pct => {
      const stColor = pct.status === 'entregue' ? 'var(--color-sucesso)' : (pct.status === 'insucesso' ? 'var(--color-perigo)' : 'var(--text-muted)');
      const stTexto = pct.status === 'entregue' ? '✅ Entregue' : (pct.status === 'insucesso' ? `❌ Insucesso (${escapeHtml(pct.motivo_insucesso || '')})` : '⏳ Pendente');
      const stopPct = (pct.stop_shopee && pct.stop_shopee !== '-' && pct.stop_shopee !== 'None') ? pct.stop_shopee : stopShopeeParada;

      pctsHtml += `
        <div class="pacote-card-detalhe">
          <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap;">
            <button class="btn-copiar-spx" data-acao="copiar" data-spx="${escapeHtml(pct.spx_tn)}" title="Clique para copiar">
              📋 ${escapeHtml(pct.spx_tn)}
            </button>
            <span class="badge-shopee-seq">Parada Shopee: ${escapeHtml(stopPct)}</span>
            <span style="font-size: 11px; font-weight: 700; color: ${stColor};">${stTexto}</span>
          </div>

          <div style="font-size: 12px; color: var(--text-muted);">
            <b>Destinatário:</b> <span style="color: var(--text-faint);">Não informado na planilha Shopee</span>
          </div>

          <div style="font-size: 12px; color: var(--text-muted);">
            <b>Endereço no pacote:</b> ${escapeHtml(pct.endereco_original || p.endereco)}
          </div>

          <div style="display: flex; gap: 6px; margin-top: 4px; flex-wrap: wrap;">
            ${pct.status !== 'entregue' ? `
              <button class="btn-entregue" style="padding: 6px 10px; font-size: 12px; min-height: 32px; flex: 1;" data-acao="status" data-status="entregue" data-spx="${escapeHtml(pct.spx_tn)}">
                ✓ Entregue
              </button>
            ` : ''}
            ${pct.status !== 'insucesso' ? `
              <button class="btn-secondary" style="padding: 6px 10px; font-size: 12px; min-height: 32px; color: var(--color-perigo); border-color: var(--color-perigo); flex: 1;" data-acao="insucesso" data-spx="${escapeHtml(pct.spx_tn)}">
                ❌ Insucesso
              </button>
            ` : ''}
            ${pct.status !== 'pendente' ? `
              <button class="btn-secondary" style="padding: 6px 10px; font-size: 12px; min-height: 32px; color: var(--accent-shopee); border-color: var(--accent-shopee); flex: 1;" data-acao="status" data-status="pendente" data-spx="${escapeHtml(pct.spx_tn)}">
                ↺ Reativar
              </button>
            ` : ''}
            <button class="btn-secondary btn-mover-pacote-card" data-acao="mover" data-spx="${escapeHtml(pct.spx_tn)}" title="Mover pacote para outra parada">
              📦 Mover
            </button>
          </div>
        </div>
      `;
    });
    containerPcts.innerHTML = pctsHtml || '<div style="color: var(--text-muted); font-size: 12px;">Nenhum pacote vinculado.</div>';
    containerPcts.querySelectorAll('button[data-acao]').forEach(btn => {
      btn.addEventListener('click', () => {
        const spx = btn.dataset.spx;
        const acao = btn.dataset.acao;
        if (acao === 'copiar') {
          copiarTexto(spx);
        } else if (acao === 'insucesso') {
          marcarInsucessoPacote(spx);
        } else if (acao === 'status') {
          marcarPacoteIndividual(spx, btn.dataset.status);
        } else if (acao === 'mover') {
          abrirModalConfigParada(p.id, spx);
        }
      });
    });
  }

  const btnWaze = document.getElementById('det-btn-waze');
  if (btnWaze) btnWaze.onclick = () => abrirWaze(p.lat, p.lon);

  const btnMapa = document.getElementById('det-btn-ver-mapa');
  if (btnMapa) btnMapa.onclick = () => {
    modal.style.display = 'none';
    _paradaIdNoModalDetalhes = null;
    focarNoMapa(p.id);
  };

  const btnMoverPino = document.getElementById('det-btn-mover-pino');
  if (btnMoverPino) btnMoverPino.onclick = () => {
    modal.style.display = 'none';
    _paradaIdNoModalDetalhes = null;
    iniciarAjustePino(p);
  };

  const btnConcluirTudo = document.getElementById('det-btn-concluir-tudo');
  if (btnConcluirTudo) btnConcluirTudo.onclick = async () => {
    modal.style.display = 'none';
    _paradaIdNoModalDetalhes = null;
    await marcarParadaEntregue(p.id);
  };

  modal.style.display = 'flex';
  if (empilharHistorico && !jaEstavaAberto && window.history && window.history.pushState) {
    window.history.pushState({ modal: 'detalhes' }, '');
  }
}

function copiarTexto(texto) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(texto).then(() => {
      exibirToast(`Código ${texto} copiado!`);
    }).catch(() => {
      prompt('Copie o código de rastreio:', texto);
    });
  } else {
    prompt('Copie o código de rastreio:', texto);
  }
}

async function marcarPacoteIndividual(spxTn, status, motivo = null) {
  try {
    const paradaAbertaId = _paradaIdNoModalDetalhes;
    const res = await fetch(`/api/pacote/${encodeURIComponent(spxTn)}/status`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: status, motivo: motivo })
    });
    if (res.ok) {
      const dados = await res.json();
      aplicarNovoEstado(dados);
      const pAtualizada = (_estadoApp?.paradas || []).find(it => it.id === paradaAbertaId);
      const modal = document.getElementById('modal-detalhes-parada');
      if (pAtualizada && (pAtualizada.status === 'parcial' || pAtualizada.status === 'pendente')) {
        abrirModalDetalhesParada(paradaAbertaId, false);
        if (status === 'pendente') {
          exibirToast('Pacote reativado para pendente!');
        } else {
          const faltam = (pAtualizada.pacotes || []).filter(pct => pct.status === 'pendente').length;
          exibirToast(`Pacote atualizado! Faltam ${faltam} pacote(s) nesta parada.`);
        }
      } else {
        if (modal) modal.style.display = 'none';
        _paradaIdNoModalDetalhes = null;
        exibirToast(`Parada concluída! Todos os pacotes foram baixados.`);
      }
    }
  } catch (e) {
    console.error('Erro ao atualizar pacote:', e);
  }
}

function abrirModalConfigParada(paradaId, spxPreSelecionado = null, empilharHistorico = true) {
  if (!_estadoApp || !_estadoApp.paradas) return;
  const p = _estadoApp.paradas.find(it => it.id === paradaId);
  if (!p) return;
  _paradaIdNoModalConfig = paradaId;

  const modal = document.getElementById('modal-config-parada');
  if (!modal) return;
  const jaEstavaAberto = modal.style.display === 'flex';

  const titulo = document.getElementById('cfg-modal-titulo');
  if (titulo) titulo.textContent = `⚙️ Opções da Parada #${p.ordem}`;

  const chkComercio = document.getElementById('cfg-parada-comercio');
  if (chkComercio) chkComercio.checked = Boolean(p.is_comercio);

  const btnFimQuadra = document.getElementById('cfg-btn-fim-quadra');
  if (btnFimQuadra) {
    const nomeQuadra = p.quadra || 'atual';
    btnFimQuadra.textContent = `⏭️ Jogar pro fim da quadra (${nomeQuadra})`;
  }

  const selPacote = document.getElementById('cfg-select-pacote-mover');
  const pacotes = p.pacotes || [];
  if (selPacote) {
    selPacote.innerHTML = pacotes.map(pct => {
      const endResumo = (pct.endereco_original || p.endereco || '').slice(0, 40);
      return `<option value="${escapeHtml(pct.spx_tn)}">${escapeHtml(pct.spx_tn)} — ${escapeHtml(endResumo)}</option>`;
    }).join('');
    if (spxPreSelecionado && pacotes.some(pct => pct.spx_tn === spxPreSelecionado)) {
      selPacote.value = spxPreSelecionado;
    }
  }

  const selDestino = document.getElementById('cfg-select-destino-parada');
  const inpDestino = document.getElementById('cfg-input-destino-ordem');
  if (inpDestino) inpDestino.value = '';
  if (selDestino) {
    const outrasParadas = (_estadoApp.paradas || []).filter(
      it => it.id !== p.id && (it.status === 'pendente' || it.status === 'parcial')
    );
    let optsHtml = '<option value="">Selecione uma parada...</option>';
    optsHtml += outrasParadas.map(it => {
      const endResumo = (it.endereco || '').slice(0, 38);
      return `<option value="${it.ordem}">#${it.ordem} — ${escapeHtml(endResumo)}</option>`;
    }).join('');
    selDestino.innerHTML = optsHtml;
  }

  const btnSeparar = document.getElementById('cfg-btn-separar-nova');
  if (btnSeparar) {
    btnSeparar.disabled = pacotes.length < 2;
  }

  const btnMover = document.getElementById('cfg-btn-mover-pacote');
  if (btnMover) {
    btnMover.disabled = pacotes.length === 0;
  }

  modal.style.display = 'flex';
  if (empilharHistorico && !jaEstavaAberto && window.history && window.history.pushState) {
    window.history.pushState({ modal: 'config_parada' }, '');
  }
}

let _acaoConfigParadaEmAndamento = false;

async function jogarParadaParaFinal(paradaId, escopo = 'rota') {
  if (!paradaId || _acaoConfigParadaEmAndamento) return;
  _acaoConfigParadaEmAndamento = true;
  try {
    const res = await fetch(`/api/parada/${paradaId}/jogar-final`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ escopo })
    });
    if (res.ok) {
      const dados = await res.json();
      const modalCfg = document.getElementById('modal-config-parada');
      const modalDet = document.getElementById('modal-detalhes-parada');
      if (modalCfg) modalCfg.style.display = 'none';
      if (modalDet) modalDet.style.display = 'none';
      _paradaIdNoModalConfig = null;
      _paradaIdNoModalDetalhes = null;
      _paradaSelecionadaManual = null;
      aplicarNovoEstado(dados);
      atualizarBotaoVoltarHeader();
      exibirToast(escopo === 'quadra' ? '⏭️ Parada jogada pro fim da quadra!' : '⏬ Parada jogada pro fim da rota!');
    } else {
      const errData = await res.json().catch(() => null);
      exibirToast(errData?.erro || 'Não foi possível mover a parada.');
    }
  } catch (e) {
    exibirToast('Erro de conexão ao adiar parada.');
  } finally {
    _acaoConfigParadaEmAndamento = false;
  }
}

async function moverPacoteParaParada(spxTn, payload) {
  if (!spxTn || _acaoConfigParadaEmAndamento) return;
  _acaoConfigParadaEmAndamento = true;
  const paradaOrigemId = _paradaIdNoModalConfig || _paradaIdNoModalDetalhes;
  try {
    const res = await fetch(`/api/pacote/${encodeURIComponent(spxTn)}/mover`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (res.ok) {
      const dados = await res.json();
      const modalCfg = document.getElementById('modal-config-parada');
      if (modalCfg) modalCfg.style.display = 'none';
      _paradaIdNoModalConfig = null;
      aplicarNovoEstado(dados);

      const pOrigemAindaExiste = (_estadoApp?.paradas || []).some(it => it.id === paradaOrigemId);
      const modalDet = document.getElementById('modal-detalhes-parada');
      if (!pOrigemAindaExiste) {
        if (modalDet) modalDet.style.display = 'none';
        _paradaIdNoModalDetalhes = null;
      } else if (modalDet && modalDet.style.display === 'flex') {
        abrirModalDetalhesParada(paradaOrigemId, false);
      }
      atualizarBotaoVoltarHeader();
      exibirToast(payload.criar_nova_parada ? '➕ Pacote separado em nova parada!' : '📦 Pacote movido para a parada de destino!');
    } else {
      const errData = await res.json().catch(() => null);
      exibirToast(errData?.erro || 'Não foi possível mover o pacote.');
    }
  } catch (e) {
    exibirToast('Erro de conexão ao mover pacote.');
  } finally {
    _acaoConfigParadaEmAndamento = false;
  }
}

function iniciarAjustePino(parada) {
  if (!parada) return;
  _ajustePinoEstado = { paradaId: parada.id, lat: parada.lat, lon: parada.lon };
  ativarAba('mapa');
  const barra = document.getElementById('barra-ajuste-pino');
  const titulo = document.getElementById('ajuste-pino-titulo');
  const bs = document.getElementById('bottom-sheet');
  const btnRecalc = document.getElementById('btn-recalcular-gps-mapa');
  if (titulo) titulo.textContent = `Parada #${parada.ordem}: arraste ou toque no local correto`;
  if (barra) barra.style.display = 'block';
  if (bs) bs.style.display = 'none';
  if (btnRecalc) btnRecalc.style.display = 'none';

  if (typeof iniciarModoAjustePinoMapa === 'function') {
    iniciarModoAjustePinoMapa(parada, (novaLat, novaLon) => {
      if (_ajustePinoEstado) {
        _ajustePinoEstado.lat = novaLat;
        _ajustePinoEstado.lon = novaLon;
      }
    });
  }
}

function cancelarAjustePino() {
  _ajustePinoEstado = null;
  if (typeof encerrarModoAjustePinoMapa === 'function') {
    encerrarModoAjustePinoMapa();
  }
  const barra = document.getElementById('barra-ajuste-pino');
  const bs = document.getElementById('bottom-sheet');
  const btnRecalc = document.getElementById('btn-recalcular-gps-mapa');
  if (barra) barra.style.display = 'none';
  if (bs) bs.style.display = 'flex';
  if (btnRecalc) btnRecalc.style.display = 'flex';
}

async function confirmarAjustePino() {
  if (!_ajustePinoEstado) return;
  const { paradaId, lat, lon } = _ajustePinoEstado;
  const reotimizar = Boolean(document.getElementById('chk-reotimizar-pino')?.checked);
  mostrarLoading('📍 Salvando Local', 'Atualizando pino e memorizando endereço para próximas rotas...');
  try {
    const res = await fetch(`/api/parada/${paradaId}/coordenada`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lat: lat, lon: lon, salvar_memoria: true, reotimizar: reotimizar })
    });
    cancelarAjustePino();
    if (res.ok) {
      const dados = await res.json();
      aplicarNovoEstado(dados);
      exibirToast(reotimizar ? '📍 Local corrigido, memorizado e rota reotimizada!' : '📍 Local corrigido e salvo na memória para próximas rotas!');
    } else {
      esconderLoading();
      const errData = await res.json().catch(() => null);
      alert(errData?.erro || 'Erro ao salvar nova coordenada da parada.');
    }
  } catch (e) {
    cancelarAjustePino();
    esconderLoading();
    alert('Erro de conexão ao salvar coordenada: ' + e);
  }
}

async function marcarInsucessoPacote(spxTn) {
  await marcarPacoteIndividual(spxTn, 'insucesso', 'Insucesso registrado');
}

// =========================================================================
// HISTÓRICO DE RELATÓRIOS
// =========================================================================

async function abrirModalRelatorios() {
  const modal = document.getElementById('modal-relatorios');
  const container = document.getElementById('lista-relatorios-container');
  if (!modal || !container) return;

  modal.style.display = 'flex';
  if (window.history && window.history.pushState) {
    window.history.pushState({ modal: 'relatorios' }, '');
  }
  container.innerHTML = '<div style="color: var(--text-muted); text-align: center; padding: 20px;">Carregando histórico de relatórios...</div>';

  try {
    const res = await fetch('/api/relatorios');
    if (!res.ok) throw new Error('Falha ao carregar relatórios');
    const relatorios = await res.json();

    if (!relatorios || relatorios.length === 0) {
      container.innerHTML = `
        <div style="text-align: center; padding: 30px 10px; color: var(--text-muted);">
          <div style="font-size: 32px; margin-bottom: 8px;">📂</div>
          <div style="font-weight: 700; color: var(--text-main);">Nenhum relatório gerado ainda</div>
          <div style="font-size: 12px; margin-top: 4px;">Finalize uma rota para gerar os relatórios diários em CSV e JSON.</div>
        </div>
      `;
      return;
    }

    let html = '';
    relatorios.forEach(rel => {
      const dataFmt = rel.data ? rel.data.split('-').reverse().join('/') : 'Data não informada';
      const durMinRaw = rel.tempo_ativo_min !== undefined ? rel.tempo_ativo_min : rel.duracao_total_min;
      const durMinNum = Number(durMinRaw);
      const duracaoHoras = (Number.isFinite(durMinNum) && durMinNum > 0)
        ? `${Math.floor(durMinNum / 60)}h ${Math.floor(durMinNum % 60)}m`
        : '--';
      const taxaNum = Number(rel.taxa_sucesso_pct);
      const taxa = Number.isFinite(taxaNum) ? taxaNum : 0;
      const entreguesNum = Number(rel.pacotes_entregues);
      const entregues = Number.isFinite(entreguesNum) ? entreguesNum : 0;
      const insucessoNum = Number(rel.pacotes_insucesso);
      const insucesso = Number.isFinite(insucessoNum) ? insucessoNum : 0;

      html += `
        <div class="relatorio-card-item">
          <div style="display: flex; justify-content: space-between; align-items: flex-start;">
            <div>
              <div style="font-size: 15px; font-weight: 800; color: var(--text-main);">📅 ${escapeHtml(dataFmt)}</div>
              <div style="font-size: 12px; color: var(--accent-shopee); font-family: monospace; font-weight: 700; margin-top: 2px;">${escapeHtml(rel.at_id)}</div>
            </div>
            <span style="background: rgba(76, 175, 80, 0.15); color: var(--color-sucesso); padding: 4px 8px; border-radius: 6px; font-size: 12px; font-weight: 800;">
              ${escapeHtml(taxa)}% sucesso
            </span>
          </div>

          <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; text-align: center; margin: 6px 0;">
            <div style="background: var(--bg-secondary); padding: 8px; border-radius: 6px; border: 1px solid var(--border-subtle);">
              <div style="font-size: 16px; font-weight: 800; color: var(--color-sucesso);">${escapeHtml(entregues)}</div>
              <div style="font-size: 10px; color: var(--text-muted);">Entregues</div>
            </div>
            <div style="background: var(--bg-secondary); padding: 8px; border-radius: 6px; border: 1px solid var(--border-subtle);">
              <div style="font-size: 16px; font-weight: 800; color: var(--color-perigo);">${escapeHtml(insucesso)}</div>
              <div style="font-size: 10px; color: var(--text-muted);">Ocorrências</div>
            </div>
            <div style="background: var(--bg-secondary); padding: 8px; border-radius: 6px; border: 1px solid var(--border-subtle);">
              <div style="font-size: 16px; font-weight: 800; color: var(--text-main);">${escapeHtml(duracaoHoras)}</div>
              <div style="font-size: 10px; color: var(--text-muted);">${rel.tempo_ativo_min !== undefined ? 'Tempo ativo' : 'Duração'}</div>
            </div>
          </div>

          <div style="display: flex; gap: 8px; margin-top: 4px;">
            ${rel.arquivo_csv ? `
              <a href="/api/relatorios/download/${encodeURIComponent(rel.arquivo_csv)}" download class="btn-secondary" style="flex: 1; text-align: center; text-decoration: none; padding: 8px 12px; font-size: 12px; min-height: 36px; display: flex; align-items: center; justify-content: center; gap: 4px;">
                📥 Baixar CSV
              </a>
            ` : ''}
            ${rel.arquivo_json ? `
              <a href="/api/relatorios/download/${encodeURIComponent(rel.arquivo_json)}" download class="btn-secondary" style="flex: 1; text-align: center; text-decoration: none; padding: 8px 12px; font-size: 12px; min-height: 36px; display: flex; align-items: center; justify-content: center; gap: 4px;">
                📄 Baixar JSON
              </a>
            ` : ''}
          </div>
        </div>
      `;
    });
    container.innerHTML = html;
  } catch (err) {
    container.innerHTML = '<div style="color: var(--color-perigo); text-align: center; padding: 20px;">Erro ao carregar lista de relatórios.</div>';
  }
}

